"""The daily proposal slot
taken by a snapshot is given back when its computation is lost (exception in the worker, result
discarded for a stale generation or changed conditions), with the identity of the reservation
and of its learner: a newer reservation, a reset, a reload or a model change is never
overwritten. A valid scoring consumes the slot, even when the current set is kept. The retry
waits for the next learning tick."""
import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.learning import LearningConfig, Multipliers
from floorpredict.model import FloorModelParams
from floorpredict.service import ServiceWindow

PRIOR = FloorModelParams.default_for_power(890)
DAY = 86400.0


def _algo():
    now = [1800000000.0]
    a = FloorPredictAlgorithm("slot", 30, PRIOR, ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0], learning=LearningConfig())
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 19.5, 5, hvac_mode="heat", force=True)
    m = a.manager
    m.learner.can_propose = lambda t: (True, "ok") if (m.state.last_proposal_ts is None or t - m.state.last_proposal_ts >= DAY) else (False, "une proposition par 24 h")
    w = ServiceWindow(seconds=48 * 3600.0, inband_s=48 * 3600.0, overshoot_max=0.05, n_obs=96, setpoint=19.5, started_ts=0.0, episodes=4)
    m.service.reference = {"window": w.to_dict(), "multipliers": m.state.validated.to_dict(), "since_ts": 0.0}
    m.state.last_proposal_ts = now[0] - 2 * DAY
    return a, now


def test_exception_in_the_worker_gives_the_slot_back():
    a, now = _algo()
    before = a.manager.state.last_proposal_ts
    snap = a.learning_prepare()
    assert snap is not None and a.manager.state.last_proposal_ts == now[0]
    model_before = a.effective_params
    assert a.learning_release(snap, "ValueError: boom") is True
    m = a.manager
    assert m.state.last_proposal_ts == before
    assert m.compute_errors == 1 and m.last_compute_error["slot_released"] is True
    assert m.diagnostics()["last_compute_error"]["text"] == "ValueError: boom"
    assert a.effective_params == model_before and m.state.provisional is None
    # the retry happens at the next learning tick (30 min), not 24 h later
    assert not a.learning_due(now[0] + 60)
    now[0] += a.learning_interval_s
    assert a.learning_due()
    assert a.learning_prepare() is not None


def test_persistent_exception_is_bounded_by_the_tick_cadence():
    a, now = _algo()
    attempts = 0
    for _ in range(4 * 2):                 # 4 h of ticks every 30 min
        a.last_measurement_ts = now[0]     # the sensor stays fresh
        if a.learning_due():
            snap = a.learning_prepare()
            if snap is not None:
                attempts += 1
                a.learning_release(snap, "RuntimeError: persistent")
        now[0] += 1800.0
    assert attempts == 8 and a.manager.compute_errors == 8
    assert len([e for e in a.manager.events if e["kind"] == "compute_error"]) == 8


def test_valid_scoring_keeps_the_slot_even_when_the_set_is_kept():
    a, now = _algo()
    snap = a.learning_prepare()
    result = a.learning_compute(snap)
    result.update(best=None, best_res=None, base={"score": 0.1}, n_eval=5)
    assert a.learning_apply(result) == "kept"
    assert a.manager.state.last_proposal_ts == now[0]
    # an exception reported afterwards for that same snapshot changes nothing
    assert a.learning_release(snap, "late") is False
    assert a.manager.state.last_proposal_ts == now[0]


def test_stale_generation_gives_the_slot_back():
    a, now = _algo()
    before = a.manager.state.last_proposal_ts
    snap = a.learning_prepare()
    result = a.learning_compute(snap)
    a.manager.generation += 1
    assert a.learning_apply(result) == "discarded"
    assert a.manager.state.last_proposal_ts == before


def test_setpoint_change_during_the_computation_gives_the_slot_back():
    a, now = _algo()
    before = a.manager.state.last_proposal_ts
    snap = a.learning_prepare()
    result = a.learning_compute(snap)
    a._last_inputs["target"] = 20.0          # the setpoint changed meanwhile
    assert a.learning_apply(result) == "discarded"
    assert "consigne" in a.manager.state.reason
    assert a.manager.state.last_proposal_ts == before


def test_reset_during_the_computation_does_not_overwrite_the_new_learner():
    a, now = _algo()
    snap = a.learning_prepare()
    a.reset_learning()
    m = a.manager
    m.state.last_proposal_ts = None
    w = ServiceWindow(seconds=48 * 3600.0, inband_s=48 * 3600.0, overshoot_max=0.05, n_obs=96, setpoint=19.5, started_ts=0.0, episodes=4)
    m.service.reference = {"window": w.to_dict(), "multipliers": m.state.validated.to_dict(), "since_ts": 0.0}
    m.learner.can_propose = lambda t: (True, "ok")
    now[0] += 1800.0
    newer = a.learning_prepare()
    assert newer is not None and m.state.last_proposal_ts == now[0]
    # the exception of the computation started before the reset arrives now
    assert a.learning_release(snap, "ValueError: old") is False
    assert m.state.last_proposal_ts == now[0]
    # an older reservation of the same learner is not given back over a newer one either
    assert a.learning_release(newer, None) is True
    assert m.state.last_proposal_ts is None


def test_model_reload_during_the_computation():
    a, now = _algo()
    snap = a.learning_prepare()
    a.set_model(FloorModelParams.default_for_power(1000), "file:test.json")
    assert a.manager.state.last_proposal_ts is None
    assert a.learning_release(snap, "ValueError: old") is False
    assert a.manager.state.last_proposal_ts is None


def test_verdict_snapshot_has_no_slot():
    a, now = _algo()
    assert a.learning_release({"verdict": "validated"}, "x") is False
    assert a.manager.compute_errors == 0
