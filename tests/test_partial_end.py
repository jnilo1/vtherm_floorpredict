"""Seen with the real VTherm: the scheduler repeats the cycle in force at its end
without calling the algorithm. After a partial cycle commanded by FloorPredict, the algorithm asks to
be called PARTIAL_END_LEAD_S before the end of that cycle, so that the cut is decided before the
automatic restart (off the phase of the periodic calls, the partial pulse used to be repeated)."""
import pytest

from floorpredict.algo import DECISION_EARLY_S, PARTIAL_END_LEAD_S

from .test_deadlines import CYCLE, T0, _heating_run
from .test_resume import STOP, _interrupted


def _partial():
    r = _heating_run()
    r.call(CYCLE, 18.9, boundary=True)
    assert r.log[-1][2] == "cut_partial"
    return r


def test_a_partial_cycle_asks_for_a_call_before_its_end():
    r = _partial()
    a = r.algo
    end = a._last_decision_ts + CYCLE
    # PARTIAL_END_LEAD_S before the end, never before 1 s after the heated fraction
    assert a.partial_end_call_ts == pytest.approx(max(end - PARTIAL_END_LEAD_S, a.controller.state.planned_off_ts + 1.0))
    assert a.next_call_ts == a.partial_end_call_ts and a.next_decision_ts is None
    assert a.diagnostics()["partial_end_call_iso"] is not None
    assert PARTIAL_END_LEAD_S == 10.0


def test_the_call_never_cuts_the_heated_fraction():
    r = _partial()
    a = r.algo
    planned, end = a.controller.state.planned_off_ts, a._last_decision_ts + CYCLE
    assert planned + 1.0 <= a.partial_end_call_ts <= end - 0.5
    # a fraction ending 5 s before the end of the cycle: the call waits for it (+1 s)
    a.controller.state.planned_off_ts = end - 5.0
    assert a.partial_end_call_ts == pytest.approx(end - 4.0)
    # an almost full fraction: the call is capped 0.5 s before the end of the cycle
    a.controller.state.planned_off_ts = end - 0.2
    assert a.partial_end_call_ts == pytest.approx(end - 0.5)
    assert DECISION_EARLY_S == 1.0


def test_the_call_is_accepted_as_a_decision_before_the_boundary_window():
    r = _partial()
    at = r.algo.partial_end_call_ts + 0.05 - T0
    assert (T0 + at) - r.algo._last_decision_ts < CYCLE - DECISION_EARLY_S   # outside the boundary rule
    r.call(at, 18.95, new_reading=False)
    assert r.log[-1][2] == "cut_peak"


def test_the_call_before_the_end_records_the_cut():
    r = _partial()
    a = r.algo
    at = a.partial_end_call_ts + 0.05 - T0          # the handler margin
    r.call(at, 18.95, new_reading=False)
    assert r.log[-1] == (round(at, 3), 0.0, "cut_peak")
    assert not a.controller.state.heating and a.next_call_ts is None and a.partial_end_call_ts is None


def test_full_power_and_idle_ask_for_nothing():
    r = _heating_run()
    assert r.algo.on_percent == 1.0 and r.algo.partial_end_call_ts is None
    r = _partial()
    r.call(r.algo.partial_end_call_ts + 0.05 - T0, 18.95, new_reading=False)
    assert r.algo.on_percent == 0.0 and r.algo.partial_end_call_ts is None


def test_a_resumed_partial_pulse_asks_for_the_call_too():
    r = _interrupted()
    r.algo.controller.observer.state.x = [20.2, 18.86, 16.5]
    u = r.call(STOP + 600.0, 18.86)
    assert r.reason == "resume_partial" and 0.0 < u < 1.0
    assert r.algo.partial_end_call_ts == pytest.approx(r.algo._last_decision_ts + CYCLE - PARTIAL_END_LEAD_S)


def test_an_imposed_stop_cancels_the_call():
    r = _partial()
    r.clock.t = T0 + CYCLE + 300.0
    r.algo.calculate(19.0, 18.9, 8.0, hvac_mode="off")
    r.algo.notify_off()
    assert r.algo.partial_end_call_ts is None and r.algo.next_call_ts is None


@pytest.mark.parametrize("frac,lead", [(0.5, PARTIAL_END_LEAD_S), (0.998, 1800.0 * 0.002 - 1.0), (0.9999, 0.5)])
def test_effective_lead_for_a_fraction_close_to_100_percent(frac, lead):
    """The 10 s are the nominal lead; for a heated fraction
    ending later, the call waits for its end + 1 s, down to 0.5 s before the end of the cycle."""
    r = _partial()
    a = r.algo
    end = a._last_decision_ts + CYCLE
    a.controller.state.planned_off_ts = a._last_decision_ts + frac * CYCLE
    assert a.partial_end_lead_s == pytest.approx(lead, abs=1e-6)
    assert a.partial_end_call_ts == pytest.approx(end - lead, abs=1e-6)
    assert a.diagnostics()["partial_end_lead_s"] == pytest.approx(lead, abs=1e-3)
    # the call never cuts more than the last 0.5 s of a fraction ending in the last second
    cut = max(0.0, a.controller.state.planned_off_ts - a.partial_end_call_ts)
    assert cut <= 0.5
