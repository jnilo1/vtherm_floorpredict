import pytest

from floorpredict.model import LEGACY_PRIOR_PARAMS, LEGACY_PRIOR_POWER_W, IDX_AIR, IDX_SLAB, IDX_WALL, DiscreteModel, FloorModelParams
from floorpredict.observer import INIT_SLAB_OFFSET, INIT_WALL_OFFSET, ObserverState, StateObserver

PARAMS = FloorModelParams(**LEGACY_PRIOR_PARAMS, power_w=LEGACY_PRIOR_POWER_W)


def test_reset_offsets():
    obs = StateObserver(DiscreteModel(PARAMS))
    obs.reset(19.0, 0.0)
    assert obs.x == [19.0 + INIT_SLAB_OFFSET, 19.0, 19.0 + INIT_WALL_OFFSET]


def test_correct_moves_unmeasured_states_same_direction():
    obs = StateObserver(DiscreteModel(PARAMS), gain_unmeasured=0.15)
    obs.reset(19.0, 0.0)
    err = obs.correct(0.0, 19.4)
    assert err == pytest.approx(0.4)
    assert obs.x[IDX_AIR] == 19.4
    assert obs.x[IDX_SLAB] == pytest.approx(20.5 + 0.06)
    assert obs.x[IDX_WALL] == pytest.approx(16.0 + 0.06)


def test_predict_advances_time_and_handles_bad_timestamps():
    obs = StateObserver(DiscreteModel(PARAMS))
    obs.reset(19.0, 1000.0)
    obs.predict(1900.0, 1.0, 5.0)  # heating 15 min -> slab warms
    assert obs.x[IDX_SLAB] > 19.0 + INIT_SLAB_OFFSET
    x_before = list(obs.x)
    obs.predict(1800.0, 1.0, 5.0)  # clock going backwards: no-op on state
    assert obs.x == x_before
    assert obs.state.last_ts == 1800.0


def test_predict_long_gap_is_capped():
    obs = StateObserver(DiscreteModel(PARAMS), max_step_s=1800.0)
    obs.reset(19.0, 0.0)
    obs.predict(10 * 86400.0, 0.0, -10.0)  # 10 days off at -10 degC
    # capped at 8 * max_step = 4 h, so the room has not frozen
    assert obs.x[IDX_AIR] > 15.0


def test_divergence_tracking():
    """0.4.6: the divergence is a run of observations; the time
    elapsed since a single innovation is not evidence."""
    obs = StateObserver(DiscreteModel(PARAMS), divergence_err_c=0.5)
    obs.reset(19.0, 0.0)
    obs.correct(0.0, 19.0)
    assert obs.diverged_for_s(100.0) == 0.0
    obs.state.x[IDX_AIR] = 19.0
    obs.correct(100.0, 19.8)  # err 0.8 -> start of a divergence run, one observation
    assert obs.diverged_for_s(1000.0) == 0.0 and not obs.divergence_confirmed(600.0)
    obs.state.x[IDX_AIR] = 19.0
    obs.correct(1000.0, 19.8)  # second observation above the threshold
    assert obs.diverged_for_s() == 900.0 and obs.divergence_confirmed(900.0)
    obs.correct(1900.0, 19.9)  # err 0.1 -> cleared
    assert obs.diverged_for_s(2000.0) == 0.0 and obs.state.diverged_obs == 0


def test_observer_tracks_true_plant_when_started_wrong():
    """Start the observer 2 degC off on the slab; after a few hours it converges."""
    model = DiscreteModel(PARAMS)
    obs = StateObserver(model, gain_unmeasured=0.15)
    x_true = [24.0, 19.5, 16.0]
    obs.reset(19.5, 0.0)
    obs.state.x[IDX_SLAB] = 22.0
    dt = 300.0
    ts = 0.0
    for k in range(24 * 12):  # 24 h, heater off
        ts += dt
        x_true = model.step(x_true, 0.0, 5.0, dt)
        obs.predict(ts, 0.0, 5.0)
        obs.correct(ts, x_true[IDX_AIR])
    assert abs(obs.x[IDX_SLAB] - x_true[IDX_SLAB]) < 0.15


def test_state_roundtrip():
    obs = StateObserver(DiscreteModel(PARAMS))
    obs.reset(19.0, 10.0)
    obs.correct(10.0, 19.2)
    d = obs.state.to_dict()
    obs2 = StateObserver(DiscreteModel(PARAMS))
    assert obs2.restore(d)
    assert obs2.state == obs.state
    assert not obs2.restore({"x": [1.0]})
    assert not obs2.restore(None)
