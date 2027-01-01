"""Seen with the real VTherm: in safety, VTherm passes the technical setpoint of its
'safety' preset (7 degC); FloorPredict took it for a setpoint and the safety toggled. Two explicit
rules: no decision while VTherm's safety is active; beyond the safety delay without indoor
measurement, the dead-sensor policy (safety power, no decision on the model)."""
import pytest

from floorpredict.algo import DEAD_SENSOR_DEFAULT_S

from .test_deadlines import CYCLE, T0, _heating_run


def test_no_decision_on_the_safety_preset_setpoint():
    r = _heating_run()
    assert r.algo.on_percent == 1.0
    safety = {"on": True}
    r.algo.safety_probe = lambda: safety["on"]
    r.clock.t = T0 + 600.0
    n = r.algo.decisions
    u = r.algo.calculate(7.0, 18.85, 8.0, hvac_mode="heat", force=True)
    assert r.algo.decisions == n and u == 1.0                     # demand held, no cut on 7 degC
    assert r.algo.diagnostics()["vtherm_safety_hold"] is True
    # safety over (setpoint 19 restored): normal decisions again
    safety["on"] = False
    r.clock.t = T0 + CYCLE + 0.01
    r.algo.calculate(19.0, 18.85, 8.0, hvac_mode="heat", cycle_boundary=True)
    assert r.algo.decisions == n + 1
    assert r.algo.diagnostics()["vtherm_safety_hold"] is False


def test_dead_sensor_policy():
    r = _heating_run()
    a = r.algo
    a.dead_sensor_after_s, a.dead_sensor_power = 3 * 3600.0, 0.1
    last = a.last_measurement_ts
    # not dead yet at the delay
    r.clock.t = last + 3 * 3600.0
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert a.diagnostics()["sensor_dead"] is False
    n = a.decisions
    r.clock.t = last + 3 * 3600.0 + 1.0
    u = a.calculate(19.0, 18.85, 8.0, hvac_mode="heat", force=True)
    assert u == pytest.approx(0.1) and a.decisions == n            # safety power, no decision
    d = a.diagnostics()
    assert d["sensor_dead"] is True and d["dead_sensor_power"] == 0.1 and d["dead_sensor_after_min"] == 180.0
    assert not a.controller.state.heating                           # the pulse ended (imposed stop)
    assert a.manager.inactive_kind == "sensor_dead"
    # still dead later: same power, still no decision (no relight on the model alone)
    r.clock.t += 5 * 3600.0
    assert a.calculate(19.0, 18.0, 8.0, hvac_mode="heat", force=True) == pytest.approx(0.1)
    assert a.decisions == n
    # a new measurement: normal decision, not a resume
    a.last_measurement_ts = r.clock.t
    a.calculate(19.0, 18.0, 8.0, hvac_mode="heat")
    assert a.decisions == n + 1 and a.diagnostics()["sensor_dead"] is False
    assert not a._last_decision.reason.startswith("resume")


def test_dead_sensor_defaults():
    r = _heating_run()
    assert r.algo.dead_sensor_after_s == DEAD_SENSOR_DEFAULT_S == 3 * 3600.0
    assert r.algo.dead_sensor_power == 0.0
    r.clock.t = r.algo.last_measurement_ts + DEAD_SENSOR_DEFAULT_S + 1.0
    assert r.algo.calculate(19.0, 18.85, 8.0, hvac_mode="heat") == 0.0


def test_off_and_shedding_keep_their_priority_over_the_dead_sensor():
    r = _heating_run()
    r.algo.dead_sensor_power = 0.1
    r.clock.t = r.algo.last_measurement_ts + DEAD_SENSOR_DEFAULT_S + 1.0
    assert r.algo.calculate(19.0, 18.85, 8.0, hvac_mode="off") == 0.0
    assert r.algo.calculate(19.0, 18.85, 8.0, hvac_mode="heat", power_shedding=True) == 0.0


# -- no stale due time during the safety -------------

def _hold(r, at, sp=7.0, t_air=18.9):
    r.clock.t = T0 + at
    return r.algo.calculate(sp, t_air, 8.0, hvac_mode="heat")


def test_partial_end_call_is_suspended_during_the_safety_and_decides_after():
    r = _heating_run()
    r.call(CYCLE, 18.9, boundary=True)
    assert r.log[-1][2] == "cut_partial"
    a = r.algo
    end_call = a.partial_end_call_ts
    a.safety_probe = lambda: True
    for k in range(4):                                   # calls in safety, past the due time
        _hold(r, end_call - T0 + 0.05 + k * 30.0)
        assert a.next_call_ts is None and a.seconds_until_next_call() is None
    n = a.decisions
    a.safety_probe = lambda: False                        # safety over, setpoint back
    _hold(r, end_call - T0 + 200.0, sp=19.0)
    assert a.decisions == n + 1 and a._last_decision.reason == "cut_peak"


def test_reevaluation_and_deferral_are_suspended_too():
    r = _heating_run()
    r.call(1200.0, 18.85, boundary=True)                 # min_on still runs: reevaluation due
    a = r.algo
    assert a.reevaluation_ts is not None
    a.safety_probe = lambda: True
    _hold(r, 1300.0)
    assert a.next_call_ts is None
    a.safety_probe = lambda: False
    r = _heating_run()
    r.call(CYCLE - 0.5, 18.85)                           # deferred to the end of min_on
    a = r.algo
    assert a.next_decision_ts is not None
    a.safety_probe = lambda: True
    _hold(r, CYCLE - 0.4)
    assert a.next_call_ts is None


def test_no_due_time_under_the_dead_sensor_policy():
    r = _heating_run()
    r.call(1200.0, 18.85, boundary=True)
    a = r.algo
    a.dead_sensor_power = 0.1
    r.clock.t = a.last_measurement_ts + DEAD_SENSOR_DEFAULT_S + 1.0
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert a.diagnostics()["sensor_dead"] and a.next_call_ts is None


# -- a quick return of the sensor takes the normal path, not a resume ------------------------

def test_quick_return_after_the_start_of_the_policy():
    # the case seen: reading 180 min old at startup, a pulse starts, 1 s later the policy,
    # a new reading 1 min later
    from floorpredict.algo import FloorPredictAlgorithm
    from floorpredict.learning import LearningConfig

    from .test_deadlines import CFG, P, Clock
    clock = Clock(T0)
    a = FloorPredictAlgorithm("room", 30, P, CFG, clock=clock, learning=LearningConfig())
    a.dead_sensor_power = 0.1
    a.last_measurement_ts = T0 - DEAD_SENSOR_DEFAULT_S
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert a.controller.state.heating
    clock.t += 1.0
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert a.diagnostics()["sensor_dead"]
    assert not a.controller.state.off_imposed and a.controller.state.imposed_ctx is None
    clock.t += 60.0
    a.last_measurement_ts = clock.t
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert not a._last_decision.reason.startswith("resume")
    assert a._last_decision.reason == "min_off_hold" and a.on_percent == 0.0


def test_policy_interrupting_a_pulse_then_quick_return():
    r = _heating_run()
    a = r.algo
    a.dead_sensor_power = 0.1
    a.last_measurement_ts = T0 - DEAD_SENSOR_DEFAULT_S + 600.0     # dead 10 min into the pulse
    r.clock.t = T0 + 601.0
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert a.diagnostics()["sensor_dead"] and not a.controller.state.heating
    r.clock.t = T0 + 900.0                                         # back 5 min later (< 1 cycle)
    a.last_measurement_ts = r.clock.t
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert not a._last_decision.reason.startswith("resume")


def test_restart_during_the_policy_then_quick_return():
    from floorpredict.algo import FloorPredictAlgorithm
    from floorpredict.learning import LearningConfig

    from .test_deadlines import CFG, P, Clock
    r = _heating_run()
    a = r.algo
    a.dead_sensor_power = 0.1
    a.last_measurement_ts = T0 - DEAD_SENSOR_DEFAULT_S + 600.0
    r.clock.t = T0 + 601.0
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    saved = a.save_state()
    clock = Clock(T0 + 700.0)
    b = FloorPredictAlgorithm("Chambre", CYCLE / 60.0, P, CFG, clock=clock, learning=LearningConfig())
    assert b.load_state(saved)
    # the first measurement time seen after the restart (VTherm's start stamp, same value): the
    # degraded episode goes on (restart hold)
    b.last_measurement_ts = clock.t
    b.dead_sensor_power = 0.1
    assert b.calculate(19.0, 18.85, 8.0, hvac_mode="heat") == pytest.approx(0.1)
    assert b.diagnostics()["sensor_dead"]
    # a later measurement: back to the normal decisions, never a resume
    clock.t += 60.0
    b.last_measurement_ts = clock.t
    b.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert not b._last_decision.reason.startswith("resume")


# -- restart continuity of a degraded episode -----------------

def _dead_then_saved():
    r = _heating_run()
    a = r.algo
    a.dead_sensor_power = 0.1
    a.last_measurement_ts = T0 - DEAD_SENSOR_DEFAULT_S + 600.0
    r.clock.t = T0 + 601.0
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert a.diagnostics()["sensor_dead"]
    return a.save_state(), a


def _restarted(saved, at):
    from floorpredict.algo import FloorPredictAlgorithm
    from floorpredict.learning import LearningConfig

    from .test_deadlines import CFG, P, Clock
    clock = Clock(T0 + at)
    b = FloorPredictAlgorithm("Chambre", CYCLE / 60.0, P, CFG, clock=clock, learning=LearningConfig())
    b.dead_sensor_power = 0.1
    assert b.load_state(saved)
    return b, clock


def test_a_degraded_episode_survives_a_restart_and_its_start_stamp():
    saved, a = _dead_then_saved()
    assert saved["degraded"]["since"] == a.degraded_since and saved["degraded"]["last_value"] is not None
    b, clock = _restarted(saved, 3600.0)
    assert b.sensor_dead and b.diagnostics()["degraded_restart_hold"]
    assert b.degraded_since == a.degraded_since and b.degraded_last_measurement == a.degraded_last_measurement
    # VTherm's start stamp, same value, repeated calls for 3 h: still degraded, no decision
    b.last_measurement_ts = clock.t
    n = b.decisions
    for k in range(90):
        clock.t += 120.0
        assert b.calculate(19.0, 18.85, 8.0, hvac_mode="heat") == pytest.approx(0.1)
    assert b.decisions == n and b.sensor_dead
    # a real update of the measurement: normal decisions
    clock.t += 30.0
    b.last_measurement_ts = clock.t
    b.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert not b.sensor_dead and b.decisions == n + 1 and b.degraded_ended == clock.t


def test_a_value_measured_while_down_ends_the_episode_at_once():
    saved, _a = _dead_then_saved()
    b, clock = _restarted(saved, 3600.0)
    b.last_measurement_ts = clock.t                     # start stamp, but the value changed
    b.calculate(19.0, 18.60, 8.0, hvac_mode="heat")
    assert not b.sensor_dead and not b.diagnostics()["degraded_restart_hold"]
    assert b._last_decision is not None


def test_no_degraded_record_when_the_sensor_is_alive():
    r = _heating_run()
    assert r.algo.save_state()["degraded"] is None
    b, _clock = _restarted(r.algo.save_state(), 600.0)
    assert not b.sensor_dead and not b.diagnostics()["degraded_restart_hold"]


def _restarted_late(saved, after_s):
    from floorpredict.algo import FloorPredictAlgorithm
    from floorpredict.learning import LearningConfig

    from .test_deadlines import CFG, P, Clock
    clock = Clock(saved["saved_at"] + after_s)
    b = FloorPredictAlgorithm("Chambre", CYCLE / 60.0, P, CFG, clock=clock, learning=LearningConfig())
    b.dead_sensor_power = 0.1
    assert not b.load_state(saved)                      # thermal state stale: dropped
    return b, clock


def test_a_degraded_episode_survives_a_restart_over_24h_without_measurement():
    """The staleness of the thermal state does not erase the fault."""
    saved, a = _dead_then_saved()
    b, clock = _restarted_late(saved, 25 * 3600.0)
    assert b.sensor_dead and b.diagnostics()["degraded_restart_hold"]
    assert b.degraded_since == a.degraded_since and b.degraded_last_measurement == a.degraded_last_measurement
    b.last_measurement_ts = clock.t                     # VTherm's start stamp, same value
    for _ in range(90):                                 # 3 h: no new 180 min delay, no decision
        clock.t += 120.0
        assert b.calculate(19.0, 18.85, 8.0, hvac_mode="heat") == pytest.approx(0.1)
    assert b.decisions == 0 and b.sensor_dead


def test_a_restart_over_24h_with_a_real_measurement_is_normal():
    saved, _a = _dead_then_saved()
    b, clock = _restarted_late(saved, 25 * 3600.0)
    b.last_measurement_ts = clock.t                     # start stamp, value measured while down
    b.calculate(19.0, 18.40, 8.0, hvac_mode="heat")
    assert not b.sensor_dead and b.decisions == 1
    saved2, _a = _dead_then_saved()
    c, clock2 = _restarted_late(saved2, 25 * 3600.0)
    c.last_measurement_ts = clock2.t                    # start stamp first, then a later measurement
    c.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert c.sensor_dead
    clock2.t += 600.0
    c.last_measurement_ts = clock2.t
    c.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
    assert not c.sensor_dead and c.decisions == 1
