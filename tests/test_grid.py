"""Reversible neighbourhood of the multipliers.

New proposals lie on the logarithmic grid 1.1 ** n anchored on 1.0, within [0.5, 2]: up +10 %,
the reciprocal step down about -9.09 %. Every step can be undone exactly; the prior is reachable
from 0.90 by a finite walk. Historical values off the grid (0.90 validated on the test room) are kept
exactly until a new proposal is validated; their neighbours are the grid points just below and
just above. Refusals are not remapped; a provisional candidate at the migration stays as it is.
"""
import pytest

from floorpredict.adaptive import ModelManager
from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.learning import GRID_VERSION, LearningConfig, LearningState, Multipliers, grid_index, grid_neighbours, grid_value
from floorpredict.model import FloorModelParams

CFG = LearningConfig()
R = 1.0 + CFG.step
LO, HI = CFG.bound_lo, CFG.bound_hi
P = FloorModelParams.default_for_power(890.0)


def _gains(m):
    return sorted(n.k_gain for n in m.neighbours(CFG.step, LO, HI) if n.k_time == m.k_time and n.k_rest == m.k_rest and n.k_gain != m.k_gain)


def test_grid_points_and_bounds():
    pts = [grid_value(n, R) for n in range(-8, 9)]
    inside = [p for p in pts if LO <= p <= HI]
    assert inside[0] == pytest.approx(0.513158, abs=1e-6) and inside[-1] == pytest.approx(1.948717, abs=1e-6)
    assert len(inside) == 15 and grid_value(0, R) == 1.0
    assert grid_value(1, R) == 1.1 and grid_value(-1, R) == round(1 / 1.1, 6)
    # up +10 %, down about -9.09 %
    assert grid_value(1, R) / 1.0 - 1 == pytest.approx(0.10)
    assert 1 - grid_value(-1, R) == pytest.approx(0.0909, abs=1e-4)


def test_exact_round_trip_between_grid_points():
    m = Multipliers()
    for _ in range(5):                        # up five steps, then down five
        m = Multipliers(k_gain=max(_gains(m)))
    assert m.k_gain == grid_value(5, R)
    for _ in range(5):
        m = Multipliers(k_gain=min(_gains(m)))
    assert m.k_gain == 1.0 and m.is_prior() and m.key() == Multipliers().key()
    # and down then up
    m = Multipliers(k_gain=min(_gains(Multipliers())))
    assert max(_gains(m)) == 1.0


def test_prior_reachable_from_the_historical_090():
    m = Multipliers(k_gain=0.90)
    assert grid_index(0.90, R) is None
    assert _gains(m) == [grid_value(-2, R), grid_value(-1, R)]       # 0.826446 and 0.909091
    up = Multipliers(k_gain=max(_gains(m)))
    assert max(_gains(up)) == 1.0
    # the other two multipliers are kept exactly
    assert all(n.k_time == 1.0 and n.k_rest == 1.0 for n in m.neighbours(CFG.step, LO, HI) if n.k_gain != 0.90)


def test_bounds_are_respected():
    top = Multipliers(k_gain=grid_value(7, R))
    assert _gains(top) == [grid_value(6, R)]
    low = Multipliers(k_gain=0.5)                       # off grid, at the bound
    assert _gains(low) == [grid_value(-7, R)]
    assert all(LO <= v <= HI for v in grid_neighbours(0.52, R, LO, HI))


def test_canonical_identities():
    # a value read back from JSON (rounded or not) is the same grid point and the same key
    for raw in (1 / 1.1, 0.909091, 0.9090909090909091):
        assert grid_index(raw, R) == -1
    assert Multipliers(k_gain=1.1 * 1.1).key() == Multipliers(k_gain=grid_value(2, R)).key()
    a = Multipliers(k_gain=1.0)
    for _ in range(3):
        a = Multipliers(k_gain=max(_gains(a)))
    assert a.k_gain == grid_value(3, R) == 1.331


def _manager_with(state: dict):
    c = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    m = ModelManager(P, CFG, c)
    m.load({"state": state}, thermal_state_kept=True, now=2_000_000.0)
    return m


def test_migration_keeps_the_three_multipliers_and_the_refusals():
    old = LearningState(validated=Multipliers(k_gain=0.90, k_time=1.21, k_rest=0.729)).to_dict()
    old["refusals"] = [["0.8100/1.2100/0.7290", 1.0, 3, "degradation", "0.9000/1.2100/0.7290"]]
    old["refusal_history"] = {"0.8100/1.2100/0.7290|0.9000/1.2100/0.7290": {"degradations": 1, "last_degradation_total": 3, "expiries": 0, "last_expiry_total": None, "retries": 0, "last_ts": 1.0}}
    old["sequences_total"] = 3
    old["sequence_marks"] = {}
    del old["grid_version"]
    m = _manager_with(old)
    st = m.state
    assert st.validated == Multipliers(k_gain=0.90, k_time=1.21, k_rest=0.729)       # not rounded
    assert st.grid_version == GRID_VERSION
    assert st.validated.off_grid(CFG.step) == ["k_gain", "k_rest"]                     # 1.21 = 1.1 ** 2
    assert "0.8100/1.2100/0.7290|0.9000/1.2100/0.7290" in st.refusal_history
    # the refusal is not transposed onto the new grid neighbour 0.826446
    assert m.learner.blocked_candidates(st.validated) == {"0.8100/1.2100/0.7290"}
    ev = [e for e in m.events if e["kind"] == "grid_transition"]
    assert len(ev) == 1 and "hors grille (k_gain, k_rest)" in ev[0]["text"]
    # the effective model is the one of the kept multipliers
    assert m.controller.params.power_w == pytest.approx(P.power_w * 0.90)
    # loaded again (now with grid_version 2): no second transition event
    m2 = _manager_with(m.state.to_dict())
    assert not [e for e in m2.events if e["kind"] == "grid_transition"]


def test_migration_keeps_a_provisional_candidate_provisional():
    old = LearningState(validated=Multipliers(k_gain=0.90), provisional=Multipliers(k_gain=0.81), status="provisional").to_dict()
    old["activated_ts"] = 1_999_000.0
    old["episodes_since_activation"] = 2
    del old["grid_version"]
    m = _manager_with(old)
    st = m.state
    assert st.provisional == Multipliers(k_gain=0.81) and st.status == "provisional"
    assert st.episodes_since_activation == 2 and st.validated == Multipliers(k_gain=0.90)
    assert m.controller.params.power_w == pytest.approx(P.power_w * 0.81)
    assert "candidat provisoire 0,8100/1,0000/1,0000 conservé en validation" in m.events[-1]["text"]


def test_service_guard_still_blocks_a_refused_direction_on_the_grid():
    m = _manager_with(LearningState(validated=Multipliers(k_gain=0.90)).to_dict())
    m.service.refuse_direction("k_gain-", 1.0, m.state.sequences_total)
    assert "k_gain-" in m.service.blocked_directions(m.state.sequences_total)
