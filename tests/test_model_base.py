"""Identity of the model base, attestation and model files, HA-free part.

3. the saved learning is bound to the identity of its base model (parameters, power,
   multiplier convention); a change, or a state without identity and without attestation,
   resets the multipliers, reference, refusals, forecasts and the observer, keeps the raw
   buffer and the controller timing;
4. a model JSON of the wrong shape raises ValueError;
5. a model arriving after a start without power creates the learning manager;
   ``enabled=False`` keeps it; only ``learning=None`` means no manager.
The HA part (services rights, storage key) is in tests/test_ha_services_storage.py.
"""
import json
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.learning import LearningConfig, Multipliers
from floorpredict.model import PRIOR_VERSION, FloorModelParams
from floorpredict.version import PLUGIN_VERSION

T0 = 1800000000.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make(clock, params=None, learning=LearningConfig(), source="prior:" + PRIOR_VERSION):
    p = FloorModelParams.default_for_power(890) if params is None else params
    return FloorPredictAlgorithm("room", 30, p, ControllerConfig(cycle_s=1800, min_on_s=1800),
                            clock=lambda: clock[0], learning=learning, prior_source=source)


def run(algo, clock, hours, air=19.0):
    """A few decisions with receipts and readings every 10 min: fills buffer, observer,
    controller forecasts and frozen forecasts."""
    for k in range(int(hours * 6)):
        algo.last_measurement_ts = clock[0]
        on = algo.calculate(19.5, air + 0.01 * (k % 7), 5.0, hvac_mode="heat") or 0.0
        if k % 3 == 0:
            algo.on_command_receipt(SimpleNamespace(applied_on_percent=on, hvac_mode="heat", cycle_duration_sec=1800.0))
        clock[0] += 600


def learned_state(clock, params=None, source="prior:" + PRIOR_VERSION):
    algo = make(clock, params, source=source)
    run(algo, clock, 6)
    algo.manager.state.validated = Multipliers(k_gain=1.5)
    algo.manager._apply_current(algo.controller.observer.clone_state())
    saved = algo.save_state()
    # the reset checks below are meaningful only if there was something to reset or keep
    assert saved["learning"]["buffer"]["obs"] and saved["controller"]["observer"]
    assert saved["controller"]["cut_forecasts"]["pending"] or saved["controller"]["cut_forecasts"]["stats"]
    assert saved["learning"]["book"]["pending"] and saved["controller"]["controller"]["pulse_starts"]
    return algo, saved


def assert_reset_kept_raw(new, saved):
    m = new.manager
    assert m.state.validated.is_prior() and m.state.provisional is None
    assert m.state.refusal_history == {}
    assert m.service.reference is None
    assert m.book.pending == [] and m.book.summary()["1h"]["evaluated"] == 0
    cst = new.controller.state
    assert cst.forecasts_pending == [] and cst.forecast_stats == {} and cst.forecasts_checked == 0
    assert cst.forecast_errors == {} and cst.forecast_abs_max == {}
    assert new.controller.cut_forecasts.pending == [] and new.controller.cut_forecasts.evaluated() == 0
    assert new.controller.observer.state is None          # restarts from the next reading
    assert m.learner.buffer.to_dict()["obs"] == saved["learning"]["buffer"]["obs"]   # raw buffer kept
    assert new.controller.state.pulse_starts == saved["controller"]["controller"]["pulse_starts"]
    assert new.effective_params.power_w == pytest.approx(new.params.power_w)
    assert new._last_decision_ts is None and m.warmup_active
    assert m.events[-1]["kind"] == "base_changed"


# -- 3. identity of the base ------------------------------------------------------------------


def test_same_base_resumes_everything():
    clock = [T0]
    old, saved = learned_state(clock)
    assert saved["learning"]["base"]["id"] == FloorModelParams.default_for_power(890).base_id()
    new = make(clock)
    assert new.load_state(saved)
    assert new.manager.state.validated.k_gain == 1.5
    assert new.controller.observer.state is not None
    assert new.effective_params.power_w == pytest.approx(890 * 1.5)


def test_changed_file_model_resets_learning_and_observer_keeps_raw_buffer():
    """same file name, C_s doubled and 1000 W."""
    clock = [T0]
    p = FloorModelParams.default_for_power(890)
    _old, saved = learned_state(clock, p, source="file:room.json")
    new = make(clock, replace(p, C_s=p.C_s * 2, power_w=1000), source="file:room.json")
    new.load_state(saved)
    assert_reset_kept_raw(new, saved)
    assert new.effective_params.power_w == 1000


def test_declared_power_change_is_a_base_change():
    clock = [T0]
    _old, saved = learned_state(clock)
    new = make(clock, FloorModelParams.default_for_power(1000))
    new.load_state(saved)
    assert_reset_kept_raw(new, saved)


def legacy(saved):
    """A state as saved by 0.4.2: no base identity in the learning."""
    out = json.loads(json.dumps(saved))
    del out["learning"]["base"]
    return out


def test_state_without_identity_and_without_attestation_is_a_base_change():
    clock = [T0]
    _old, saved = learned_state(clock)
    new = make(clock)
    new.load_state(legacy(saved))
    assert_reset_kept_raw(new, saved)
    assert "identité absente" in new.manager.events[-1]["text"]


def attestation(base_id, prior=PRIOR_VERSION):
    return {"prior_version": prior, "base_id": base_id, "evidence": "test"}


def test_attested_state_without_identity_resumes_everything():
    clock = [T0]
    _old, saved = learned_state(clock)
    new = make(clock)
    assert new.load_state(legacy(saved), attestation=attestation(new.manager.base_id))
    assert new.manager.state.validated.k_gain == 1.5
    assert new.controller.observer.state is not None
    assert new.manager.events[-1]["kind"] == "base_attested"
    # the identity is now saved: the attestation is no longer needed
    assert new.save_state()["learning"]["base"]["id"] == new.manager.base_id


@pytest.mark.parametrize("bad", ["wrong_id", "wrong_prior", "empty"])
def test_attestation_that_does_not_match_is_a_base_change(bad):
    clock = [T0]
    _old, saved = learned_state(clock)
    new = make(clock)
    att = {"wrong_id": attestation("0123456789abcdef"), "wrong_prior": attestation(new.manager.base_id, "floor-autre"),
           "empty": {}}[bad]
    new.load_state(legacy(saved), attestation=att)
    assert_reset_kept_raw(new, saved)


def test_attestation_is_ignored_when_the_state_has_an_identity():
    clock = [T0]
    _old, saved = learned_state(clock)
    new = make(clock, FloorModelParams.default_for_power(1000))
    new.load_state(saved, attestation=attestation(new.manager.base_id))
    assert_reset_kept_raw(new, saved)


def test_controller_maximum_error_does_not_survive_a_base_change():
    """old maximum 0.40 degC, first error under the new base
    0.01 degC -> the diagnostic must show 0.01, not 0.40."""
    clock = [T0]
    _old, saved = learned_state(clock)
    ctl = saved["controller"]["controller"]
    ctl["forecast_errors"], ctl["forecast_abs_max"] = {"1h": 0.4}, {"1h": 0.4}
    ctl["forecast_stats"] = {"1h": {"n": 3.0, "cancelled": 0.0, "sum_err": 0.6, "sum_abs": 0.6}}
    saved["controller"]["cut_forecasts"]["stats"] = {"1h": {"n": 3.0, "sum_abs": 0.6, "sum_err": 0.6, "cancelled": 0.0, "unevaluable": 0.0, "abs_max": 0.4}}
    new = make(clock, FloorModelParams.default_for_power(1000))
    new.load_state(saved)
    assert new.controller.legacy_forecast_summary() is None
    c = new.controller
    c.observer.reset(19.5, clock[0] - 3600.0)
    # a cut forecast made 1 h earlier, evaluated on a reading 0.01 above it (0.4.6 method)
    c.cut_forecasts.emit(clock[0] - 3600.0, list(c.observer.x), 5.0, c.params, c.model)
    from floorpredict.model import IDX_AIR
    predicted = c.model.step(list(c.observer.x), 0.0, 5.0, 3600.0 + 20.0)[IDX_AIR]
    c.verify_cut_forecasts(clock[0] + 20.0, predicted + 0.01)
    summary = new.controller.forecast_summary()["1h"]
    assert summary["abs_max_c"] == pytest.approx(0.01) and summary["last_c"] == pytest.approx(0.01)
    assert summary["evaluated"] == 1


def test_stale_state_with_changed_base_keeps_only_raw_learning():
    clock = [T0]
    _old, saved = learned_state(clock)
    clock[0] += 30 * 3600
    new = make(clock, FloorModelParams.default_for_power(1000))
    assert not new.load_state(saved)
    assert new.manager.state.validated.is_prior()
    assert new.manager.events[-1]["kind"] == "base_changed"


def test_base_identity_rounding_and_fields():
    p = FloorModelParams.default_for_power(890)
    assert p.base_id() == replace(p, C_s=p.C_s + 1e-9).base_id()
    assert p.base_id() != replace(p, G_we=p.G_we * 1.001).base_id()
    assert p.base_id() != replace(p, power_w=891).base_id()
    assert len(p.base_id()) == 16


# -- 4. shape of the model JSON -----------------------------------------------------------------

GOOD = {"params": {"C_s": 1500, "C_a": 2937.2, "C_w": 81348.2, "G_sa": 104.59, "G_aw": 35.9, "G_ae": 0.5, "G_we": 146.37}}


@pytest.mark.parametrize("data", [
    [], "text", 3, None,
    {"params": []}, {"params": "x"}, {"params": {**GOOD["params"], "C_s": "1500"}},
    {"params": {**GOOD["params"], "G_we": True}}, {"params": {**GOOD["params"], "C_a": {"v": 1}}},
    {"params": {k: v for k, v in GOOD["params"].items() if k != "G_aw"}},
])
def test_wrong_shape_raises_value_error(data):
    with pytest.raises(ValueError):
        FloorModelParams.from_dict(data, power_w=890)


def test_power_must_be_a_number():
    with pytest.raises(ValueError):
        FloorModelParams.from_dict({**GOOD, "power_w": "890"})
    with pytest.raises(ValueError):
        FloorModelParams.from_dict(GOOD)
    assert FloorModelParams.from_dict({**GOOD, "power_w": 890}).power_w == 890


# -- 5. learning manager --------------------------------------------------------------------------


def test_model_after_start_without_power_creates_the_manager():
    """The former behaviour no longer happens."""
    clock = [T0]
    a = FloorPredictAlgorithm("room", 30, None, clock=lambda: clock[0], learning=LearningConfig())
    assert a.manager is None
    a.set_model(FloorModelParams.default_for_power(890), "file:room.json")
    assert a.manager is not None and a.manager.prior_source == "file:room.json"
    a.last_measurement_ts = clock[0]
    a.calculate(19.5, 19.0, 5.0, hvac_mode="heat", force=True)
    clock[0] += 3 * 3600
    assert a.learning_due()


def test_model_removed_then_restored_recreates_the_manager():
    clock = [T0]
    a = make(clock)
    a.set_model(None, "none")
    assert a.manager is None
    a.set_model(FloorModelParams.default_for_power(890), "file:room.json")
    assert a.manager is not None


def test_disabled_learning_keeps_the_manager_without_proposals():
    clock = [T0]
    a = FloorPredictAlgorithm("room", 30, None, clock=lambda: clock[0], learning=LearningConfig(enabled=False))
    a.set_model(FloorModelParams.default_for_power(890), "file:room.json")
    assert a.manager is not None and a.manager.cfg.enabled is False


def test_no_learning_configuration_means_no_manager():
    clock = [T0]
    a = FloorPredictAlgorithm("room", 30, None, clock=lambda: clock[0], learning=None)
    a.set_model(FloorModelParams.default_for_power(890), "file:room.json")
    assert a.manager is None


# -- additions ---------------------------------------------------------------------------------------


def test_plugin_version_matches_the_manifest_and_is_published():
    with open(os.path.join(ROOT, "custom_components", "vtherm_floorpredict", "manifest.json"), encoding="utf-8") as f:
        assert json.load(f)["version"] == PLUGIN_VERSION
    clock = [T0]
    a = make(clock)
    assert a.diagnostics()["plugin_version"] == PLUGIN_VERSION
    assert a.diagnostics()["learning"]["base_id"] == a.manager.base_id
