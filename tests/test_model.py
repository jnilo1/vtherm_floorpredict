import math

import pytest

from floorpredict.model import (
    LEGACY_PRIOR_PARAMS,
    LEGACY_PRIOR_POWER_W,
    IDX_AIR,
    IDX_SLAB,
    IDX_WALL,
    DiscreteModel,
    FloorModelParams,
    discretize,
    expm,
)

LEGACY = FloorModelParams(**LEGACY_PRIOR_PARAMS, power_w=LEGACY_PRIOR_POWER_W)


def test_expm_identity_and_diagonal():
    e = expm([[0.0, 0.0], [0.0, 0.0]])
    assert e == [[1.0, 0.0], [0.0, 1.0]]
    e = expm([[-2.0, 0.0], [0.0, 3.0]])
    assert math.isclose(e[0][0], math.exp(-2.0), rel_tol=1e-12)
    assert math.isclose(e[1][1], math.exp(3.0), rel_tol=1e-12)
    assert abs(e[0][1]) < 1e-15 and abs(e[1][0]) < 1e-15


def test_expm_rotation():
    # exp([[0,-t],[t,0]]) = rotation matrix
    t = 1.3
    e = expm([[0.0, -t], [t, 0.0]])
    assert math.isclose(e[0][0], math.cos(t), abs_tol=1e-12)
    assert math.isclose(e[1][0], math.sin(t), abs_tol=1e-12)


def test_discretize_small_step_matches_euler():
    a, b = LEGACY.matrices()
    ad, bd = discretize(LEGACY, 1.0)
    for i in range(3):
        for j in range(3):
            assert math.isclose(ad[i][j], (1.0 if i == j else 0.0) + a[i][j], abs_tol=1e-6)
        for j in range(2):
            assert math.isclose(bd[i][j], b[i][j], rel_tol=1e-3, abs_tol=1e-7)


def test_discretize_composition():
    """Two 300 s steps equal one 600 s step (exactness of the ZOH discretisation)."""
    m = DiscreteModel(LEGACY)
    x0 = [22.0, 19.0, 16.0]
    x1 = m.step(m.step(x0, 1.0, 5.0, 300.0), 1.0, 5.0, 300.0)
    x2 = m.step(x0, 1.0, 5.0, 600.0)
    for a_, b_ in zip(x1, x2):
        assert math.isclose(a_, b_, abs_tol=1e-9)


def test_time_constants_match_fit():
    tau = DiscreteModel(LEGACY).time_constants_h()
    assert tau == pytest.approx([2.08, 43.6, 110.7], rel=0.02)


def test_steady_state_and_convergence():
    ss = LEGACY.steady_state(0.0, 10.0)
    assert all(math.isclose(v, 10.0, abs_tol=1e-9) for v in ss)
    ss = LEGACY.steady_state(1.0, 0.0)
    # 1055 W into a room: air well above ext, slab above air, walls below air
    assert ss[IDX_SLAB] > ss[IDX_AIR] > ss[IDX_WALL] > 0.0
    # long simulation converges to steady state
    m = DiscreteModel(LEGACY)
    x = [0.0, 0.0, 0.0]
    for _ in range(6000):
        x = m.step(x, 1.0, 0.0, 1800.0)
    assert x == pytest.approx(ss, abs=1e-3)


def test_free_rise_peak_after_heating():
    m = DiscreteModel(LEGACY)
    x = [23.0, 19.3, 16.5]  # hot slab, air below setpoint
    peak, t_peak = m.free_rise_peak(x, 5.0, 8 * 3600.0)
    assert peak > 19.3
    assert 0 < t_peak < 8 * 3600.0
    # cold slab: no rise, peak is the current air
    peak2, t2 = m.free_rise_peak([18.0, 19.3, 16.5], 5.0, 8 * 3600.0)
    assert peak2 == 19.3 and t2 == 0.0


def test_peak_after_pulse_monotonic_in_pulse_length():
    m = DiscreteModel(LEGACY)
    x = [21.0, 19.3, 16.5]
    peaks = [m.peak_after_pulse(x, 5.0, 1.0, f * 900.0, 8 * 3600.0)[0] for f in (0.0, 0.25, 0.5, 1.0)]
    assert peaks == sorted(peaks) and peaks[-1] > peaks[0]
    assert peaks[0] == m.free_rise_peak(x, 5.0, 8 * 3600.0)[0]


def test_default_for_power_scales_everything():
    from floorpredict.model import PRIOR_PARAMS, PRIOR_POWER_W, PRIOR_VERSION

    p = FloorModelParams.default_for_power(595.0)
    k = 595.0 / PRIOR_POWER_W
    assert math.isclose(p.C_s, PRIOR_PARAMS["C_s"] * k)
    assert math.isclose(p.G_we, PRIOR_PARAMS["G_we"] * k)
    assert PRIOR_VERSION.startswith("floor-")
    # scaling capacities and conductances together keeps the time constants
    prior = FloorModelParams(**PRIOR_PARAMS, power_w=PRIOR_POWER_W)
    assert DiscreteModel(p).time_constants_h() == pytest.approx(DiscreteModel(prior).time_constants_h(), rel=1e-9)
    # the historical prior stays available for the archived benches
    g = FloorModelParams.legacy_for_power(595.0)
    assert math.isclose(g.C_s, LEGACY_PRIOR_PARAMS["C_s"] * 595.0 / LEGACY_PRIOR_POWER_W)


def test_from_dict_fit_json_shape_and_validation():
    p = FloorModelParams.from_dict({"params": LEGACY_PRIOR_PARAMS, "rmse_C": 0.04}, power_w=1055.0)
    assert p == LEGACY
    with pytest.raises(ValueError):
        FloorModelParams.from_dict({"params": LEGACY_PRIOR_PARAMS})
    with pytest.raises(ValueError):
        FloorModelParams(**{**LEGACY_PRIOR_PARAMS, "C_s": -1.0}, power_w=1055.0)
    with pytest.raises(ValueError):
        FloorModelParams(**LEGACY_PRIOR_PARAMS, power_w=float("nan"))
