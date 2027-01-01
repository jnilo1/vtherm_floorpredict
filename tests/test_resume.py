"""Bounded resume after an imposed stop.

The resume of a pulse interrupted by an imposed stop (thermostat OFF, load shedding) is kept only
for an interruption shorter than one configured cycle, with a fresh measurement, the same
setpoint and the same control settings, and no stop still imposed. Even then the predictive end
of heating decides (no heating when the predicted peak already reaches the target, a final
fraction when one cycle would overshoot). Otherwise the normal relight path applies (threshold,
free-rise wait, minimum off time). Repeated stop calls do not refresh the interruption age.
"""
import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.learning import LearningConfig
from floorpredict.model import FloorModelParams

P = FloorModelParams.default_for_power(880.0)
CYCLE = 1800.0
CFG = ControllerConfig(cycle_s=CYCLE, min_on_s=CYCLE)
SP = 19.0
T0 = 1_000_000.0
STOP = 600.0      # the stop comes 10 min into the pulse


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Receipt:
    def __init__(self, applied, mode="heat"):
        self.applied_on_percent = applied
        self.hvac_mode = mode
        self.cycle_duration_sec = CYCLE


class Run:
    def __init__(self, config=CFG):
        self.clock = Clock(T0)
        self.algo = FloorPredictAlgorithm("Chambre", CYCLE / 60.0, P, config, clock=self.clock, learning=LearningConfig())

    def call(self, at, t_air, sp=SP, mode="heat", shedding=False, reading=True):
        self.clock.t = T0 + at
        if reading:
            self.algo.last_measurement_ts = self.clock.t
        n = self.algo.decisions
        u = self.algo.calculate(sp, t_air, 8.0, hvac_mode=mode, power_shedding=shedding)
        if mode != "heat":
            self.algo.notify_off()
        elif self.algo.decisions > n and u is not None:
            self.algo.on_command_receipt(Receipt(u))
        return u

    @property
    def reason(self):
        return self.algo._last_decision.reason

    @property
    def st(self):
        return self.algo.controller.state


def _interrupted(slab=18.0, stop="off"):
    """A pulse started at T0 (cool slab: the predicted peak stays below the setpoint), stopped
    10 min later by an imposed stop."""
    r = Run()
    r.call(0.0, 18.85)
    assert r.reason == "relight"
    r.algo.controller.observer.state.x = [slab, 18.85, 16.5]
    if stop == "off":
        r.call(STOP, 18.86, mode="off", reading=False)
    else:
        r.call(STOP, 18.86, shedding=True, reading=False)
    assert r.st.off_imposed and r.st.imposed_ctx["off_ts"] == T0 + STOP
    return r


@pytest.mark.parametrize("stop", ["off", "shedding"])
def test_brief_interruption_resumes_the_pulse(stop):
    r = _interrupted(stop=stop)
    assert r.call(STOP + 600.0, 18.86) == 1.0
    assert r.reason == "resume" and r.st.heating and r.st.last_on_ts == T0 + STOP + 600.0


def test_brief_interruption_uses_the_final_fraction_when_one_cycle_overshoots():
    r = _interrupted()
    r.algo.controller.observer.state.x = [20.2, 18.86, 16.5]    # warm slab: one cycle overshoots
    u = r.call(STOP + 600.0, 18.86)
    assert r.reason == "resume_partial" and 0.0 < u < 1.0


def test_brief_interruption_when_the_peak_is_reached_does_not_heat():
    r = _interrupted()
    r.algo.controller.observer.state.x = [24.0, 18.95, 16.5]    # the free rise reaches the setpoint
    assert r.call(STOP + 600.0, 18.95) == 0.0
    assert r.reason == "resume_not_needed" and not r.st.off_imposed and not r.st.heating


@pytest.mark.parametrize("age,resumed", [(CYCLE - 1.0, True), (CYCLE, False), (CYCLE + 1.0, False)])
def test_limit_of_one_cycle(age, resumed):
    r = _interrupted()
    r.call(STOP + age, 18.85)
    if resumed:
        assert r.reason == "resume"
    else:
        # normal path: air under the threshold, minimum off time not elapsed, no deep deficit
        assert r.reason == "min_off_hold" and r.algo.on_percent == 0.0


def test_long_interruption_takes_the_normal_relight_path():
    r = _interrupted()
    r.algo.controller.observer.state.x = [18.0, 19.05, 16.5]
    r.call(STOP + 3 * 3600.0, 19.05)        # above the threshold: no relight, whatever the deficit to the peak
    assert r.reason == "idle" and r.algo.on_percent == 0.0
    r2 = _interrupted()
    r2.call(STOP + 3 * 3600.0, 18.2)        # deep deficit after a long stop: the normal relight
    assert r2.reason == "relight" and r2.algo.on_percent == 1.0


def test_setpoint_change_takes_the_normal_path():
    r = _interrupted()
    r.call(STOP + 600.0, 18.85, sp=19.5)
    assert r.reason in ("relight_deficit", "min_off_hold", "rising")
    assert r.reason != "resume"


def test_control_settings_change_takes_the_normal_path():
    r = _interrupted()
    saved = r.algo.save_state()
    other = Run(ControllerConfig(cycle_s=CYCLE, min_on_s=CYCLE, relight_delta_c=0.2))
    other.clock.t = T0 + STOP + 60.0
    other.algo.load_state(saved)
    other.call(STOP + 600.0, 18.75)
    assert other.reason != "resume" and other.reason == "min_off_hold"


def test_stop_still_imposed_does_not_resume():
    r = _interrupted(stop="shedding")
    assert r.call(STOP + 300.0, 18.85, shedding=True) == 0.0
    assert not r.st.heating and r.st.off_imposed


def test_repeated_stop_calls_do_not_refresh_the_interruption():
    r = _interrupted()
    for k in range(1, 8):
        r.call(STOP + k * 300.0, 18.85, mode="off", reading=False)
    assert r.st.imposed_ctx["off_ts"] == T0 + STOP
    r.call(STOP + CYCLE + 60.0, 18.85)       # 31 min after the real stop, 1 min after the last call
    assert r.reason == "min_off_hold"


def test_stale_or_undated_measurement_takes_the_normal_path():
    r = _interrupted()
    r.algo.last_measurement_ts = T0 - 2 * 3600.0
    r.call(STOP + 600.0, 18.85, reading=False)
    assert r.reason == "min_off_hold"
    r = _interrupted()
    r.algo.last_measurement_ts = None
    r.call(STOP + 600.0, 18.85, reading=False)
    assert r.reason == "min_off_hold"


def test_partial_pulse_already_over_is_a_cut():
    r = Run()
    r.call(0.0, 18.85)
    r.algo.controller.observer.state.x = [19.6, 18.85, 16.5]
    r.call(CYCLE + 0.01, 18.9)
    assert r.reason == "cut_partial"
    planned = r.st.planned_off_ts
    r.call(planned - T0 + 60.0, 18.95, mode="off", reading=False)
    assert not r.st.off_imposed and r.st.imposed_ctx is None
    r.call(planned - T0 + 600.0, 18.85)
    assert r.reason != "resume"


def test_restart_keeps_a_complete_context_only():
    r = _interrupted()
    saved = r.algo.save_state()
    back = Run()
    back.clock.t = T0 + STOP + 120.0
    assert back.algo.load_state(saved)
    back.call(STOP + 600.0, 18.86)
    assert back.reason == "resume"
    # a state saved by 0.4.5 has the flag but no context: no resume permission is rebuilt
    old = dict(saved)
    old["controller"] = {**saved["controller"], "controller": {**saved["controller"]["controller"]}}
    del old["controller"]["controller"]["imposed_ctx"]
    back = Run()
    back.clock.t = T0 + STOP + 120.0
    assert back.algo.load_state(old)
    back.call(STOP + 600.0, 18.86)
    assert back.reason == "min_off_hold"


def test_air_above_the_hard_cut_threshold_never_resumes():
    r = _interrupted()
    assert r.call(STOP + 600.0, SP + CFG.hard_cut_delta_c + 0.05) == 0.0
    assert r.reason in ("resume_not_needed", "hard_cut") and not r.st.heating
