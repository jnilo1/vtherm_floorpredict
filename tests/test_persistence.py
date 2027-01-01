"""Coherent persistence, HA-free part.

The episode being tracked is persisted with its identity and justifying readings. At a restart
an episode already counted is restored (the same pulse is not counted twice), an episode still
in progress is interrupted with its reason (the time HA was down is unknown, never observed).
An episode that began before the activation of a candidate is not credited to its validation.
The independent snapshot of the saved state is in ``test_ha_deadlines.py``.
"""
import copy
import json

from floorpredict.adaptive import ModelManager
from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.learning import LearningConfig, Multipliers
from floorpredict.model import FloorModelParams

P = FloorModelParams.default_for_power(880.0)
CFG = LearningConfig()
T0 = 2_000_000.0
CTX = {"setpoint": 19.0, "hvac_heat": True, "shedding": False, "stale": False, "has_outdoor": True}


def _manager():
    c = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    c.observer.reset(19.0, T0)
    return ModelManager(P, CFG, c), c


def _heating(m, c, start, hours, obs_every=900.0):
    """A pulse from ``start``: decisions every 30 min, readings every 15 min, known power."""
    c.state.heating = True
    m.after_decision(start, 1.0, "relight", 8.0, 19.0, [], CTX)
    t = start
    while t < start + hours * 3600.0:
        t += obs_every
        m.learner.buffer.add_segments([(t - obs_every, t, 1.0, True)])
        m._track_episode(t, {**CTX, "t_air": 18.5})
        m.last_event_ts = t
    return t


def _restart(m, now, saved_at=None):
    saved = json.loads(json.dumps(m.to_dict()))
    c2 = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    c2.observer.reset(19.0, now)
    c2.state.heating = m.controller.state.heating
    m2 = ModelManager(P, CFG, c2)
    m2.load(saved, thermal_state_kept=True, now=now, saved_at=saved_at)
    return m2, c2


def test_counted_warm_up_is_not_counted_again_after_a_restart():
    m, c = _manager()
    end = _heating(m, c, T0, 2.5)
    assert m.ep["pulse_done"] and m.service.current.episodes == 1
    m2, c2 = _restart(m, end + 600.0)
    assert m2.ep["id"] == f"pulse:{T0:.0f}" and m2.ep["pulse_done"]
    # the same pulse goes on for 3 h after the restart: no second warm-up for it
    before = m2.service.current.episodes
    assert before == 1                       # the service window and its episode are persisted
    m2.after_decision(end + 600.0, 1.0, "heating", 8.0, 19.0, [], CTX)
    t = end + 600.0
    for _ in range(12):
        t += 900.0
        m2.learner.buffer.add_segments([(t - 900.0, t, 1.0, True)])
        m2._track_episode(t, {**CTX, "t_air": 18.6})
    assert m2.service.current.episodes == before


def test_warm_up_in_progress_is_interrupted_and_explained():
    m, c = _manager()
    end = _heating(m, c, T0, 1.0)
    assert not m.ep["pulse_done"]
    m2, c2 = _restart(m, end + 1200.0)
    ev = m2.events[-1]
    assert ev["kind"] == "episode_interrupted" and "période inconnue de 20 min" in ev["text"]
    assert m2.ep["pulse_ts"] is None
    # the next decision in heating opens a new pulse episode from the restart
    m2.after_decision(end + 1200.0, 1.0, "heating", 8.0, 19.0, [], CTX)
    assert m2.ep["pulse_ts"] == end + 1200.0 and m2.ep["id"] == f"pulse:{end + 1200.0:.0f}"


def test_restitution_in_progress_does_not_become_observed_across_the_restart():
    m, c = _manager()
    end = _heating(m, c, T0, 1.0)
    c.state.heating = False
    c.state.last_off_ts = end
    m.after_decision(end, 0.0, "cut_peak", 8.0, 19.0, [(end - 900, end, 1.0, True)], CTX)
    m._track_episode(end + 600, {**CTX, "t_air": 19.0})
    m.last_event_ts = end + 600
    m2, c2 = _restart(m, end + 1500.0)
    assert m2.events[-1]["kind"] == "episode_interrupted" and "restitution" in m2.events[-1]["text"]
    # the unknown period is excluded from the buffer
    assert any(e[2] == "restart" and e[0] <= end + 600 and e[1] >= end + 1500 for e in m2.learner.buffer.excl)
    before = m2.service.current.episodes
    for k, v in enumerate([19.1, 19.15, 19.1, 19.0, 18.95]):
        m2._track_episode(end + 1500 + (k + 1) * 900, {**CTX, "t_air": v})
    assert m2.service.current.episodes == before


def _cut_then_readings(m, c, offsets):
    """A pulse of 1 h, its cut, then readings with no decision in between: the last event stays
    the cut (seen in use: a reading about four minutes after the cut)."""
    cut = _heating(m, c, T0, 1.0)
    c.state.heating = False
    c.state.last_off_ts = cut
    m.after_decision(cut, 0.0, "cut_peak", 8.0, 19.0, [(cut - 900, cut, 1.0, True)], CTX)
    for dt in offsets:
        m._track_episode(cut + dt, {**CTX, "t_air": 19.0})
    assert m.last_event_ts == cut and m.ep["idle_obs"] == [cut + dt for dt in offsets]
    return cut


def test_readings_after_the_last_event_are_an_interrupted_restitution_not_invalid_data():
    m, c = _manager()
    cut = _cut_then_readings(m, c, [261.0])
    m2, _c2 = _restart(m, cut + 1330.0, saved_at=cut + 1283.0)
    kinds = [e["kind"] for e in m2.events]
    assert kinds[-1] == "episode_interrupted" and "episode_dropped" not in kinds
    assert "restitution" in m2.events[-1]["text"] and f"cut:{cut:.0f}" in m2.events[-1]["text"]
    assert m2.ep["cut_ts"] is None                # interrupted, never resumed


def test_a_reading_after_the_save_is_still_refused():
    m, c = _manager()
    cut = _cut_then_readings(m, c, [261.0, 900.0])
    m2, _c2 = _restart(m, cut + 1330.0, saved_at=cut + 600.0)
    assert m2.events[-1]["kind"] == "episode_dropped"
    # a save dated after the restart (clock set back): the restart is the bound
    m3, _c3 = _restart(m, cut + 600.0, saved_at=cut + 5000.0)
    assert m3.events[-1]["kind"] == "episode_dropped"


def test_a_cut_after_the_last_event_is_still_refused():
    m, c = _manager()
    cut = _cut_then_readings(m, c, [261.0])
    m.last_event_ts = cut - 600.0
    m2, _c2 = _restart(m, cut + 1330.0, saved_at=cut + 1283.0)
    assert m2.events[-1]["kind"] == "episode_dropped"


def test_the_saved_state_gives_its_own_date_to_the_episode_check():
    """Through ``FloorPredictAlgorithm.load_state``: ``saved_at`` reaches the check."""
    now = [T0]

    def algo():
        return FloorPredictAlgorithm("Room", 30.0, P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0),
                                     clock=lambda: now[0], learning=CFG)

    a = algo()
    c = a.controller
    c.observer.reset(19.0, T0)
    cut = _cut_then_readings(a.manager, c, [261.0])
    now[0] = cut + 1283.0
    saved = json.loads(json.dumps(a.save_state()))
    now[0] = cut + 1330.0
    b = algo()
    assert b.load_state(saved)
    assert b.manager.events[-1]["kind"] == "episode_interrupted"
    late = copy.deepcopy(saved)
    late["saved_at"] = cut + 100.0                # the reading is later than the save
    b2 = algo()
    assert b2.load_state(late)
    assert b2.manager.events[-1]["kind"] == "episode_dropped"


def test_old_format_and_invalid_data_start_a_new_episode():
    m, c = _manager()
    _heating(m, c, T0, 2.5)
    saved = m.to_dict()
    old = copy.deepcopy(saved)
    del old["episode"]
    c2 = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    m2 = ModelManager(P, CFG, c2)
    m2.load(old, thermal_state_kept=True, now=T0 + 4 * 3600)
    assert m2.ep["pulse_ts"] is None and m2.ep["id"] is None
    for bad in ({"pulse_ts": "x"}, {"pulse_ts": T0 + 99 * 3600}, {"cut_ts": T0, "idle_obs": [T0 + 10, T0 + 5], "idle_vals": [19, 19]},
                {"cut_ts": T0, "idle_obs": [T0 + 10], "idle_vals": []}, "garbage"):
        broken = copy.deepcopy(saved)
        broken["episode"] = bad
        c3 = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
        m3 = ModelManager(P, CFG, c3)
        m3.load(broken, thermal_state_kept=True, now=T0 + 4 * 3600)
        assert m3.ep["pulse_ts"] is None and m3.ep["cut_ts"] is None, bad
        assert m3.events[-1]["kind"] == "episode_dropped"


def test_stale_thermal_state_drops_the_episode():
    m, c = _manager()
    _heating(m, c, T0, 2.5)
    c2 = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    m2 = ModelManager(P, CFG, c2)
    m2.load(json.loads(json.dumps(m.to_dict())), thermal_state_kept=False, now=T0 + 30 * 3600)
    assert m2.ep["pulse_ts"] is None


def test_episode_begun_before_the_activation_is_not_credited():
    m, c = _manager()
    end = _heating(m, c, T0, 1.0)
    c.state.heating = False
    c.state.last_off_ts = end
    m.after_decision(end, 0.0, "cut_peak", 8.0, 19.0, [], CTX)
    m.learner.buffer.add_segments([(end, end + 6 * 3600, 0.0, True)])
    # a candidate is activated during the idle that follows the pulse
    m.state.provisional = Multipliers(k_gain=1.1)
    m.state.activated_ts = end + 300.0
    m.service.restart_current(end + 300.0)
    for k, v in enumerate([19.0, 19.1, 19.2, 19.15, 19.1]):
        m._track_episode(end + k * 1800.0, {**CTX, "t_air": v})
    assert m.ep["idle_done"]
    assert m.state.episodes_since_activation == 0 and m.service.current.episodes == 0
    assert "non crédité" in m.events[-1]["text"]


def test_algorithm_state_roundtrip_keeps_the_episode():
    clock = [T0]
    a = FloorPredictAlgorithm("p10", 30, P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0), clock=lambda: clock[0], learning=LearningConfig())
    a.last_measurement_ts = clock[0]
    a.calculate(19.0, 18.0, 8.0, hvac_mode="heat", force=True)
    saved = json.loads(json.dumps(a.save_state()))
    assert saved["learning"]["episode"]["id"] == f"pulse:{T0:.0f}"
