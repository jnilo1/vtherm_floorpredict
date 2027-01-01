"""Alerts per thermal event.

The readings above the threshold and the excursions are counted apart. A continuous excursion
gives one alert and one journal entry (start, maximum, end observed); a new excursion after a
return under the threshold gives a new one; duplicate readings give none. The refusal of a
provisional candidate at the first grave crossing is kept and immediate.
"""
from floorpredict.adaptive import ModelManager
from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.learning import LearningConfig, Multipliers
from floorpredict.model import FloorModelParams

P = FloorModelParams.default_for_power(880.0)
SP = 19.0
T = 3_000_000.0
CTX = {"setpoint": SP, "hvac_heat": True, "shedding": False, "stale": False, "has_outdoor": True}


def _manager():
    c = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    m = ModelManager(P, LearningConfig(), c)
    c.state.last_off_ts = T          # heater ran recently: an overshoot is the regulator's doing
    m._check_alerts(T, SP, CTX)      # first sight in band: no warm-up, no cool-down
    return m


def _readings(m, start, values, step=600.0):
    for k, v in enumerate(values):
        m._check_alerts(start + k * step, v, CTX)


def _alert_entries(m):
    return [e for e in m.events if e["kind"] in ("alert", "rolled_back")]


def test_long_excursion_is_one_event():
    m = _manager()
    _readings(m, T + 600, [19.6, 19.7, 19.8, 19.75, 19.6, 19.55, 19.52, 19.51, 19.6, 19.55])
    assert m.alerts["overshoot"] == 10 and m.alerts["overshoot_events"] == 1
    ex = m.excursions["overshoot"]
    assert ex["readings"] == 10 and ex["max_c"] == 19.8 and ex["max_ts"] == T + 1800
    entries = _alert_entries(m)
    assert len(entries) == 1 and entries[0]["end_ts"] is None and "en cours" in entries[0]["text"]
    # back under the threshold: the excursion ends at that reading
    m._check_alerts(T + 600 + 10 * 600, 19.4, CTX)
    assert m.excursions["overshoot"] is None
    e = _alert_entries(m)[0]
    assert e["end_ts"] == T + 600 + 10 * 600 and "max 19,80" in e["text"] and e["extreme_c"] == 19.8


def test_two_excursions_are_two_events():
    m = _manager()
    _readings(m, T + 600, [19.6, 19.7, 19.4, 19.65, 19.7])
    assert m.alerts["overshoot"] == 4 and m.alerts["overshoot_events"] == 2
    assert len(_alert_entries(m)) == 2


def test_duplicate_readings_create_nothing():
    m = _manager()
    m._check_alerts(T + 600, 19.6, CTX)

    # the same reading again (same timestamp) inside the excursion: no new event
    m._check_alerts(T + 600, 19.6, CTX)
    assert m.alerts["overshoot_events"] == 1 and m.excursions["overshoot"]["readings"] == 1
    assert len(_alert_entries(m)) == 1


def test_journal_is_not_saturated_by_one_excursion():
    m = _manager()
    m._event(T, "activated", "earlier entry")
    _readings(m, T + 600, [19.6 + 0.01 * (k % 5) for k in range(60)], step=300.0)
    assert m.alerts["overshoot"] == 60 and m.alerts["overshoot_events"] == 1
    assert [e["kind"] for e in m.events] == ["activated", "alert"]


def test_restart_during_an_excursion_keeps_it():
    m = _manager()
    _readings(m, T + 600, [19.6, 19.7, 19.8])
    saved = m.to_dict()
    c2 = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    c2.state.last_off_ts = T
    m2 = ModelManager(P, LearningConfig(), c2)
    m2.load(saved, thermal_state_kept=True, now=T + 2400)
    assert m2.excursions["overshoot"]["readings"] == 3
    _readings(m2, T + 2400, [19.7, 19.6, 19.3])
    assert m2.alerts["overshoot_events"] == 1 and m2.alerts["overshoot"] == 5
    e = _alert_entries(m2)
    assert len(e) == 1 and e[0]["end_ts"] == T + 2400 + 1200 and "max 19,80" in e[0]["text"]


def test_old_state_without_event_counters_loads():
    m = _manager()
    saved = m.to_dict()
    saved["alerts"] = {"overshoot": 7, "dip": 2, "hard_cut": 1, "fallback": 0}
    del saved["excursions"]
    c2 = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    m2 = ModelManager(P, LearningConfig(), c2)
    m2.load(saved, thermal_state_kept=True, now=T + 60)
    assert m2.alerts == {"overshoot": 7, "dip": 2, "hard_cut": 1, "fallback": 0, "overshoot_events": 0, "dip_events": 0}
    assert m2.excursions == {"overshoot": None, "dip": None}


def test_candidate_refused_at_the_first_grave_crossing():
    m = _manager()
    m.state.provisional = Multipliers(k_gain=1.1)
    m.state.status = "provisional"
    m._make_ref(None)
    m._check_alerts(T + 600, 19.6, CTX)
    assert m.state.provisional is None and m.state.counters["refused"] == 1
    _readings(m, T + 1200, [19.7, 19.8])
    assert m.alerts["overshoot_events"] == 1
    entries = _alert_entries(m)
    assert len(entries) == 1 and entries[0]["kind"] == "rolled_back"


def test_long_dip_is_one_event():
    m = _manager()
    _readings(m, T + 600, [18.4] * 12)       # 2 h under setpoint - 0.5
    assert m.alerts["dip_events"] == 1 and m.alerts["dip"] == 2       # legacy count: per 30 min period
    assert len(_alert_entries(m)) == 1
    m._check_alerts(T + 600 + 12 * 600, 18.7, CTX)
    assert m.excursions["dip"] is None and _alert_entries(m)[0]["end_ts"] == T + 600 + 12 * 600


# -- the deduplication of the journal never hides a refusal --------------

PROP = {"mult": Multipliers(k_gain=1.1), "score_before": 0.2, "score_after": 0.1}


def _thermal_entries(m):
    return [e for e in m.events if e.get("excursion")]


def test_candidate_activated_during_an_overshoot_is_refused_at_the_next_grave_reading():
    # the case seen
    m = _manager()
    m._check_alerts(T + 600, 19.6, CTX)
    m.activate(dict(PROP), T + 1200, CTX)
    assert m.state.provisional is not None
    m._check_alerts(T + 1800, 19.8, CTX)
    assert m.state.provisional is None and m.state.counters["refused"] == 1
    assert m.state.tried_before(Multipliers(k_gain=1.1).key(), Multipliers().key())
    # one excursion, one thermal entry (updated in place), and the refusal that refers to it
    assert m.alerts["overshoot_events"] == 1
    thermal = _thermal_entries(m)
    assert len(thermal) == 1 and thermal[0]["kind"] == "alert" and "max 19,80" in thermal[0]["text"]
    refusal = [e for e in m.events if e["kind"] == "rolled_back"]
    assert len(refusal) == 1 and refusal[0]["during_excursion"] == m.excursions["overshoot"]["id"]
    assert "refus n° 1" in refusal[0]["text"]
    # further readings of the same excursion: no new entry
    _readings(m, T + 2400, [19.7, 19.65])
    assert len(_thermal_entries(m)) == 1 and len([e for e in m.events if e["kind"] == "rolled_back"]) == 1


def test_duplicate_reading_after_the_activation_does_not_refuse():
    m = _manager()
    m._check_alerts(T + 600, 19.6, CTX)
    m.activate(dict(PROP), T + 1200, CTX)
    m._check_alerts(T + 600, 19.6, CTX)          # the same reading again
    assert m.state.provisional is not None


def test_candidate_activated_during_a_dip_is_refused_at_the_next_grave_period():
    m = _manager()
    _readings(m, T + 600, [18.4] * 5)            # the dip excursion opens after 30 min
    assert m.alerts["dip_events"] == 1 and m.excursions["dip"] is not None
    m.activate(dict(PROP), T + 600 + 5 * 600 - 300, CTX)
    _readings(m, T + 600 + 5 * 600, [18.4] * 2)
    assert m.state.provisional is not None        # not yet a new 30 min period
    _readings(m, T + 600 + 7 * 600, [18.4] * 2)
    assert m.state.provisional is None and m.state.counters["refused"] == 1
    assert m.alerts["dip_events"] == 1 and len(_thermal_entries(m)) == 1


def _reloaded(m, now):
    saved = m.to_dict()
    c2 = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    c2.state.last_off_ts = T
    m2 = ModelManager(P, LearningConfig(), c2)
    m2.load(saved, thermal_state_kept=True, now=now)
    return m2


def test_persisted_overshoot_excursion_then_activation_refuses():
    m = _manager()
    _readings(m, T + 600, [19.6, 19.7])
    m2 = _reloaded(m, T + 1800)
    assert m2.excursions["overshoot"] is not None
    m2.activate(dict(PROP), T + 2400, CTX)
    m2._check_alerts(T + 3000, 19.75, CTX)
    assert m2.state.provisional is None and m2.state.counters["refused"] == 1
    assert m2.alerts["overshoot_events"] == 1 and len(_thermal_entries(m2)) == 1


def test_persisted_dip_excursion_then_activation_refuses():
    m = _manager()
    _readings(m, T + 600, [18.4] * 5)
    # the readings came through observe(): a short restart, the warm-up is not re-armed
    m.last_event_ts = T + 600 + 4 * 600
    m2 = _reloaded(m, T + 600 + 5 * 600)
    assert not m2.warmup_active
    assert m2.excursions["dip"] is not None
    m2.activate(dict(PROP), T + 600 + 5 * 600 + 60, CTX)
    _readings(m2, T + 600 + 6 * 600, [18.4] * 5)
    assert m2.state.provisional is None and m2.state.counters["refused"] == 1
    assert m2.alerts["dip_events"] == 1
