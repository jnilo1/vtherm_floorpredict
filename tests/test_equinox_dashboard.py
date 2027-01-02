"""The Equinox dashboard (docs/equinox/floorpredict.custom.js) against FloorPredict diagnostics.

Equinox's own renderer test needs Node 24 and its npm dependencies; this test
re-implements, from Equinox's sources (loader validation, path reading and the
``visible_if`` evaluator of ``eq-regulation-renderer.ts``), what decides what is
shown, and checks every binding against payloads produced by FloorPredictAlgorithm.
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.learning import LearningConfig
from floorpredict.model import LEGACY_PRIOR_PARAMS, LEGACY_PRIOR_POWER_W, IDX_AIR, DiscreteModel, FloorModelParams

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "docs" / "equinox" / "floorpredict.custom.js"
_spec = importlib.util.spec_from_file_location("build_custom_js", ROOT / "docs" / "equinox" / "build_custom_js.py")
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)

PARAMS = FloorModelParams(**LEGACY_PRIOR_PARAMS, power_w=LEGACY_PRIOR_POWER_W)
SP = 19.5
ITEM_TYPES = {"hero_status", "value", "metric_grid", "status", "progress", "text", "section_note", "history", "action", "layout_grid"}
CLIMATE_ATTRS = {"temperature", "current_temperature", "power_percent"}  # recorded by the recorder on VTherm 10.6.2


def dashboard() -> dict:
    return builder.extract_json(JS.read_text(encoding="utf-8"))


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def for_view(value, view):
    """Python twin of forView() in the generated module."""
    if isinstance(value, list):
        return [for_view(v, view) for v in value
                if not isinstance(v, dict) or not v.get("floorpredict_view") or v["floorpredict_view"] == view]
    if isinstance(value, dict):
        return {k: for_view(v, view) for k, v in value.items()}
    return value


# -- Equinox semantics (eq-regulation-renderer.ts, regulation-dashboard-values.ts) --

MISSING = object()


def read_path(source, parts):
    cur = source
    for part in parts:
        if cur is None or cur is MISSING:
            return MISSING
        if isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return MISSING
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur.get(part, MISSING)
        else:
            return MISSING
    return cur


def read_source(entities: dict, source: str, path: str):
    entity = entities.get(source)
    if entity is None:
        return MISSING
    parts = [p for p in re.split(r"[/.]", path or "") if p]
    if parts and parts[0] in ("state", "attributes", "entity_id"):
        return read_path(entity, parts)
    value = read_path(entity["attributes"], parts)
    return read_path(entity, parts) if value is MISSING else value


def js_strict_equal(a, b) -> bool:
    """JavaScript ``===`` on JSON values (undefined never equals anything)."""
    if a is MISSING or b is MISSING:
        return a is b
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num) and not isinstance(a, bool) and not isinstance(b, bool):
        return a == b
    return type(a) is type(b) and a == b


def truthy(v) -> bool:
    return v not in (False, None, "", 0) and v is not MISSING


def evaluate(expr, entities):
    if isinstance(expr, list):
        return [evaluate(e, entities) for e in expr]
    if not isinstance(expr, dict):
        return expr
    if "var" in expr:
        parts = [p for p in re.split(r"[/.]", expr["var"]) if p]
        return read_source(entities, parts[0], "/".join(parts[1:]))
    if "!" in expr:
        return not truthy(evaluate(expr["!"], entities))
    if "and" in expr:
        return all(truthy(evaluate(e, entities)) for e in expr["and"])
    if "or" in expr:
        return any(truthy(evaluate(e, entities)) for e in expr["or"])
    for op in ("==", "!=", ">", ">=", "<", "<="):
        if op in expr:
            left, right = (evaluate(e, entities) for e in expr[op])
            if op in ("==", "!="):
                return js_strict_equal(left, right) == (op == "==")
            lf, rf = float(left), float(right)
            return {">": lf > rf, ">=": lf >= rf, "<": lf < rf, "<=": lf <= rf}[op]
    return True


def visible(item, entities) -> bool:
    return "visible_if" not in item or truthy(evaluate(item["visible_if"], entities))


# -- FloorPredict payloads ----------------------------------------------------------

class Clock:
    def __init__(self, t=1_793_800_000.0):
        self.t = t

    def __call__(self):
        return self.t


def entities_for(diag: dict | None, state: str = "predictive", climate_state: str = "heat") -> dict:
    out = {"climate": {"entity_id": "climate.chauffage_chambre", "state": climate_state,
                       "attributes": {"temperature": SP, "current_temperature": 19.0, "power_percent": 100.0,
                                      "specific_states": {"regulation_diagnostics": "sensor.diag"}}},
           "config": {"entity": "climate.chauffage_chambre"}}
    if diag is not None:
        out["diagnostic"] = {"entity_id": "sensor.diag", "state": state, "attributes": diag}
    return out


def scenarios() -> dict[str, dict]:
    """Diagnostics payloads in the situations the panel must describe."""
    out: dict[str, dict] = {}
    clk = Clock()
    algo = FloorPredictAlgorithm("Chambre", 15, PARAMS, ControllerConfig(cycle_s=900.0, min_on_s=900.0), clock=clk, learning=LearningConfig())
    algo.last_measurement_ts = clk()
    plant = DiscreteModel(PARAMS)
    x = [18.5, 17.0, 14.0]
    for _ in range(4 * 30):
        algo.last_measurement_ts = clk()
        on = algo.calculate(SP, round(x[IDX_AIR], 2), 5.0, hvac_mode="heat") or 0.0
        receipt = type("R", (), {"applied_on_percent": on, "hvac_mode": "heat", "cycle_duration_sec": 900.0})()
        algo.on_command_receipt(receipt)
        diag = json.loads(json.dumps(algo.diagnostics()))
        st = algo.controller.state
        key = {
            "cut_partial": "last_cycle", "heating": "heating_cut",
        }.get(st.last_reason)
        if key is None and not st.heating:
            key = {"peak": "rising", "relight": "relight"}.get((st.next_event or {}).get("kind"))
        if key and key not in out:
            out[key] = diag
        if on > 0:
            x = plant.step(x, 1.0, 5.0, on * 900.0)
        if on < 1:
            x = plant.step(x, 0.0, 5.0, (1 - on) * 900.0)
        clk.t += 900.0
    # the forecasts dict lists a horizon once it has statistics (the test room has all three since 02/11)
    for h in ("1h", "2h", "4h"):
        algo.controller.state.forecast_stat(h)
    # a learning payload with every published key (adaptation done, counters, validation)
    algo.manager.activate({"mult": builder_mult(1.1), "x": None, "last_ts": None, "score_before": 0.1, "score_after": 0.05, "per_horizon": {}}, clk(), {})
    out["forecast_shape"] = json.loads(json.dumps(algo.diagnostics()))
    off = json.loads(json.dumps(out["relight"]))
    off["inputs"]["hvac_mode"] = "off"
    out["off"] = off
    shed = json.loads(json.dumps(out["heating_cut"]))
    shed["inputs"]["power_shedding"] = True
    out["shedding"] = shed
    fb_algo = FloorPredictAlgorithm("Chambre", 15, None, clock=Clock())
    fb_algo.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    out["fallback"] = json.loads(json.dumps(fb_algo.diagnostics()))
    long_heat = json.loads(json.dumps(out["heating_cut"]))
    long_heat["next_event"].update({"at_iso": None, "in_min": None})
    out["heating_long"] = long_heat
    idle_long = json.loads(json.dumps(out["relight"]))
    idle_long["next_event"].update({"at_iso": None, "in_min": None})
    out["idle_long"] = idle_long
    # a 0.3.1 payload (no next_event): the panel must not claim anything about the cut time
    v031 = json.loads(json.dumps(out["heating_cut"]))
    for key in ("next_event", "relight_forecast", "peak_target_c", "peak_margin_c"):
        v031.pop(key)
    out["heating_031"] = v031
    idle031 = json.loads(json.dumps(out["relight"]))
    for key in ("next_event", "relight_forecast"):
        idle031.pop(key)
    out["idle_031"] = idle031
    return out


def builder_mult(k_gain: float):
    from floorpredict.learning import Multipliers

    return Multipliers(k_gain=k_gain)


SCENARIOS = scenarios()
EXPECTED_HERO = {
    "last_cycle": "now.hero.last_cycle.title",
    "heating_cut": "now.hero.heating_cut.title",
    "heating_long": "now.hero.heating_long.title",
    "rising": "now.hero.rising.title",
    "relight": "now.hero.relight.title",
    "off": "now.hero.off.title",
    "shedding": "now.hero.shedding.title",
    "fallback": "now.hero.fallback.title",
    "heating_031": "now.hero.heating.title",
    "idle_031": "now.hero.idle.title",
}


# -- tests ---------------------------------------------------------------------

def test_generated_file_is_up_to_date():
    assert JS.read_text(encoding="utf-8") == builder.render(), "run python docs/equinox/build_custom_js.py"


def test_structure_passes_the_equinox_loader_rules():
    d = dashboard()
    assert d["schema_version"] == 1 and d["kind"] == "regulation-dashboard"
    for view in ("standard", "debug"):
        sections = for_view(d["sections"], view)
        assert sections
        ids = [s["id"] for s in sections]
        assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[a-z0-9_-]+", i) for i in ids)
        for node in walk(sections):
            if "type" in node and "items" not in node or node.get("type") == "layout_grid":
                assert node["type"] in ITEM_TYPES, node
    assert [s["id"] for s in for_view(d["sections"], "standard")] == ["now", "day", "health"]
    assert [s["id"] for s in for_view(d["sections"], "debug")] == [
        "now", "day", "health", "learning", "model_states", "forecasts", "model"]


def test_translations_are_complete_and_used():
    d = dashboard()
    used = {v for node in walk(d["sections"]) for k, v in node.items() if k.endswith("_key")} | {d["title_key"]}
    assert set(d["translations"]["fr"]) == used == set(d["translations"]["en"])
    assert all(v.strip() for lang in ("fr", "en") for v in d["translations"][lang].values())


def test_cautious_vocabulary():
    """No energy-saving claim; the model is called an equivalent model (docs, PLUGIN_BRIEF §8)."""
    texts = " ".join(dashboard()["translations"]["fr"].values()).lower()
    assert "économi" not in texts and "economi" not in texts
    assert "modèle équivalent" in texts
    en = " ".join(dashboard()["translations"]["en"].values()).lower()
    assert "saving" not in en


def test_every_diagnostic_binding_is_published():
    paths = set()
    for node in walk(dashboard()["sections"]):
        if node.get("source") == "diagnostic" and node.get("path"):
            paths.add(node["path"])
        if isinstance(node.get("var"), str) and node["var"].startswith("diagnostic/"):
            paths.add(node["var"][len("diagnostic/"):])
        if node.get("entity") == "$diagnostic_entity":
            paths.add(node["attribute"])
        if node.get("source") == "climate":
            assert node["path"] in CLIMATE_ATTRS, node
        if node.get("entity") == "$climate_entity":
            assert node["attribute"] in CLIMATE_ATTRS, node
    union: dict = {}
    for diag in SCENARIOS.values():
        for key, value in diag.items():
            if isinstance(value, dict) and isinstance(union.get(key), dict):
                union[key] = {**value, **union[key]}
            elif union.get(key) is None:
                union[key] = value
    for path in sorted(paths):
        if path == "state":
            continue
        assert read_path(union, path.split("/")) is not MISSING, f"unpublished diagnostic path: {path}"


def test_history_series_read_top_level_numeric_attributes():
    """The recorder keeps the attributes; ha-better-history plots numeric ones."""
    diag = SCENARIOS["heating_cut"]
    for node in walk(dashboard()["sections"]):
        if node.get("entity") == "$diagnostic_entity":
            assert "/" not in node["attribute"] and isinstance(diag[node["attribute"]], (int, float))


@pytest.mark.parametrize("name", sorted(EXPECTED_HERO))
def test_exactly_one_hero_describes_each_situation(name):
    now = for_view(dashboard()["sections"], "standard")[0]
    state = "no_model" if name == "fallback" else "predictive"
    ents = entities_for(SCENARIOS[name], state=state)
    shown = [i["title_key"] for i in now["items"] if i["type"] == "hero_status" and visible(i, ents)]
    assert shown == [EXPECTED_HERO[name]]


def test_unavailable_diagnostics_hero():
    now = for_view(dashboard()["sections"], "standard")[0]
    ents = entities_for(None)
    shown = [i["title_key"] for i in now["items"] if i["type"] == "hero_status" and visible(i, ents)]
    assert shown == ["now.hero.unavailable.title"]


def test_next_event_labels_follow_the_kind():
    now = for_view(dashboard()["sections"], "standard")[0]
    grid = next(i for i in now["items"] if i["type"] == "metric_grid" and any(
        m["path"] == "next_event/at_iso" for m in i["metrics"]))
    for name, label in (("heating_cut", "now.next.cut_target"), ("rising", "now.next.peak"), ("relight", "now.next.threshold")):
        ents = entities_for(SCENARIOS[name])
        assert visible(grid, ents)
        labels = [m["label_key"] for m in grid["metrics"] if visible(m, ents)]
        assert label in labels
        assert ("now.next.relight_after_peak" in labels) == (name == "rising")
        assert read_source(ents, "diagnostic", "next_event/at_iso").endswith("+00:00")
    assert not visible(grid, entities_for(SCENARIOS["fallback"], state="no_model"))


def test_health_statuses_ranges():
    health = for_view(dashboard()["sections"], "standard")[2]
    statuses = {s["path"]: s for s in walk(health) if s.get("type") == "status"}

    def pick(status, value):
        if str(value) in status["map"]:
            return status["map"][str(value)]["label_key"]
        for r in status.get("ranges", []):
            if ("min" not in r or value >= r["min"]) and ("max" not in r or value <= r["max"]):
                return r["label_key"]
        return status["fallback"].get("label_key")

    assert pick(statuses["measurement_age_min"], 12.0) == "health.sensor.ok"
    assert pick(statuses["measurement_age_min"], 45.0) == "health.sensor.ok"
    assert pick(statuses["measurement_age_min"], 46.0) == "health.sensor.old"
    assert pick(statuses["contact_age_min"], 12.0) == "health.contact.ok"
    assert pick(statuses["contact_age_min"], 46.0) == "health.contact.old"
    vd = statuses["value_date_source"]
    assert pick(vd, "entity") == "health.value_date.entity" and pick(vd, "vtherm") == "health.value_date.vtherm"
    assert pick(vd, "unknown") == "health.value_date.unknown" and pick(vd, "legacy") == "health.value_date.legacy"
    assert pick(statuses["innovation_c"], -0.074) == "health.innovation.ok"
    assert pick(statuses["innovation_c"], 0.15) == "health.innovation.high"
    assert pick(statuses["innovation_c"], -0.2) == "health.innovation.high"
    assert pick(statuses["state"], "predictive") == "health.model.ok"
    learning = statuses["learning/forecasts_frozen/1h/evaluated"]
    assert pick(learning, 0) == "health.learning.none"
    assert pick(learning, 1) == "health.learning.ok"
    assert pick(learning, 40) == "health.learning.ok"


def test_no_kwh_and_no_repeated_value_in_a_view():
    """No kWh shown alone (losses and stored energy go with it),
    and a diagnostic value appears once per view, except the measured air (Now, and next to the
    estimated air in Model states; the next-event temperature has three labels shown one at a time)."""
    d = dashboard()
    assert "kwh" not in json.dumps(d["sections"]).lower()
    for view in ("standard", "debug"):
        seen: dict[str, int] = {}
        for node in walk(for_view(d["sections"], view)):
            if node.get("source") == "diagnostic" and node.get("path") and "label_key" in node and node.get("type") != "status":
                seen[node["path"]] = seen.get(node["path"], 0) + 1
        repeated = {p for p, n in seen.items() if n > 1}
        assert repeated <= {"inputs/current", "next_event/temp_c", "plugin_version"}, repeated


def test_actions_are_confirmed_and_target_the_right_entities():
    d = dashboard()
    by_view = {v: [a for a in walk(for_view(d["sections"], v)) if a.get("type") == "action"] for v in ("standard", "debug")}
    assert [a["service"] for a in by_view["standard"]] == ["input_boolean.turn_on"]
    assert [a["service"] for a in by_view["debug"]] == [
        "input_boolean.turn_off", "vtherm_floorpredict.reset_floorpredict_learning", "vtherm_floorpredict.reload_floorpredict_model", "vtherm_floorpredict.reset_floorpredict_state"]
    # the diagnostic view is switched on and off from Health only
    for view, service in (("standard", "input_boolean.turn_on"), ("debug", "input_boolean.turn_off")):
        health = [s for s in for_view(d["sections"], view) if s["id"] == "health"][0]
        assert [a["service"] for a in walk(health) if a.get("type") == "action"] == [service]
    services = (ROOT / "custom_components" / "vtherm_floorpredict" / "services.yaml").read_text(encoding="utf-8")
    for a in by_view["debug"] + by_view["standard"]:
        assert a["confirmation"]["enabled"] is True and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", a["service"])
        if a["service"].startswith("vtherm_floorpredict."):
            assert a["target"] == {"entity_id": "$climate_entity"}
            assert f"\n{a['service'].split('.')[1]}:" in "\n" + services
        else:
            assert a["target"] == {"entity_id": builder.DEBUG_ENTITY}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_module_getter_switches_views(tmp_path):
    """The generated ES module: sections follow input_boolean.floorpredict_debug live."""
    mod = tmp_path / "custom.mjs"
    mod.write_text(JS.read_text(encoding="utf-8"), encoding="utf-8")
    script = (
        "let state = 'off';"
        "globalThis.document = { querySelector: () => ({ hass: { states: { 'input_boolean.floorpredict_debug': { state } } } }) };"
        f"const d = (await import({json.dumps(mod.as_uri())})).default;"
        "const out = { kind: d.kind, off: d.sections.map((s) => s.id) };"
        "state = 'on'; out.on = d.sections.map((s) => s.id);"
        "globalThis.document = { querySelector: () => null }; out.nohass = d.sections.length;"
        "console.log(JSON.stringify(out));"
    )
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(res.stdout)
    assert out["kind"] == "regulation-dashboard"
    assert out["off"] == ["now", "day", "health"]
    assert out["on"] == ["now", "day", "health", "learning", "model_states", "forecasts", "model"]
    assert out["nohass"] == 3


def test_forecast_without_a_due_time_says_so():
    """No relight within 12 h (or no cut within 8 h) is not shown as
    "Relight" with an empty time; the threshold stays."""
    now = for_view(dashboard()["sections"], "standard")[0]
    statuses = [s for s in walk(now) if s.get("type") == "status" and s.get("path") == "next_event/kind"]
    grid = next(i for i in now["items"] if i["type"] == "metric_grid" and any(
        m["path"] == "next_event/at_iso" for m in i["metrics"]))
    for name, far_label, threshold in (("idle_long", "now.next.kind.relight_far", "now.next.threshold"),
                                       ("heating_long", "now.next.kind.cut_far", "now.next.cut_target")):
        ents = entities_for(SCENARIOS[name])
        shown = [s for s in statuses if visible(s, ents)]
        assert len(shown) == 1
        assert shown[0]["map"][read_source(ents, "diagnostic", "next_event/kind")]["label_key"] == far_label
        labels = [m["label_key"] for m in grid["metrics"] if visible(m, ents)]
        assert "now.next.at" not in labels and "now.next.in" not in labels and threshold in labels
    ents = entities_for(SCENARIOS["relight"])
    shown = [s for s in statuses if visible(s, ents)]
    assert len(shown) == 1 and shown[0]["map"]["relight"]["label_key"] == "now.next.kind.relight"
    labels = [m["label_key"] for m in grid["metrics"] if visible(m, ents)]
    assert "now.next.at" in labels and "now.next.in" in labels


def test_next_event_status_hidden_without_a_published_forecast():
    """0.3.1 publishes no next_event: "Prochain événement : Aucun" would be wrong (seen on 04/11)."""
    now = for_view(dashboard()["sections"], "standard")[0]
    status = next(s for s in walk(now) if s.get("type") == "status" and s.get("path") == "next_event/kind")
    assert not visible(status, entities_for(SCENARIOS["heating_031"]))
    assert not visible(status, entities_for(SCENARIOS["fallback"], state="no_model"))
    assert visible(status, entities_for(SCENARIOS["heating_cut"]))
    assert dashboard()["translations"]["fr"]["dashboard.title"] == "FloorPredict"

def test_now_names_the_plugin_and_its_running_version():
    """On a phone the dialog title is the section's, never the plugin's."""
    now = for_view(dashboard()["sections"], "standard")[0]
    tiles = [s for s in now["items"] if s["type"] == "value" and s["path"] == "plugin_version"]
    fr = dashboard()["translations"]["fr"]
    assert [fr[s["label_key"]] for s in tiles] == ["FloorPredict"]


def test_dates_are_published_as_iso_strings():
    """Equinox shows nothing for a ``datetime`` item whose value is not an ISO string."""
    paths = {n["path"] for n in walk(dashboard()["sections"]) if n.get("format") == "datetime"}
    seen = set()
    for diag in SCENARIOS.values():
        for path in paths:
            value = read_path(diag, path.split("/"))
            if value is MISSING or value is None:
                continue
            assert isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", value), (path, value)
            seen.add(path)
    assert "learning/last_adaptation/iso" in seen


@pytest.mark.parametrize("lang, guide", [("fr", "panel-fr.md"), ("en", "panel.md")])
def test_the_guide_explains_every_field(lang, guide):
    """Each field, section and status shown by the panel appears in the user guide, with its pictures."""
    page = (ROOT / "docs" / "equinox" / guide).read_text(encoding="utf-8")
    board = dashboard()
    texts = board["translations"][lang]
    keys = {v for n in walk(board["sections"]) for k, v in n.items() if k in ("label_key", "title_key") and isinstance(v, str)}
    assert len(keys) > 60
    missing = []
    for key in sorted(keys):
        # the three horizons of a forecast share one line of the guide
        label = re.sub(r" (à|at) [124] h$", "", texts[key]) if key.startswith("fc.") else texts[key]
        if f"**{label}" not in page and f"## {label}\n" not in page:
            missing.append(label)
    assert not missing, missing
    pictures = re.findall(r"\]\((images/[^)]+)\)", page)
    assert len(pictures) == 8 and all(p.endswith(f"-{lang}.png") and (ROOT / "docs" / "equinox" / p).is_file() for p in pictures)


def test_builtin_dashboard_is_plain_json():
    """The built-in version for Equinox lists every section, without the switch of the custom file."""
    board = builder.build_builtin()
    assert [s["id"] for s in board["sections"]] == [s["id"] for s in dashboard()["sections"]]
    text = json.dumps(board, ensure_ascii=False)
    assert "floorpredict_view" not in text and "input_boolean" not in text
    used = {board["title_key"]} | {v for n in walk(board["sections"]) for k, v in n.items() if k.endswith("_key") and isinstance(v, str)}
    for texts in board["translations"].values():
        assert set(texts) == used
