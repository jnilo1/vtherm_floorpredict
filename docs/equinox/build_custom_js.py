"""Build ``floorpredict.custom.js``, the FloorPredict regulation dashboard for Equinox.

Equinox (KipK/equinox) loads ``/local/equinox/dash/custom.js`` when the card
has ``additional_dashboards: custom``. The dashboard format is declarative
(schema_version 1, see Equinox ``docs/regulation-dashboard.md``); it is built
here with small helpers so that the conditions and the fr/en texts stay
consistent, then embedded as JSON in the JavaScript module.

Standard / debug: Equinox has no condition on a section and no source for an
arbitrary entity, but its dialog reads ``dashboard.sections`` at every render.
The module therefore exposes ``sections`` as a getter that returns the debug
sections only while ``input_boolean.floorpredict_debug`` is ``on`` (read from the
``hass`` object of the Home Assistant frontend). Items carry an optional
``floorpredict_view`` marker ("standard" or "debug") filtered the same way.

Usage: python docs/equinox/build_custom_js.py [--check]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "floorpredict.custom.js"
MANIFEST = HERE.parent.parent / "custom_components" / "vtherm_floorpredict" / "manifest.json"
# The version of the build is only written in the header of the module; the panel shows the
# ``plugin_version`` published by the plugin that drives the room.
PLUGIN_VERSION = json.loads(MANIFEST.read_text())["version"]
DEBUG_ENTITY = "input_boolean.floorpredict_debug"
BEGIN = "/* FLOORPREDICT-DASHBOARD-JSON-BEGIN */"
END = "/* FLOORPREDICT-DASHBOARD-JSON-END */"

FR: dict[str, str] = {}
EN: dict[str, str] = {}


def t(key: str, fr: str, en: str) -> str:
    """Register a translation and return its key."""
    if key in FR and (FR[key], EN[key]) != (fr, en):
        raise ValueError(f"translation key {key} defined twice with different texts")
    FR[key], EN[key] = fr, en
    return key


# -- conditions ---------------------------------------------------------------

def var(path: str) -> dict:
    return {"var": path}


def eq(path: str, value) -> dict:
    return {"==": [var(path), value]}


def ne(path: str, value) -> dict:
    return {"!=": [var(path), value]}


def not_(cond) -> dict:
    return {"!": cond}


def and_(*conds) -> dict:
    return {"and": list(conds)}


def or_(*conds) -> dict:
    return {"or": list(conds)}


DIAG = var("diagnostic/mode")
ACTIVE = and_(DIAG, eq("diagnostic/inputs/hvac_mode", "heat"), not_(var("diagnostic/inputs/power_shedding")))
PREDICTIVE = and_(ACTIVE, eq("diagnostic/mode", "predictive"))
HEATING = and_(PREDICTIVE, var("diagnostic/heating"))
IDLE = and_(PREDICTIVE, not_(var("diagnostic/heating")))


# -- blocks -------------------------------------------------------------------

def hero(key: str, fr: tuple[str, str], en: tuple[str, str], icon: str, tone: str, when) -> dict:
    return {
        "type": "hero_status",
        "title_key": t(f"{key}.title", fr[0], en[0]),
        "subtitle_key": t(f"{key}.subtitle", fr[1], en[1]),
        "icon": icon,
        "tone": tone,
        "visible_if": when,
    }


def metric(key: str, fr: str, en: str, path: str, *, source: str = "diagnostic", **kw) -> dict:
    return {"label_key": t(key, fr, en), "source": source, "path": path, **kw}


def temp(key: str, fr: str, en: str, path: str, digits: int = 2, **kw) -> dict:
    return metric(key, fr, en, path, unit="°C", digits=digits, format="number", **kw)


def grid(metrics: list[dict], title: str | None = None, columns: int | None = None, **kw) -> dict:
    out = {"type": "metric_grid", "metrics": metrics, **kw}
    if title:
        out["title_key"] = title
    if columns:
        out["columns"] = columns
    return out


def note(key: str, fr: str, en: str, tone: str = "muted", icon: str = "mdi:information-outline", **kw) -> dict:
    return {"type": "section_note", "text_key": t(key, fr, en), "tone": tone, "icon": icon, **kw}


def label(key: str, fr: str, en: str, tone: str, icon: str) -> dict:
    return {"label_key": t(key, fr, en), "tone": tone, "icon": icon}


def series(key: str, fr: str, en: str, entity: str, attribute: str, unit: str, scale: str, color: str) -> dict:
    return {
        "entity": entity, "attribute": attribute, "label_key": t(key, fr, en),
        "unit": unit, "scale_group": scale, "color": color,
    }


def history(title: str, range_: str, items: list[dict]) -> dict:
    return {
        "type": "history", "title_key": title, "range": range_, "series": items,
        "options": {"tooltip": True, "legend": True, "scales": True, "tools": False,
                    "date_picker": False, "entity_picker": False, "range_picker": False},
    }


def action(id_: str, key: str, fr: str, en: str, icon: str, service: str, entity: str,
           confirm_fr: str, confirm_en: str, **kw) -> dict:
    return {
        "type": "action", "id": id_, "label_key": t(key, fr, en), "icon": icon, "service": service,
        "target": {"entity_id": entity},
        "confirmation": {"enabled": True, "text_key": t(f"{key}.confirm", confirm_fr, confirm_en)},
        **kw,
    }


AIR_COLOR, SETPOINT_COLOR, POWER_COLOR = "#e4572e", "#4c78a8", "#f2a541"
AIR_EST_COLOR, SLAB_COLOR, WALL_COLOR = "#b279a2", "#9d755d", "#72b7b2"


# -- sections -----------------------------------------------------------------

def section_now() -> dict:
    heroes = [
        hero("now.hero.unavailable", ("Diagnostic FloorPredict indisponible", "Le capteur de diagnostic ne publie rien : vérifier que le thermostat utilise bien FloorPredict."),
             ("FloorPredict diagnostics unavailable", "The diagnostics sensor publishes nothing: check that the thermostat uses FloorPredict."),
             "mdi:alert-circle-outline", "warning", not_(DIAG)),
        hero("now.hero.off", ("Chauffage à l'arrêt", "Le thermostat n'est pas en mode chauffage : FloorPredict ne décide rien."),
             ("Heating off", "The thermostat is not in heat mode: FloorPredict takes no decision."),
             "mdi:power", "muted", and_(DIAG, ne("diagnostic/inputs/hvac_mode", "heat"))),
        hero("now.hero.shedding", ("Délestage en cours", "Le gestionnaire de puissance a coupé le chauffage ; FloorPredict reprendra à la fin du délestage."),
             ("Load shedding", "The power manager has switched the heating off; FloorPredict resumes when the shedding ends."),
             "mdi:transmission-tower-off", "warning",
             and_(DIAG, eq("diagnostic/inputs/hvac_mode", "heat"), var("diagnostic/inputs/power_shedding"))),
        hero("now.hero.fallback", ("Régulation de secours", "Le modèle n'est pas utilisé : marche/arrêt simple autour de la consigne (−0,3 / +0,2 °C)."),
             ("Fallback regulation", "The model is not used: simple on/off around the setpoint (−0.3 / +0.2 °C)."),
             "mdi:shield-alert-outline", "warning", and_(ACTIVE, ne("diagnostic/mode", "predictive"))),
        hero("now.hero.last_cycle", ("Dernier cycle de chauffe", "Le chauffage s'arrête au cours de ce cycle ; la chaleur stockée dans la dalle fera ensuite monter l'air jusqu'à la consigne."),
             ("Last heating cycle", "Heating stops during this cycle; the heat stored in the slab will then bring the air up to the setpoint."),
             "mdi:radiator", "ok", and_(HEATING, eq("diagnostic/last_reason", "cut_partial"))),
        hero("now.hero.heating_cut", ("Chauffe, coupure prévue", "Le chauffage s'arrêtera avant que l'air n'atteigne la consigne : la dalle continue de chauffer la pièce après la coupure."),
             ("Heating, cut planned", "Heating will stop before the air reaches the setpoint: the slab keeps warming the room after the cut."),
             "mdi:radiator", "ok",
             and_(HEATING, ne("diagnostic/last_reason", "cut_partial"), eq("diagnostic/next_event/kind", "cut"),
                  var("diagnostic/next_event/at_iso"))),
        hero("now.hero.heating_long", ("Chauffe", "La coupure n'est pas prévue dans les 8 prochaines heures."),
             ("Heating", "No cut is expected within the next 8 hours."),
             "mdi:radiator", "ok",
             and_(HEATING, ne("diagnostic/last_reason", "cut_partial"), eq("diagnostic/next_event/kind", "cut"),
                  not_(var("diagnostic/next_event/at_iso")))),
        hero("now.hero.heating", ("Chauffe", "Le modèle coupera quand le pic de montée libre prévu atteindra la consigne."),
             ("Heating", "The model cuts when the predicted free-rise peak reaches the setpoint."),
             "mdi:radiator", "ok",
             and_(HEATING, ne("diagnostic/last_reason", "cut_partial"), not_(var("diagnostic/next_event/kind")))),
        hero("now.hero.rising", ("Arrêté, l'air monte encore", "La dalle restitue la chaleur stockée : l'air continue de monter jusqu'au pic prévu."),
             ("Off, the air is still rising", "The slab releases its stored heat: the air keeps rising up to the predicted peak."),
             "mdi:trending-up", "info", and_(IDLE, eq("diagnostic/next_event/kind", "peak"))),
        hero("now.hero.relight", ("Arrêté, rallumage prévu", "Le chauffage reprendra quand l'air passera sous le seuil de rallumage."),
             ("Off, relight expected", "Heating resumes when the air falls below the relight threshold."),
             "mdi:radiator-off", "info",
             and_(IDLE, eq("diagnostic/next_event/kind", "relight"), var("diagnostic/next_event/at_iso"))),
        hero("now.hero.idle_long", ("Arrêté", "Pas de rallumage prévu dans les 12 prochaines heures."),
             ("Off", "No relight expected within the next 12 hours."),
             "mdi:radiator-off", "muted",
             and_(IDLE, eq("diagnostic/next_event/kind", "relight"), not_(var("diagnostic/next_event/at_iso")))),
        hero("now.hero.idle", ("Arrêté", "En attente de la prochaine décision."),
             ("Off", "Waiting for the next decision."),
             "mdi:radiator-off", "muted", and_(IDLE, not_(var("diagnostic/next_event/kind")))),
    ]
    holds = [
        note("now.note.rising", "Rallumage différé : la chaleur encore stockée dans la dalle doit suffire à remonter l'air au-dessus du seuil (attente bornée à 3 h).",
             "Relight deferred: the heat still stored in the slab should bring the air back above the threshold (wait bounded to 3 h).",
             tone="info", icon="mdi:timer-sand", visible_if=and_(IDLE, eq("diagnostic/last_reason", "rising"))),
        note("now.note.min_off", "Délai minimal entre deux chauffes en cours.",
             "Minimum time between two heating pulses in progress.",
             tone="info", icon="mdi:timer-sand", visible_if=and_(IDLE, eq("diagnostic/last_reason", "min_off_hold"))),
        note("now.note.hard_cut", "Coupure de sécurité : l'air dépasse la consigne de plus de 0,3 °C.",
             "Safety cut: the air is more than 0.3 °C above the setpoint.",
             tone="warning", icon="mdi:shield-alert-outline", visible_if=and_(ACTIVE, eq("diagnostic/last_reason", "hard_cut"))),
        note("now.note.slab_cut", "Coupure de sécurité : la dalle estimée par le modèle atteint 27 °C.",
             "Safety cut: the slab temperature estimated by the model reaches 27 °C.",
             tone="warning", icon="mdi:shield-alert-outline", visible_if=and_(ACTIVE, eq("diagnostic/last_reason", "slab_cut"))),
        note("now.note.slab_limited", "Consigne non atteinte : la dalle estimée limite la chauffe depuis un jour ou plus. Température calculée, pas mesurée : vérifier la puissance, la surface et le modèle déclarés.",
             "Setpoint not reached: the estimated slab has been limiting the heating for a day or more. Calculated temperature, not measured: check the declared power, floor area and model.",
             tone="warning", icon="mdi:thermometer-alert", visible_if=and_(ACTIVE, eq("diagnostic/slab_limited", True))),
    ]
    readings = grid([
        temp("now.air", "Air mesuré", "Measured air", "inputs/current"),
        metric("now.setpoint", "Consigne", "Setpoint", "temperature", source="climate", unit="°C", digits=1, format="number"),
        metric("now.power", "Puissance (cycle en cours)", "Power (current cycle)", "applied_power_current_cycle",
               unit="%", digits=0, format="number", value_multiplier=100),
        temp("now.ext", "Extérieur", "Outdoor", "inputs/ext", digits=1),
    ], columns=2)
    timestamps = grid([
        metric("now.measurement.at", "Dernier relevé d'air", "Latest air reading", "last_measurement_iso", format="datetime"),
        # last message of the device: later than the reading on a plateau with VTherm's last
        # seen option, or after a restart until the next change of temperature
        metric("now.contact.at", "Dernier message de la sonde", "Latest sensor message", "last_contact_iso", format="datetime"),
        metric("now.decision.age", "Dernière décision il y a", "Last decision ago", "last_decision_age_min",
               format="duration_s", value_multiplier=60, digits=1),
    ], columns=3)
    # a forecast without a due time: no relight within the 12 h horizon, no cut within 8 h
    no_due = not_(var("diagnostic/next_event/at_iso"))
    kind_status = {
        "type": "status",
        "label_key": t("now.next.kind", "Prochain événement", "Next event"),
        "source": "diagnostic", "path": "next_event/kind", "align": "center",
        "map": {
            "cut": label("now.next.kind.cut", "Coupure", "Cut", "ok", "mdi:power-plug-off-outline"),
            "peak": label("now.next.kind.peak", "Pic de l'air", "Air peak", "info", "mdi:summit"),
            "relight": label("now.next.kind.relight", "Rallumage", "Relight", "info", "mdi:power-plug-outline"),
        },
        "fallback": label("now.next.kind.none", "Aucun", "None", "muted", "mdi:minus-circle-outline"),
        # hidden when the plugin publishes no forecast (before 0.3.2, fallback mode, off), and when the
        # forecast has no due time (the status below says so)
        "visible_if": and_(PREDICTIVE, var("diagnostic/next_event/kind"), not_(no_due)),
    }
    kind_far_status = {
        "type": "status",
        "label_key": "now.next.kind",
        "source": "diagnostic", "path": "next_event/kind", "align": "center",
        "map": {
            "cut": label("now.next.kind.cut_far", "Pas de coupure avant 8 h", "No cut within 8 h", "info", "mdi:radiator"),
            "relight": label("now.next.kind.relight_far", "Pas de rallumage avant 12 h", "No relight within 12 h", "muted", "mdi:power-plug-off-outline"),
            "peak": label("now.next.kind.peak", "Pic de l'air", "Air peak", "info", "mdi:summit"),
        },
        "fallback": label("now.next.kind.none", "Aucun", "None", "muted", "mdi:minus-circle-outline"),
        "visible_if": and_(PREDICTIVE, var("diagnostic/next_event/kind"), no_due),
    }
    next_grid = grid([
        metric("now.next.at", "Heure estimée", "Estimated time", "next_event/at_iso", format="datetime",
               visible_if=not_(no_due)),
        metric("now.next.in", "Dans", "In", "next_event/in_min", format="duration_s", value_multiplier=60, digits=1,
               visible_if=not_(no_due)),
        temp("now.next.cut_target", "Air visé au pic", "Targeted air peak", "next_event/temp_c",
             visible_if=eq("diagnostic/next_event/kind", "cut")),
        temp("now.next.peak", "Pic prévu", "Predicted peak", "next_event/temp_c",
             visible_if=eq("diagnostic/next_event/kind", "peak")),
        temp("now.next.threshold", "Seuil de rallumage", "Relight threshold", "next_event/temp_c",
             visible_if=eq("diagnostic/next_event/kind", "relight")),
        metric("now.next.relight_after_peak", "Puis rallumage vers", "Then relight around", "relight_forecast/at_iso",
               format="datetime", visible_if=eq("diagnostic/next_event/kind", "peak")),
    ], visible_if=and_(PREDICTIVE, var("diagnostic/next_event/kind")))
    model_status = {
        "type": "status",
        "label_key": t("now.model", "Modèle", "Model"),
        "source": "diagnostic", "path": "state", "align": "center",
        "map": {
            "predictive": label("status.model.predictive", "Utilisé", "In use", "ok", "mdi:check-circle-outline"),
            "fallback": label("status.model.fallback", "Secours (marche/arrêt)", "Fallback (on/off)", "warning", "mdi:alert-outline"),
            "no_model": label("status.model.no_model", "Absent", "Missing", "danger", "mdi:close-circle-outline"),
            "inactive": label("status.model.inactive", "Inactif", "Inactive", "muted", "mdi:minus-circle-outline"),
        },
        "fallback": {"tone": "muted", "icon": "mdi:help-circle-outline"},
        "fallback_show_value": True,
    }
    # full-width line with the name of the plugin that really drives the room and the version it
    # publishes (side by side: a ``status`` would put the version under the name)
    plugin_line = [{
        "type": "value",
        "label_key": t(f"now.plugin.{algorithm}", name, name),
        "source": "diagnostic", "path": "plugin_version",
    } for algorithm, name in (("floorpredict", "FloorPredict"),)]
    return {
        "id": "now",
        "title_key": t("sections.now.title", "Maintenant", "Now"),
        "summary_key": t("sections.now.summary", "Ce que fait le chauffage et ce qui va changer", "What the heating does and what comes next"),
        "icon": "mdi:radiator",
        "items": heroes + plugin_line + holds + [
            timestamps,
            readings,
            {"type": "layout_grid", "min_width": 150, "stretch_items": False, "items": [kind_status, kind_far_status, model_status]},
            next_grid,
            note("now.note.timestamps",
                 "L'air vient du dernier relevé de la sonde ; l'état, les heures et les températures prévues viennent de la dernière décision du modèle équivalent (pas forcément au même instant) et se précisent à chaque cycle.",
                 "The air comes from the latest sensor reading; the state, times and forecast temperatures come from the latest decision of the equivalent model (not necessarily the same time) and are refined at every cycle."),
        ],
    }


def section_day() -> dict:
    return {
        "id": "day",
        "title_key": t("sections.day.title", "24 heures", "24 hours"),
        "summary_key": t("sections.day.summary", "Température, consigne et chauffe sur la dernière journée", "Temperature, setpoint and heating over the last day"),
        "icon": "mdi:chart-line",
        "items": [
            history(t("day.graph.title", "Air, consigne et puissance (24 h)", "Air, setpoint and power (24 h)"), "24h", [
                series("day.graph.air", "Air mesuré", "Measured air", "$climate_entity", "current_temperature", "°C", "temperature", AIR_COLOR),
                series("day.graph.setpoint", "Consigne", "Setpoint", "$climate_entity", "temperature", "°C", "temperature", SETPOINT_COLOR),
                series("day.graph.power", "Puissance", "Power", "$climate_entity", "power_percent", "%", "power", POWER_COLOR),
            ]),
            grid([
                metric("day.pulses", "Chauffes", "Heating pulses", "pulses_24h", digits=0, format="number"),
                metric("day.heating_time", "Temps de chauffe", "Heating time", "heating_hours_24h",
                       format="duration_s", value_multiplier=3600, digits=1),
                metric("day.heating_ratio", "Part du temps", "Share of time", "heating_ratio_24h",
                       unit="%", digits=0, format="number", value_multiplier=100),
                temp("day.air_min", "Air minimum", "Lowest air", "air_min_24h_c"),
                temp("day.air_max", "Air maximum", "Highest air", "air_max_24h_c"),
                metric("day.window", "Période couverte", "Period covered", "heating_window_h",
                       format="duration_s", value_multiplier=3600, digits=1),
            ], columns=3),
            note("day.note",
                 "Temps de chauffe : durée équivalente à pleine puissance (puissance appliquée cumulée). La période couverte est plus courte que 24 h après une réinstallation. Minimum et maximum à la résolution de l'heure.",
                 "Heating time: full-power equivalent duration (applied power accumulated). The covered period is shorter than 24 h after a reinstall. Minimum and maximum at hour resolution."),
        ],
    }


def section_health() -> dict:
    return {
        "id": "health",
        "title_key": t("sections.health.title", "Santé", "Health"),
        "summary_key": t("sections.health.summary", "Le régulateur dispose-t-il de ce qu'il lui faut ?", "Does the regulator have what it needs?"),
        "icon": "mdi:stethoscope",
        "items": [
            # two rows of three: the model, then the sensor
            {"type": "layout_grid", "min_width": 180, "items": [
                {
                    "type": "status", "label_key": t("health.model", "Modèle thermique", "Thermal model"),
                    "source": "diagnostic", "path": "state", "align": "center",
                    "map": {
                        "predictive": label("health.model.ok", "Chargé et utilisé", "Loaded and in use", "ok", "mdi:check-circle-outline"),
                        "fallback": label("health.model.fallback", "Écarté (secours)", "Set aside (fallback)", "warning", "mdi:alert-outline"),
                        "no_model": label("health.model.missing", "Absent", "Missing", "warning", "mdi:alert-outline"),
                        "inactive": label("health.model.inactive", "FloorPredict inactif", "FloorPredict inactive", "muted", "mdi:minus-circle-outline"),
                    },
                    "fallback": {"tone": "muted", "icon": "mdi:help-circle-outline"},
                    "fallback_show_value": True,
                },
                {
                    "type": "status", "label_key": t("health.innovation", "Modèle et mesure", "Model and reading"),
                    "source": "diagnostic", "path": "innovation_c", "align": "center", "map": {},
                    "ranges": [
                        {"min": -0.1, "max": 0.1, **label("health.innovation.ok", "Accord normal", "Normal agreement", "ok", "mdi:check-circle-outline")},
                        {"max": -0.100001, **label("health.innovation.high", "Écart inhabituel", "Unusual gap", "warning", "mdi:alert-outline")},
                        {"min": 0.100001, **label("health.innovation.high", "Écart inhabituel", "Unusual gap", "warning", "mdi:alert-outline")},
                    ],
                    "fallback": label("health.innovation.unknown", "Inconnu", "Unknown", "muted", "mdi:help-circle-outline"),
                },
                {
                    "type": "status", "label_key": t("health.learning", "Apprentissage", "Learning"),
                    "source": "diagnostic", "path": "learning/forecasts_frozen/1h/evaluated", "align": "center", "map": {},
                    "ranges": [
                        {"min": 0.5, **label("health.learning.ok", "Prévisions évaluées", "Forecasts evaluated", "ok", "mdi:check-circle-outline")},
                        {"max": 0.5, **label("health.learning.none", "Aucune prévision évaluée", "No forecast evaluated", "warning", "mdi:alert-outline")},
                    ],
                    "fallback": label("health.learning.unknown", "Inconnu", "Unknown", "muted", "mdi:help-circle-outline"),
                },
                {
                    "type": "status", "label_key": t("health.sensor", "Valeur de température", "Temperature value"),
                    "source": "diagnostic", "path": "measurement_age_min", "align": "center", "map": {},
                    "ranges": [
                        {"max": 45, **label("health.sensor.ok", "Valeur récente", "Recent value", "ok", "mdi:check-circle-outline")},
                        {"min": 45.000001, **label("health.sensor.old", "Pas de nouvelle valeur depuis 45 min", "No new value for 45 min", "warning", "mdi:thermometer-alert")},
                    ],
                    "fallback": label("health.sensor.unknown", "Inconnu", "Unknown", "muted", "mdi:help-circle-outline"),
                },
                {
                    # the contact of the device (VTherm's date, advanced at every message by its
                    # last seen option); the dead-sensor policy counts on it
                    "type": "status", "label_key": t("health.contact", "Communication de la sonde", "Sensor communication"),
                    "source": "diagnostic", "path": "contact_age_min", "align": "center", "map": {},
                    "ranges": [
                        {"max": 45, **label("health.contact.ok", "Message récent", "Recent message", "ok", "mdi:check-circle-outline")},
                        {"min": 45.000001, **label("health.contact.old", "Pas de message depuis 45 min", "No message for 45 min", "warning", "mdi:access-point-network-off")},
                    ],
                    "fallback": label("health.contact.unknown", "Inconnu", "Unknown", "muted", "mdi:help-circle-outline"),
                },
                {
                    # where the date of the value comes from; "unknown": not observed, stale
                    "type": "status", "label_key": t("health.value_date", "Datation de la valeur", "Value dating"),
                    "source": "diagnostic", "path": "value_date_source", "align": "center",
                    "map": {
                        "entity": label("health.value_date.entity", "Datée par la sonde", "Dated by the sensor", "ok", "mdi:check-circle-outline"),
                        "vtherm": label("health.value_date.vtherm", "Datée par VTherm", "Dated by VTherm", "ok", "mdi:check-circle-outline"),
                        "legacy": label("health.value_date.legacy", "Datée à la lecture", "Dated when read", "muted", "mdi:clock-outline"),
                        "unknown": label("health.value_date.unknown", "Date inconnue : valeur non utilisée", "Unknown date: value not used", "warning", "mdi:calendar-question"),
                    },
                    "fallback": label("health.value_date.none", "Non déclarée", "Not declared", "muted", "mdi:help-circle-outline"),
                },
            ]},
            {"type": "layout_grid", "min_width": 180, "stretch_items": False, "items": [
                {
                    "type": "status", "label_key": t("learning.status", "État de l'apprentissage", "Learning status"),
                    "source": "diagnostic", "path": "learning/status", "align": "center",
                    "map": {
                        "prior": label("learning.status.prior", "A priori commun", "Common prior", "muted", "mdi:book-open-outline"),
                        "learning": label("learning.status.learning", "Apprentissage", "Learning", "info", "mdi:school-outline"),
                        "provisional": label("learning.status.provisional", "Candidat en validation", "Candidate under validation", "info", "mdi:timer-sand"),
                        "validated": label("learning.status.validated", "Jeu appris validé", "Learned set validated", "ok", "mdi:check-circle-outline"),
                        "rolled_back": label("learning.status.rolled_back", "Retour au dernier jeu fiable", "Back to the last reliable set", "warning", "mdi:undo-variant"),
                        "insufficient": label("learning.status.insufficient", "Données insuffisantes", "Insufficient data", "muted", "mdi:database-off-outline"),
                    },
                    "fallback": label("learning.status.unknown", "Inconnu", "Unknown", "muted", "mdi:help-circle-outline"),
                },
            ]},
            grid([
                metric("learning.reason", "Raison", "Reason", "learning/reason"),
            ], columns=1),
            grid([
                metric("learning.source", "Source du modèle", "Model source", "learning/model_source"),
                metric("learning.last", "Dernière adaptation", "Last adaptation", "learning/last_adaptation/iso", format="datetime"),
            ], columns=2),
            note("health.note",
                 "Beaucoup de sondes n'envoient rien tant que la température ne change pas. Valeur de température : âge de la dernière valeur différente ; communication de la sonde : dernier message reçu (avec l'option « last seen » de VTherm, chaque message compte) ; une date de valeur inconnue suspend l'apprentissage. Un écart inhabituel entre le modèle et la mesure peut venir du soleil, d'une présence, d'une fenêtre ou du modèle lui-même. Apprentissage : au moins une prévision à 1 h comparée à la mesure ; après une adaptation ou une réinitialisation, le compte repart de zéro et le voyant reste orange environ 1 h 30.",
                 "Many sensors send nothing while the temperature does not change. Temperature value: age of the last different value; sensor communication: latest message received (with VTherm's last seen option, every message counts); an unknown value date suspends the learning. An unusual gap between model and reading may come from sun, occupancy, a window or the model itself. Learning: at least one 1 h forecast compared with the reading; after an adaptation or a reset the count restarts from zero and the light stays orange for about 1 h 30."),
            action("debug-on", "actions.debug_on", "Afficher le diagnostic", "Show diagnostics", "mdi:bug-outline",
                   "input_boolean.turn_on", DEBUG_ENTITY,
                   "Afficher les sections de diagnostic (apprentissage, états du modèle, prévisions, paramètres) ?",
                   "Show the diagnostic sections (learning, model states, forecasts, parameters)?",
                   floorpredict_view="standard"),
            action("debug-off", "actions.debug_off", "Masquer le diagnostic", "Hide diagnostics", "mdi:eye-off-outline",
                   "input_boolean.turn_off", DEBUG_ENTITY,
                   "Revenir à l'affichage standard (trois sections) ?",
                   "Back to the standard view (three sections)?",
                   floorpredict_view="debug"),
        ],
    }


def section_learning() -> dict:
    """Learning details (debug view). The minimal display (status, reason, model
    source, last adaptation) is in Health, the current mode in Now."""
    return {
        "id": "learning",
        "title_key": t("sections.learning.title", "Apprentissage", "Learning"),
        "summary_key": t("sections.learning.summary", "Multiplicateurs, repère de service et décisions", "Multipliers, service reference and decisions"),
        "icon": "mdi:school-outline",
        "items": [
            grid([
                metric("learning.k_gain", "Gain effectif ×", "Effective gain ×", "learning/current/k_gain", digits=2, format="number"),
                metric("learning.k_time", "Échelle de temps ×", "Time scale ×", "learning/current/k_time", digits=2, format="number"),
                metric("learning.k_rest", "Restitution ×", "Restitution ×", "learning/current/k_rest", digits=2, format="number"),
            ], title=t("learning.grid.title", "Multiplicateurs en service", "Multipliers in use"), columns=3),
            grid([
                metric("learning.service.hours", "Maintien observé", "Holding observed", "learning/service/current/hours", unit="h", digits=1, format="number"),
                metric("learning.service.episodes", "Épisodes informatifs", "Informative episodes", "learning/service/current/episodes", digits=0, format="number"),
                metric("learning.sequences", "Séquences dans le tampon (7 j)", "Sequences in the buffer (7 d)", "learning/sequences_in_buffer", digits=0, format="number"),
            ], title=t("learning.service.title", "Repère de service (24 h et 2 épisodes requis)", "Service reference (24 h and 2 episodes required)"), columns=3),
            grid([
                metric("learning.validated", "Adaptations validées", "Validated adaptations", "learning/counters/validated", digits=0, format="number"),
                metric("learning.refused", "Refus", "Refusals", "learning/counters/refused", digits=0, format="number"),
                metric("learning.rolled_back", "Retours", "Rollbacks", "learning/counters/rolled_back", digits=0, format="number"),
                metric("learning.retries", "Réessais", "Retries", "learning/counters/retries", digits=0, format="number"),
            ], title=t("learning.counters.title", "Décisions de l'apprentissage", "Learning decisions"), columns=4),
            note("learning.note",
                 "Le plugin part d'un a priori commun et corrige trois multiplicateurs bornés quand ses prévisions le justifient, puis les valide sur les mesures suivantes contre l'ancien jeu. Aucune adaptation n'est proposée avant le repère de service. Un gain effectif différent de 1 compense indistinctement pertes, voisins, extérieur supposé et puissance réelle : ce n'est pas une mesure de la puissance.",
                 "The plugin starts from a common prior and corrects three bounded multipliers when its forecasts justify it, then validates them on the following readings against the previous set. No adaptation is proposed before the service reference. An effective gain different from 1 compensates losses, neighbours, the assumed outdoor temperature and the real power alike: it is not a power measurement."),
        ],
    }


def section_model_states() -> dict:
    return {
        "id": "model_states",
        "title_key": t("sections.model_states.title", "États du modèle", "Model states"),
        "summary_key": t("sections.model_states.summary", "Nœuds estimés par l'observateur et dernière décision", "Nodes estimated by the observer and last decision"),
        "icon": "mdi:layers-triple-outline",
        "items": [
            grid([
                temp("debug.slab", "Dalle estimée", "Estimated slab", "t_slab_est_c"),
                temp("debug.air_est", "Air estimé", "Estimated air", "t_air_est_c"),
                temp("debug.wall", "Murs estimés", "Estimated walls", "t_wall_est_c"),
                temp("debug.air", "Air mesuré", "Measured air", "inputs/current"),
                metric("debug.innovation", "Innovation (mesuré − prédit)", "Innovation (measured − predicted)", "innovation_c",
                       unit="°C", digits=2, format="number"),
                metric("debug.innovation_sum", "Somme des innovations", "Sum of innovations", "innovation_sum_c", unit="°C", digits=2, format="number"),
            ], columns=3),
            grid([
                metric("debug.reason", "Dernière raison", "Last reason", "last_reason"),
                metric("debug.decisions", "Décisions", "Decisions", "decisions", digits=0, format="number"),
                metric("debug.corrections", "Recalages", "Corrections", "corrections", digits=0, format="number"),
                temp("debug.peak", "Pic prédit", "Predicted peak", "predicted_peak_c", digits=2),
                temp("debug.peak_target", "Pic visé", "Targeted peak", "peak_target_c", digits=2),
                metric("debug.peak_margin", "Prédit − visé", "Predicted − target", "peak_margin_c", unit="°C", digits=2, format="number"),
                metric("debug.peak_in", "Pic dans", "Peak in", "predicted_peak_in_min", format="duration_s", value_multiplier=60, digits=1,
                       visible_if=or_(HEATING, eq("diagnostic/next_event/kind", "peak"))),
                metric("debug.on_percent", "Commande", "Command", "on_percent", unit="%", digits=0, format="number", value_multiplier=100),
                metric("debug.u_mean", "Puissance moyenne (intervalle)", "Mean power (interval)", "applied_power_mean_last_interval",
                       unit="%", digits=0, format="number", value_multiplier=100),
                metric("debug.last_on", "Dernier allumage", "Last on", "last_on_iso", format="datetime"),
                metric("debug.last_off", "Dernière coupure", "Last off", "last_off_iso", format="datetime"),
                metric("debug.rising_since", "Attente de montée depuis", "Rising wait since", "rising_since_iso", format="datetime"),
            ], title=t("debug.decision.title", "Décision", "Decision"), columns=3),
            history(t("debug.graph.states", "Air mesuré et nœuds estimés (12 h)", "Measured air and estimated nodes (12 h)"), "12h", [
                series("debug.graph.air", "Air mesuré", "Measured air", "$climate_entity", "current_temperature", "°C", "air", AIR_COLOR),
                series("debug.graph.air_est", "Air estimé", "Estimated air", "$diagnostic_entity", "t_air_est_c", "°C", "air", AIR_EST_COLOR),
                series("debug.graph.setpoint", "Consigne", "Setpoint", "$climate_entity", "temperature", "°C", "air", SETPOINT_COLOR),
                series("debug.graph.slab", "Dalle estimée", "Estimated slab", "$diagnostic_entity", "t_slab_est_c", "°C", "slab", SLAB_COLOR),
                series("debug.graph.power", "Puissance", "Power", "$climate_entity", "power_percent", "%", "power", POWER_COLOR),
            ]),
            history(t("debug.graph.innovation", "Innovation et murs estimés (12 h)", "Innovation and estimated walls (12 h)"), "12h", [
                series("debug.graph.innovation_s", "Innovation", "Innovation", "$diagnostic_entity", "innovation_c", "°C", "innovation", AIR_EST_COLOR),
                series("debug.graph.wall", "Murs estimés", "Estimated walls", "$diagnostic_entity", "t_wall_est_c", "°C", "wall", WALL_COLOR),
            ]),
            note("debug.states.note",
                 "Modèle équivalent 3R3C : dalle, air et murs sont des nœuds d'un modèle ajusté, pas des températures physiques mesurées. La dalle estimée ne garantit pas la température de surface du sol. Recalages et somme des innovations : nombre et cumul des corrections du modèle par la mesure depuis la dernière réinitialisation.",
                 "Equivalent 3R3C model: slab, air and walls are nodes of a fitted model, not measured physical temperatures. The estimated slab does not guarantee the floor surface temperature. Corrections and sum of innovations: number and total of the model corrections by the reading since the last reset."),
        ],
    }


def section_forecasts() -> dict:
    hours = ("1h", "2h", "4h")

    def table(prefix: str, base: str, rows: list[tuple[str, str, str, str, dict]]) -> list[dict]:
        """One tile per (row, horizon), three columns: a table with the horizons as columns."""
        out = []
        for key, fr, en, field, kw in rows:
            for h in hours:
                out.append(metric(f"{prefix}.{key}.{h}", f"{fr} à {h[0]} h", f"{en} at {h[0]} h", f"{base}/{h}/{field}", **kw))
        return out

    count = {"digits": 0, "format": "number"}
    # temperatures and their gaps at two decimals
    temp3 = {"unit": "°C", "digits": 2, "format": "number"}
    learning = table("fc.l", "learning/forecasts_frozen", [
        ("evaluated", "Évaluées", "Evaluated", "evaluated", count),
        ("unevaluable", "Non évaluables", "Not evaluable", "unevaluable", count),
        ("cancelled", "Annulées", "Cancelled", "cancelled", count),
        ("bias", "Biais", "Bias", "bias_c", temp3),
        ("mae", "Erreur moyenne", "Mean abs. error", "mae_c", temp3),
    ])
    cut = table("fc.c", "forecasts", [
        ("evaluated", "Évaluées", "Evaluated", "evaluated", count),
        ("cancelled", "Annulées", "Cancelled", "cancelled", count),
        ("bias", "Biais", "Bias", "bias_c", temp3),
        ("mae", "Erreur moyenne", "Mean abs. error", "mae_c", temp3),
        ("max", "Erreur max", "Max abs. error", "abs_max_c", temp3),
    ])
    return {
        "id": "forecasts",
        "title_key": t("sections.forecasts.title", "Prévisions", "Forecasts"),
        "summary_key": t("sections.forecasts.summary", "Prévisions de l'apprentissage et montée libre après coupure, comparées à la mesure",
                         "Learning forecasts and free rise after the cut, compared with the reading"),
        "icon": "mdi:crystal-ball",
        "items": [
            grid(learning, title=t("fc.l.title", "Apprentissage : prévisions figées toutes les 30 min", "Learning: forecasts frozen every 30 min"), columns=3),
            note("fc.l.note",
                 "Ce sont les prévisions qui servent à l'apprentissage ; erreur = mesuré − prévu. Annulée : la commande a changé avant l'échéance (chauffe ou coupure). Non évaluable : pas de relevé près de l'échéance, puissance appliquée inconnue ou différente du scénario figé, ou interruption. Une adaptation repart d'un nouveau jeu de prévisions.",
                 "These are the forecasts the learning uses; error = measured − forecast. Cancelled: the command changed before the due time (heating or cut). Not evaluable: no reading near the due time, applied power unknown or different from the frozen scenario, or an interruption. An adaptation starts a new set of forecasts."),
            grid(cut, title=t("fc.c.title", "Régulation : montée libre prévue à chaque coupure", "Control: free rise forecast at each cut"), columns=3),
            note("fc.c.note",
                 "À chaque coupure, l'air est prévu en montée libre à 1, 2 et 4 h ; erreur = mesuré − prévu. Un rallumage avant l'échéance annule la prévision. L'erreur à 4 h n'est pas l'erreur sur le maximum après coupure, seule à compter pour la commande.",
                 "At each cut, the free-rise air is forecast at 1, 2 and 4 h; error = measured − forecast. A relight before the due time cancels the forecast. The 4 h error is not the error on the peak after the cut, the only one that matters for the control."),
        ],
    }


def section_model() -> dict:
    return {
        "id": "model",
        "title_key": t("sections.model.title", "Modèle et actions", "Model and actions"),
        "summary_key": t("sections.model.summary", "Paramètres du modèle équivalent et maintenance", "Equivalent model parameters and maintenance"),
        "icon": "mdi:tune-variant",
        "items": [
            grid([
                metric("model.plugin_version", "Version du plugin", "Plugin version", "plugin_version"),
                metric("model.power", "Puissance du modèle", "Model power", "model/power_w", unit="W", digits=0, format="number"),
                metric("model.tau1", "Constante rapide", "Fast time constant", "model/tau_h/0", unit="h", digits=1, format="number"),
                metric("model.tau2", "Constante moyenne", "Middle time constant", "model/tau_h/1", unit="h", digits=1, format="number"),
                metric("model.tau3", "Constante lente", "Slow time constant", "model/tau_h/2", unit="h", digits=1, format="number"),
            ], columns=3),
            grid([
                metric("model.C_s", "C dalle", "C slab", "model/C_s", unit="kJ/K", digits=0, format="number"),
                metric("model.C_a", "C air", "C air", "model/C_a", unit="kJ/K", digits=0, format="number"),
                metric("model.C_w", "C murs", "C walls", "model/C_w", unit="kJ/K", digits=0, format="number"),
                metric("model.G_sa", "G dalle–air", "G slab–air", "model/G_sa", unit="W/K", digits=1, format="number"),
                metric("model.G_aw", "G air–murs", "G air–walls", "model/G_aw", unit="W/K", digits=1, format="number"),
                metric("model.G_ae", "G air–extérieur", "G air–outdoor", "model/G_ae", unit="W/K", digits=1, format="number"),
                metric("model.G_we", "G murs–extérieur", "G walls–outdoor", "model/G_we", unit="W/K", digits=1, format="number"),
            ], title=t("model.params.title", "Paramètres effectifs (a priori × multiplicateurs, modèle équivalent)", "Effective parameters (prior × multipliers, equivalent model)"), columns=4),
            note("model.note",
                 "Les capacités et conductances décrivent un modèle équivalent ajusté sur des mesures ; elles ne donnent ni une épaisseur de dalle ni une isolation. Les constantes de temps sont des modes du système couplé.",
                 "Capacities and conductances describe an equivalent model fitted on readings; they give neither a slab thickness nor an insulation level. The time constants are modes of the coupled system."),
            {"type": "layout_grid", "min_width": 200, "items": [
                action("reset-learning", "actions.reset_learning", "Réinitialiser l'apprentissage", "Reset the learning", "mdi:school-outline",
                       "vtherm_floorpredict.reset_floorpredict_learning", "$climate_entity",
                       "Oublier les multiplicateurs appris et le tampon d'apprentissage (retour à l'a priori déclaré) ?",
                       "Forget the learned multipliers and the learning buffer (back to the declared prior)?"),
                action("reload-model", "actions.reload_model", "Recharger le modèle", "Reload the model", "mdi:file-refresh-outline",
                       "vtherm_floorpredict.reload_floorpredict_model", "$climate_entity",
                       "Relire le fichier de modèle 3R3C de ce thermostat ? La régulation continue ; l'observateur repart de la mesure.",
                       "Re-read the 3R3C model file of this thermostat? Regulation continues; the observer restarts from the reading."),
                action("reset-state", "actions.reset_state", "Réinitialiser l'état", "Reset the state", "mdi:restart",
                       "vtherm_floorpredict.reset_floorpredict_state", "$climate_entity",
                       "Oublier l'état de l'observateur, le minutage des chauffes et les statistiques de prévision ? Le fichier de modèle est conservé.",
                       "Forget the observer state, pulse timing and forecast statistics? The model file is kept."),
            ]},
        ],
    }


def build() -> dict:
    FR.clear()
    EN.clear()
    # Equinox already prefixes the dialog title with "Régulation - "
    title = t("dashboard.title", "FloorPredict", "FloorPredict")
    standard = [section_now(), section_day(), section_health()]
    debug = [section_learning(), section_model_states(), section_forecasts(), section_model()]
    for s in debug:
        s["floorpredict_view"] = "debug"
    return {
        "schema_version": 1,
        "kind": "regulation-dashboard",
        "algorithm": "floorpredict",
        "title_key": title,
        "title": "FloorPredict",
        "translations": {"fr": dict(FR), "en": dict(EN)},
        "sections": standard + debug,
    }


def build_builtin() -> dict:
    """The same dashboard as a built-in of Equinox (``src/data/dashboards/regulation/floorpredict.json``).

    A built-in is plain JSON: no switch between two views, every section is listed."""
    board = build()

    def plain(value):
        if isinstance(value, list):
            return [plain(v) for v in value if not (isinstance(v, dict) and v.get("type") == "action" and "floorpredict_view" in v)]
        if isinstance(value, dict):
            return {k: plain(v) for k, v in value.items() if k != "floorpredict_view"}
        return value

    def keys(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if k.endswith("_key") and isinstance(v, str):
                    yield v
                yield from keys(v)
        elif isinstance(value, list):
            for v in value:
                yield from keys(v)

    sections = plain(board["sections"])
    used = {board["title_key"], *keys(sections)}
    board["sections"] = sections
    board["translations"] = {lang: {k: v for k, v in texts.items() if k in used} for lang, texts in board["translations"].items()}
    return board


JS_TEMPLATE = """\
// FloorPredict regulation dashboard for the Equinox card (KipK/equinox), schema_version 1.
// GENERATED by docs/equinox/build_custom_js.py from the vtherm_floorpredict repository: do not edit by hand.
// Install: copy to /config/www/equinox/dash/custom.js, card option `additional_dashboards: custom`.
// Standard view: Now, 24 hours, Health. Debug view (input_boolean `{debug_entity}` on): four more sections.
// Built for FloorPredict {plugin_version} (diagnostics fields since 0.3.2).

const DEBUG_ENTITY = "{debug_entity}";

const DASHBOARD = {begin}
{json}
{end};

function debugEnabled() {{
  try {{
    const hass = document.querySelector("home-assistant")?.hass;
    return hass?.states?.[DEBUG_ENTITY]?.state === "on";
  }} catch (_err) {{
    return false;
  }}
}}

// Keep the items of a view: those without a `floorpredict_view` marker or with this one.
function forView(value, view) {{
  if (Array.isArray(value)) {{
    return value
      .filter((entry) => !entry || typeof entry !== "object" || !entry.floorpredict_view || entry.floorpredict_view === view)
      .map((entry) => forView(entry, view));
  }}
  if (value && typeof value === "object") {{
    return Object.fromEntries(Object.entries(value).map(([key, child]) => [key, forView(child, view)]));
  }}
  return value;
}}

const STANDARD_SECTIONS = forView(DASHBOARD.sections, "standard");
const DEBUG_SECTIONS = forView(DASHBOARD.sections, "debug");

// Equinox reads `sections` at every render of the dialog: the getter follows the switch live.
const dashboard = {{
  ...DASHBOARD,
  get sections() {{
    return debugEnabled() ? DEBUG_SECTIONS : STANDARD_SECTIONS;
  }}
}};

export default dashboard;
"""


def render() -> str:
    body = json.dumps(build(), ensure_ascii=False, indent=2)
    return JS_TEMPLATE.format(debug_entity=DEBUG_ENTITY, begin=BEGIN, end=END, json=body, plugin_version=PLUGIN_VERSION)


def extract_json(js: str) -> dict:
    """The dashboard object embedded in a generated custom.js."""
    start = js.index(BEGIN) + len(BEGIN)
    return json.loads(js[start:js.index(END)])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if floorpredict.custom.js is not up to date")
    parser.add_argument("--builtin", metavar="FILE", type=Path, help="write the JSON of the built-in Equinox dashboard to FILE and stop")
    args = parser.parse_args()
    if args.builtin:
        args.builtin.write_text(json.dumps(build_builtin(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.builtin}")
        return 0
    content = render()
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != content:
            print(f"{OUTPUT} is out of date: run python {Path(__file__).relative_to(HERE.parent.parent)}")
            return 1
        print(f"{OUTPUT.name} up to date")
        return 0
    OUTPUT.write_text(content, encoding="utf-8")
    print(f"wrote {OUTPUT} ({len(content)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
