"""Coherence of the decision deadlines.

A periodic decision is accepted up to 1 s before the end of the cycle, while the minimum on and
off times are tested strictly: a decision 0.5 s early used to hold the current state for a whole
cycle (full cycle at 100 % instead of the partial last cycle, relight one cycle late). The
decision is now deferred to the end of the minimum duration. These tests drive the real path
(FloorPredictAlgorithm.calculate -> controller, receipts, timestamped observations), not only
``controller.update()``; the HA trigger is covered in ``test_ha_deadlines.py``.
"""
import pytest

from floorpredict.algo import DECISION_EARLY_S, FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.learning import LearningConfig
from floorpredict.model import FloorModelParams

P = FloorModelParams.default_for_power(880.0)
CYCLE = 1800.0
CFG = ControllerConfig(cycle_s=CYCLE, min_on_s=CYCLE)
SP = 19.0
T0 = 1_000_000.0
# production: the scheduler boundary call arrives a few ms after the end of the cycle
BOUNDARY_LAG = 0.003


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Receipt:
    def __init__(self, applied, cycle=CYCLE):
        self.applied_on_percent = applied
        self.hvac_mode = "heat"
        self.cycle_duration_sec = cycle


class Run:
    """FloorPredict as wired by the handler: every call carries a measurement time, every decision
    that changes the command is followed by a scheduler receipt of a new cycle."""

    def __init__(self):
        self.clock = Clock(T0)
        self.algo = FloorPredictAlgorithm("Chambre", CYCLE / 60.0, P, CFG, clock=self.clock, learning=LearningConfig())
        self.log: list[tuple[float, float, str]] = []
        self._last_u = None

    def call(self, at: float, t_air: float, *, boundary=False, new_reading=True):
        self.clock.t = T0 + at
        if new_reading:
            self.algo.last_measurement_ts = self.clock.t
        n = self.algo.decisions
        u = self.algo.calculate(SP, t_air, 8.0, hvac_mode="heat", cycle_boundary=boundary)
        if self.algo.decisions > n:
            self.log.append((round(at, 3), u, self.algo._last_decision.reason))
        if u is not None and (self._last_u is None or abs(u - self._last_u) > 1e-3 or boundary):
            # the handler restarts the cycle on a changed command; the scheduler repeats it at
            # its boundary: one receipt each time
            self.algo.on_command_receipt(Receipt(u))
        self._last_u = u
        return u


def _heating_run():
    """Pulse started at T0 by a relight; the slab is warm enough for one cycle to overshoot:
    the decision at the end of the first cycle must be the partial last cycle."""
    r = Run()
    r.call(0.0, 18.85, boundary=True)
    r.algo.controller.observer.state.x = [19.6, 18.85, 16.5]
    return r


@pytest.mark.parametrize("trigger", ["tick", "sensor"])
@pytest.mark.parametrize("delta", [-1.1, -0.5, -0.001, 0.0, 0.001])
def test_min_on_deadline_partial_cycle_is_not_skipped(delta, trigger):
    sensor = trigger == "sensor"
    # reference: the same call just after the deadline
    ref = _heating_run()
    ref.call(CYCLE + 0.001, 18.9, new_reading=sensor)
    ref.call(CYCLE + BOUNDARY_LAG, 18.9, boundary=True, new_reading=False)
    assert ref.log[-1][2] == "cut_partial"
    frac_ref = ref.log[-1][1]

    r = _heating_run()
    # a periodic recalculation (no new reading) or a sensor publication lands near the end
    r.call(CYCLE + delta, 18.9, new_reading=sensor)
    r.call(CYCLE + BOUNDARY_LAG, 18.9, boundary=True, new_reading=False)
    after_start = [d for d in r.log if d[0] > 0]
    # exactly one decision for the end of the first cycle, and it is the partial cycle
    assert len(after_start) == 1, r.log
    at, u, reason = after_start[0]
    assert reason == "cut_partial" and 0.0 < u < 1.0
    assert u == pytest.approx(frac_ref, abs=0.01)
    # never taken before the end of the minimum on time
    assert at >= CYCLE
    # the partial cycle is not repeated: the next decision cuts
    r.call(CYCLE + BOUNDARY_LAG + CYCLE, 19.0, boundary=True)
    assert r.log[-1][1] == 0.0 and r.log[-1][2] == "cut_peak"
    assert r.algo.next_decision_ts is None


def test_early_decision_is_deferred_not_consumed():
    r = _heating_run()
    r.call(CYCLE - 0.5, 18.9, new_reading=False)
    # no decision yet; the command in force goes on; the decision is due at the deadline
    assert [d for d in r.log if d[0] > 0] == []
    assert r.algo.on_percent == 1.0
    assert r.algo.next_decision_ts == pytest.approx(T0 + CYCLE)
    assert r.algo.seconds_until_next_decision() == pytest.approx(0.5)
    assert r.algo.diagnostics()["deferred_decision_iso"] is not None
    # a call still before the deadline does not decide either
    r.call(CYCLE - 0.2, 18.9, new_reading=False)
    assert [d for d in r.log if d[0] > 0] == []
    # the first call at or after the deadline decides, whatever triggers it
    r.call(CYCLE + 0.0001, 18.9, new_reading=False)
    assert r.log[-1][2] == "cut_partial" and r.algo.next_decision_ts is None


def test_decisions_far_from_a_deadline_are_unchanged():
    # 1.1 s early: outside the early window, nothing is decided (as before)
    r = _heating_run()
    r.call(CYCLE - 1.1, 18.9, new_reading=False)
    assert [d for d in r.log if d[0] > 0] == [] and r.algo.next_decision_ts is None
    # a decision mid-pulse (setpoint change) is not deferred: the deadline is 15 min away
    r = _heating_run()
    r.clock.t = T0 + 900.0
    r.algo.last_measurement_ts = r.clock.t
    r.algo.calculate(SP + 0.5, 18.9, 8.0, hvac_mode="heat")
    assert r.algo.decisions == 2 and r.algo.next_decision_ts is None
    assert DECISION_EARLY_S == 1.0


def test_hard_cut_is_never_deferred():
    r = _heating_run()
    r.call(CYCLE - 0.5, SP + CFG.hard_cut_delta_c + 0.05, new_reading=True)
    assert r.log[-1][2] == "hard_cut" and r.log[-1][1] == 0.0
    assert r.algo.next_decision_ts is None


@pytest.mark.parametrize("trigger", ["tick", "sensor"])
def test_slab_cut_is_never_deferred(trigger):
    # estimated slab above slab_cut_c at min_on - 0.5 s, air below the
    # setpoint: the slab safeguard cuts now, no deferred decision
    r = _heating_run()
    r.algo.controller.observer.state.x = [28.0, 18.85, 16.5]
    r.call(CYCLE - 0.5, 18.85, new_reading=trigger == "sensor")
    assert r.log[-1] == (round(CYCLE - 0.5, 3), 0.0, "slab_cut")
    assert r.algo.on_percent == 0.0 and r.algo.next_decision_ts is None


def test_slab_guard_reads_the_slab_estimated_now():
    # no reading since the start of the pulse: the observer state is that of T0, just under the
    # threshold; propagated to now through the applied full power it reaches slab_cut_c, so
    # the decision is not deferred
    r = _heating_run()
    obs = r.algo.controller.observer
    now = T0 + CYCLE - 0.5

    def slab_now(slab):
        obs.state.x = [slab, 22.0, 20.0]     # warm air and walls: the slab rises under full power
        return obs.peek(now, r.algo.trace.segments(obs.state.last_ts, now), 1.0, 8.0)[0]

    rise = slab_now(26.0) - 26.0
    assert rise > 0.0
    start = CFG.slab_cut_c - rise / 2.0
    assert slab_now(start) >= CFG.slab_cut_c > obs.state.x[0] == start
    r.call(CYCLE - 0.5, 18.85, new_reading=False)
    assert r.log[-1][2] == "slab_cut" and r.algo.next_decision_ts is None
    # the peek did not move the observer before the decision propagated it
    assert r.algo.controller.observer.state.last_ts == T0 + CYCLE - 0.5


def test_slab_below_the_threshold_keeps_the_deferral():
    r = _heating_run()
    r.algo.controller.observer.state.x = [24.0, 18.85, 16.5]
    r.call(CYCLE - 0.5, 18.85, new_reading=False)
    assert r.algo.next_decision_ts == T0 + CYCLE


def _idle_run():
    """Cut at T0 (full cycle ended at the decision), air just under the relight threshold,
    slab colder than the air: no free rise, the relight waits only for the minimum off time."""
    r = Run()
    r.call(0.0, 19.05, boundary=True)          # idle decision
    st = r.algo.controller.state
    st.last_off_ts = T0
    st.last_on_ts = T0 - CYCLE
    r.algo.controller.observer.state.x = [18.0, 18.85, 16.5]
    r.call(CYCLE + BOUNDARY_LAG, 18.85, boundary=True)
    assert r.log[-1][2] == "min_off_hold"
    return r


@pytest.mark.parametrize("delta", [-1.1, -0.5, -0.001, 0.0, 0.001])
def test_min_off_deadline_relight_is_not_delayed_by_a_cycle(delta):
    r = _idle_run()
    deadline = CFG.min_off_s
    r.call(deadline + delta, 18.85, new_reading=True)
    r.call(deadline + BOUNDARY_LAG, 18.85, boundary=True)
    relights = [d for d in r.log if d[2] == "relight"]
    assert len(relights) == 1, r.log
    at, u, _ = relights[0]
    assert u == 1.0
    assert deadline <= at <= deadline + BOUNDARY_LAG
    assert [d for d in r.log if d[2] == "min_off_hold" and d[0] > CYCLE + 1.0] == []


def test_imposed_stop_clears_a_deferred_decision():
    r = _heating_run()
    r.call(CYCLE - 0.5, 18.9, new_reading=False)
    assert r.algo.next_decision_ts is not None
    r.clock.t = T0 + CYCLE - 0.3
    r.algo.calculate(SP, 18.9, 8.0, hvac_mode="off")
    assert r.algo.next_decision_ts is None
