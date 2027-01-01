"""Verifiable cut forecasts.

The free-rise forecasts made at each cut are evaluated on a timestamped observation within
±15 min of the due time, the forecast being propagated to that observation's time (the rule of
the frozen forecasts of the learning). An older reading is never presented as contemporary; no
reading within the tolerance means "not evaluable", never an error; a relight or an inactive
period voids them. The v1 statistics are kept apart; the command is not affected.
"""
import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import CUT_FORECAST_TOLERANCE_S, ControllerConfig
from floorpredict.learning import LearningConfig
from floorpredict.model import IDX_AIR, FloorModelParams

P = FloorModelParams.default_for_power(880.0)
CYCLE = 1800.0
CFG = ControllerConfig(cycle_s=CYCLE, min_on_s=CYCLE)
SP = 19.0
T0 = 1_000_000.0


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Receipt:
    def __init__(self, applied):
        self.applied_on_percent = applied
        self.hvac_mode = "heat"
        self.cycle_duration_sec = CYCLE


class Run:
    def __init__(self, config=CFG):
        self.clock = Clock(T0)
        self.algo = FloorPredictAlgorithm("Chambre", CYCLE / 60.0, P, config, clock=self.clock, learning=LearningConfig())
        self.decisions: list[tuple[float, float, str]] = []
        self.next_boundary: float | None = None   # the scheduler repeats the cycle (receipt)

    def call(self, at, t_air, *, boundary=False, reading=True, reading_at=None, mode="heat"):
        while self.next_boundary is not None and self.next_boundary < at and not boundary:
            nb = self.next_boundary
            self.next_boundary = None
            self.call(nb, self.algo._last_inputs.get("current") or t_air, boundary=True, reading=False)
        if boundary:
            self.next_boundary = at + CYCLE + 0.003
        self.clock.t = T0 + at
        if reading:
            self.algo.last_measurement_ts = T0 + (at if reading_at is None else reading_at)
        n = self.algo.decisions
        u = self.algo.calculate(SP, t_air, 8.0, hvac_mode=mode, cycle_boundary=boundary)
        if self.algo.decisions > n:
            self.decisions.append((round(at, 3), u, self.algo._last_decision.reason))
            self.algo.on_command_receipt(Receipt(u))
        elif boundary and u is not None:
            self.algo.on_command_receipt(Receipt(u))
        return u

    @property
    def cut(self):
        return self.algo.controller.cut_forecasts


def _after_cut(config=CFG):
    """Relight at T0, partial last cycle at +30 min, cut recorded at +60 min: the free-rise
    forecasts count from T0 + 3600 (due 1 h at T0 + 7200)."""
    r = Run(config)
    r.call(0.0, 18.85, boundary=True)
    r.algo.controller.observer.state.x = [19.6, 18.85, 16.5]
    r.call(CYCLE + 0.003, 18.9, boundary=True)
    r.call(2 * CYCLE + 0.006, 19.0, boundary=True)
    assert r.decisions[-1][2] == "cut_peak"
    return r


def _forecast_at(r, obs_at, horizon=3600.0):
    """The frozen forecast of this horizon propagated to T0 + obs_at."""
    p = next(p for p in r.cut.pending if p[6] == horizon)
    origin, _slot, x0, _u, t_ext, _due, _h = p
    return r.algo.controller.model.step(list(x0), 0.0, t_ext, T0 + obs_at - origin)[IDX_AIR]


def _origin(r):
    return r.cut.pending[0][0] - T0


def test_old_reading_is_not_compared_with_the_due_time():
    # due 18:25, readings 17:59 and 18:29
    r = _after_cut()
    due = _origin(r) + 3600.0
    old_at, new_at = due - 26 * 60, due + 4 * 60
    r.call(old_at, _forecast_at(r, old_at) - 0.30)
    assert r.algo.diagnostics()["forecasts"]["1h"]["evaluated"] == 0
    # the decision after the due time no longer evaluates anything on the old reading
    r.call(due + 0.01, 19.0, reading=False, boundary=True)
    assert r.algo.diagnostics()["forecasts"]["1h"]["evaluated"] == 0
    r.call(new_at, _forecast_at(r, new_at) + 0.12)
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 1 and f["last_c"] == pytest.approx(0.12, abs=1e-3)


def test_reading_after_the_due_time_within_the_tolerance():
    r = _after_cut()
    due = _origin(r) + 3600.0
    r.call(due + 10 * 60, _forecast_at(r, due + 10 * 60) - 0.05)
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 1 and f["last_c"] == pytest.approx(-0.05, abs=1e-3)


def test_no_reading_within_the_tolerance_is_not_an_error():
    r = _after_cut()
    due = _origin(r) + 3600.0
    r.call(due - 20 * 60, _forecast_at(r, due - 20 * 60))
    r.call(due + 20 * 60, _forecast_at(r, due + 20 * 60) + 0.5)
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 0 and f["unevaluable"] == 1
    assert f["bias_c"] is None and f["last_c"] is None
    assert CUT_FORECAST_TOLERANCE_S == 900.0


def test_late_received_reading_is_evaluated_at_its_own_time():
    r = _after_cut()
    due = _origin(r) + 3600.0
    r.call(due - 20 * 60, _forecast_at(r, due - 20 * 60))
    # a decision after the due time, no new reading yet
    r.call(due + 15 * 60 + 1.0, 19.0, reading=False)
    assert r.algo.diagnostics()["forecasts"]["1h"]["evaluated"] == 0
    # the reading taken at due + 5 min reaches HA 20 min later
    val = _forecast_at(r, due + 5 * 60) + 0.07
    r.call(due + 25 * 60, val, reading_at=due + 5 * 60)
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 1 and f["last_c"] == pytest.approx(0.07, abs=1e-3)


def test_relight_before_the_due_time_cancels():
    r = _after_cut()
    assert len(r.cut.pending) == 3
    # air well under the threshold after the minimum off time: relight
    r.algo.controller.observer.state.x = [18.0, 18.6, 16.5]
    r.call(_origin(r) + 3600.0 - 1200.0 + 0.01, 18.6, boundary=True)   # 20 min before the 1 h due time
    assert r.decisions[-1][2].startswith("relight")
    f = r.algo.diagnostics()["forecasts"]
    assert r.cut.pending == [] and all(v["cancelled"] == 1 and v["evaluated"] == 0 for v in f.values()), (f, r.decisions)


def test_inactive_period_cancels():
    r = _after_cut()
    r.call(_origin(r) + 600.0, 19.0, mode="off", reading=False)
    f = r.algo.diagnostics()["forecasts"]
    assert r.cut.pending == [] and all(v["cancelled"] == 1 for v in f.values())


def test_v1_statistics_are_kept_apart_at_migration():
    r = _after_cut()
    saved = r.algo.save_state()
    ctl = saved["controller"]["controller"]
    # a state saved by 0.4.5: v1 pending checks and statistics, no v2 book
    ctl["forecasts_pending"] = [[T0 + 9000.0, 3600.0, 19.1], [T0 + 12600.0, 7200.0, 19.05]]
    ctl["forecast_stats"] = {"1h": {"n": 2.0, "cancelled": 1.0, "sum_err": 0.01, "sum_abs": 0.03}}
    ctl["forecast_errors"], ctl["forecast_abs_max"], ctl["forecasts_checked"] = {"1h": -0.016}, {"1h": 0.02}, 2
    del saved["controller"]["cut_forecasts"]
    new = Run()
    new.clock.t = r.clock.t
    assert new.algo.load_state(saved)
    diag = new.algo.diagnostics()
    legacy = diag["forecasts_legacy_v1"]
    assert legacy["pending_dropped"] == 2 and legacy["checked"] == 2
    assert legacy["horizons"]["1h"]["evaluated"] == 2 and legacy["horizons"]["1h"]["bias_c"] == pytest.approx(0.005)
    assert diag["forecasts"]["1h"]["evaluated"] == 0 and diag["forecasts_pending"] == 0
    assert diag["forecasts_method"].startswith("v2")
    # the frozen forecasts of the learning are untouched
    assert new.algo.manager.book.to_dict() == r.algo.manager.book.to_dict()


def test_v2_book_survives_a_short_restart_and_expires_after_a_long_one():
    r = _after_cut()
    saved = r.algo.save_state()
    new = Run()
    new.clock.t = r.clock.t + 60.0
    new.algo.load_state(saved)
    assert len(new.cut.pending) == 3
    late = Run()
    late.clock.t = r.clock.t + 3 * 3600.0
    late.algo.load_state(saved)
    # the 1 h and 2 h due times fell inside the interruption: not evaluable, never an error
    s = late.algo.diagnostics()["forecasts"]
    assert s["1h"]["unevaluable"] == 1 and s["2h"]["unevaluable"] == 1 and s["1h"]["evaluated"] == 0
    assert len(late.cut.pending) == 1


def test_no_effect_on_the_command():
    def scenario(config):
        r = _after_cut(config)
        due = r.decisions[-1][0] + 3600.0
        for k, at in enumerate([due - 26 * 60, due + 4 * 60, due + 30 * 60, due + 64 * 60, due + 120 * 60]):
            r.call(at, 19.1 - 0.05 * k)
            r.call(at + 0.5, 19.1 - 0.05 * k, reading=False, boundary=True)
        return r.decisions

    with_checks = scenario(CFG)
    without = scenario(ControllerConfig(cycle_s=CYCLE, min_on_s=CYCLE, forecast_horizons_s=()))
    assert with_checks == without


# -- a free rise needs a known and null power ----------------------------

def _window(segments):
    """After the cut, replace the power of [origin, due] by ``segments`` (relative times,
    u); then the reading at the due time goes through the real observation path."""
    r = _after_cut()
    origin = _origin(r)
    due = origin + 3600.0
    buf = r.algo.manager.learner.buffer
    assert buf.seg_until is None or buf.seg_until <= T0 + origin + 1e-6
    buf.add_segments([(T0 + a, T0 + b, u, True) for a, b, u in segments(origin, due)])
    r.call(due, _forecast_at(r, due))
    return r, origin, due


def test_low_imposed_power_is_not_a_free_rise():
    # the case seen: a known mean power of 4 % (35 Wh in 1 h at 880 W)
    r, origin, due = _window(lambda o, d: [(o, d, 0.04)])
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 0 and f["unevaluable"] == 1
    # the rule of the learning pairs is not changed by this correction
    assert r.algo.manager._admissible(T0 + origin, T0 + due, 0.0)


def test_short_known_pulse_is_not_a_free_rise():
    r, _o, _d = _window(lambda o, d: [(o, o + 600.0, 0.0), (o + 600.0, o + 660.0, 1.0), (o + 660.0, d, 0.0)])
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 0 and f["unevaluable"] == 1


def test_dating_of_the_relay_opening_is_tolerated():
    # the receipt of the cut arrives 50 ms after the decision: 0.05 s of full power
    r, _o, _d = _window(lambda o, d: [(o, o + 0.05, 1.0), (o + 0.05, d, 0.0)])
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 1 and f["unevaluable"] == 0
    # beyond CUT_FORECAST_MAX_ON_S of full power: not a free rise
    r, _o, _d = _window(lambda o, d: [(o, o + 1.5, 1.0), (o + 1.5, d, 0.0)])
    assert r.algo.diagnostics()["forecasts"]["1h"]["unevaluable"] == 1


def test_unknown_power_is_not_evaluable():
    r = _after_cut()
    origin = _origin(r)
    due = origin + 3600.0
    r.algo.manager.learner.buffer.add_segments([(T0 + origin, T0 + due, 0.0, False)])
    r.call(due, _forecast_at(r, due))
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 0 and f["unevaluable"] == 1


# -- an interval without segment is not a known power -----------

@pytest.mark.parametrize("gap_s,evaluated", [(30.0, 0), (60.0, 0), (61.0, 0), (0.005, 1)])
def test_initial_interval_without_segment(gap_s, evaluated):
    # the case seen: only [origin + 30 s, due] is known and null
    r, _o, _d = _window(lambda o, d: [(o + gap_s, d, 0.0)])
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == evaluated and f["unevaluable"] == 1 - evaluated


def test_interior_interval_without_segment():
    r, _o, _d = _window(lambda o, d: [(o, o + 600.0, 0.0), (o + 630.0, d, 0.0)])
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 0 and f["unevaluable"] == 1


def test_short_unknown_segment_inside():
    # an unknown piece just longer than the receipt bridge (shorter ones are joined by the
    # buffer since 0.4.2: the decision taken a few ms before the receipt of a cycle end)
    from floorpredict.power_trace import RECEIPT_BRIDGE_S
    r = _after_cut()
    origin = _origin(r)
    due = origin + 3600.0
    end = origin + 600.0 + RECEIPT_BRIDGE_S + 0.5
    r.algo.manager.learner.buffer.add_segments([
        (T0 + origin, T0 + origin + 600.0, 0.0, True), (T0 + origin + 600.0, T0 + end, 0.0, False),
        (T0 + end, T0 + due, 0.0, True)])
    r.call(due, _forecast_at(r, due))
    f = r.algo.diagnostics()["forecasts"]["1h"]
    assert f["evaluated"] == 0 and f["unevaluable"] == 1


def test_continuous_coverage_rule():
    from floorpredict.controller import CUT_FORECAST_GAP_TOL_S
    from floorpredict.learning import LearningBuffer
    a, b = 1000.0, 4600.0

    def known(segs):
        buf = LearningBuffer(48 * 3600.0)
        buf.segs = [list(s) for s in segs]
        return buf.continuously_known(a, b, CUT_FORECAST_GAP_TOL_S)

    assert known([(a, b, 0.0, True)])
    assert known([(a - 5.0, a + 0.05, 1.0, True), (a + 0.05, b + 5.0, 0.0, True)])     # opening dated 50 ms later
    assert known([(a, 2000.0, 0.0, True), (2000.004, b, 0.0, True)])                    # joint of a few ms
    assert not known([(a + 30.0, b, 0.0, True)])                                         # initial gap
    assert not known([(a, 2000.0, 0.0, True), (2030.0, b, 0.0, True)])                  # interior gap
    assert not known([(a, b - 30.0, 0.0, True)])                                         # final gap
    assert not known([(a, 2000.0, 0.0, True), (2000.0, 2001.0, 0.0, False), (2001.0, b, 0.0, True)])
    assert not known([])
    # the learning rule keeps its 60 s allowance (not changed by this correction)
    buf = LearningBuffer(48 * 3600.0)
    buf.segs = [[a + 30.0, b, 0.0, True]]
    assert buf.known_window(a, b)
