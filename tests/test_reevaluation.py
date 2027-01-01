"""Seen with the real VTherm: the cycle-long periodic call of VTherm decides as a
cycle boundary from half a cycle after the last decision. After a pulse started off its phase,
that call met min_on, held the heating and the next decision came one cycle later. A decision held
by a minimum on (or off) time ending within the cycle now asks for a call at that end."""
import pytest

from .test_deadlines import CFG, CYCLE, T0, _heating_run, _idle_run


def test_a_decision_held_by_min_on_is_reevaluated_at_its_end():
    r = _heating_run()
    r.call(1200.0, 18.85, boundary=True)            # periodic call, 20 min into the pulse
    assert r.log[-1][2] == "heating" and r.algo.on_percent == 1.0
    assert r.algo.reevaluation_ts == pytest.approx(T0 + CFG.min_on_s)
    assert r.algo.next_call_ts == r.algo.reevaluation_ts
    r.call(CYCLE + 0.05, 18.9, new_reading=False)    # the handler's call at the end of min_on
    assert r.log[-1] == (round(CYCLE + 0.05, 3), r.algo.on_percent, "cut_partial")
    assert 0.0 < r.algo.on_percent < 1.0
    assert r.algo.reevaluation_ts is None


def test_a_decision_held_by_min_off_is_reevaluated_at_its_end():
    r = _idle_run()                                  # cut at T0, min_off_hold at the next cycle
    r.call(CYCLE + 900.0, 18.85, boundary=True)      # periodic call half a cycle later
    assert r.log[-1][2] == "min_off_hold"
    assert r.algo.reevaluation_ts == pytest.approx(T0 + CFG.min_off_s)
    r.call(CFG.min_off_s + 0.05, 18.85, new_reading=False)
    assert r.log[-1][2] == "relight" and r.algo.on_percent == 1.0


def test_no_reevaluation_when_nothing_is_held():
    r = _heating_run()
    r.call(CYCLE + 0.01, 18.9, boundary=True)        # min_on over: the partial last cycle
    assert r.log[-1][2] == "cut_partial" and r.algo.reevaluation_ts is None
    r = _heating_run()
    r.algo.controller.observer.state.x = [18.0, 18.85, 16.5]
    r.call(CYCLE + 0.01, 18.85, boundary=True)       # min_on over, still heating
    assert r.log[-1][2] == "heating" and r.algo.reevaluation_ts is None


def test_reevaluation_survives_a_restart():
    r = _heating_run()
    r.call(1200.0, 18.85, boundary=True)
    saved = r.algo.save_state()
    from floorpredict.algo import FloorPredictAlgorithm
    from floorpredict.learning import LearningConfig

    from .test_deadlines import P, Clock
    clock = Clock(T0 + 1300.0)
    b = FloorPredictAlgorithm("Chambre", CYCLE / 60.0, P, CFG, clock=clock, learning=LearningConfig())
    assert b.load_state(saved)
    assert b.reevaluation_ts == pytest.approx(T0 + CFG.min_on_s)
