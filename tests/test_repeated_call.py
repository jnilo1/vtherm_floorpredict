"""Seen with the real VTherm: VTherm calls the algorithm twice on every state
change, ``recalculate()`` then ``async_control_heating(force=True)``, in the same loop iteration.
The second call, with the same inputs, returns the first decision instead of deciding again: it
used to cut a resumed partial pulse that had just started (point 6)."""
import pytest

from floorpredict.algo import REPEATED_CALL_S

from .test_resume import STOP, T0, _interrupted


def _resume_partial():
    r = _interrupted()
    r.algo.controller.observer.state.x = [20.2, 18.86, 16.5]    # one cycle would overshoot
    u = r.call(STOP + 600.0, 18.86)
    assert r.reason == "resume_partial" and 0.0 < u < 1.0
    return r, u


def _again(r, dt=0.0, sp=19.0, t_air=18.86, reading=False, force=True):
    r.clock.t += dt
    if reading:
        r.algo.last_measurement_ts = r.clock.t
    n = r.algo.decisions
    u = r.algo.calculate(sp, t_air, 8.0, hvac_mode="heat", force=force)
    return u, r.algo.decisions - n


def test_second_forced_call_at_the_same_instant_keeps_the_resumed_partial_pulse():
    r, u = _resume_partial()
    u2, new = _again(r)
    assert new == 0 and u2 == u and r.reason == "resume_partial"
    assert r.st.heating and r.st.planned_off_ts is not None


def test_a_changed_input_decides_again():
    r, _u = _resume_partial()
    _u2, new = _again(r, sp=19.5)
    assert new == 1


def test_a_new_measurement_decides_again():
    r, _u = _resume_partial()
    _u2, new = _again(r, dt=0.2, reading=True)
    assert new == 1


def test_a_forced_call_after_the_window_decides_again():
    r, _u = _resume_partial()
    _u2, new = _again(r, dt=REPEATED_CALL_S + 0.01)
    assert new == 1
    assert REPEATED_CALL_S == 1.0


def test_an_imposed_stop_clears_the_window():
    r, _u = _resume_partial()
    r.call(STOP + 601.0, 18.86, mode="off", reading=False)
    r.clock.t = T0 + STOP + 601.2
    n = r.algo.decisions
    r.algo.calculate(19.0, 18.86, 8.0, hvac_mode="heat", force=True)
    assert r.algo.decisions == n + 1
