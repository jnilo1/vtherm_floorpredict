"""Starting model scaled with the floor area, and the diagnostic of a heating limited by the
estimated slab."""
import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.learning import LearningConfig
from floorpredict.limit import SlabLimitMonitor
from floorpredict.model import PRIOR_AREA_M2, PRIOR_PARAMS, PRIOR_POWER_W, DiscreteModel, FloorModelParams

HOUR = 3600.0
T0 = 1_800_000_000.0
CYCLE = 1800.0


def slab_rate(p):
    """degC/h of the slab at full power, exchanges neglected."""
    return p.power_w / (p.C_s * 1e3) * 3600.0


def test_reference_area_and_power_give_the_reference_model():
    p = FloorModelParams.default_for_power(PRIOR_POWER_W, PRIOR_AREA_M2)
    assert {n: pytest.approx(getattr(p, n)) for n in PRIOR_PARAMS} == PRIOR_PARAMS and p.power_w == PRIOR_POWER_W


def test_area_sets_the_model_size_and_power_the_heating_rate():
    a = FloorModelParams.default_for_power(820.0, 11.85)
    strong = FloorModelParams.default_for_power(1640.0, 11.85)
    large = FloorModelParams.default_for_power(1640.0, 23.7)
    assert strong.C_s == pytest.approx(a.C_s) and slab_rate(strong) == pytest.approx(2 * slab_rate(a))
    assert large.C_s == pytest.approx(2 * a.C_s) and slab_rate(large) == pytest.approx(slab_rate(a))


@pytest.mark.parametrize("area", [None, 0, 0.0])
def test_without_area_the_starting_model_is_unchanged(area):
    """Same base identity: an installed thermostat keeps what it has learned."""
    k = 595.0 / PRIOR_POWER_W
    old = FloorModelParams(**{n: v * k for n, v in PRIOR_PARAMS.items()}, power_w=595.0)
    assert FloorModelParams.default_for_power(595.0, area).base_id() == old.base_id()


# -- monitor ------------------------------------------------------------------------------------


def feed(m, t, hours, air, sp=19.5, held=None, step=300.0):
    """``held``: function of time, or a constant; returns (end time, changes)."""
    changes = []
    for _ in range(int(hours * HOUR / step)):
        c = m.observe(t, air, sp, held(t) if callable(held) else held)
        if c:
            changes.append((c, t))
        t += step
    return t, changes


def quarter(t):
    return 1.0 if t % (2 * HOUR) < HOUR / 2 else None


def test_limited_after_a_day_then_ended_when_the_room_recovers():
    m = SlabLimitMonitor()
    t, changes = feed(m, T0, 23.9, 18.8, held=quarter)
    assert changes == [] and m.active_since is None
    t, changes = feed(m, t, 1, 18.8, held=quarter)
    assert [c for c, _ in changes] == ["start"] and m.active_since is not None
    f = m.figures()
    assert f["mean_deficit_c"] == pytest.approx(0.7) and f["slab_cut_h"] == pytest.approx(6.2, abs=0.3)
    assert f["heating_held_back_h"] == f["slab_cut_h"]
    t, changes = feed(m, t, 48, 19.45)
    assert [c for c, _ in changes] == ["end"] and m.active_since is None and m.ended


@pytest.mark.parametrize("air,held", [(18.5, None), (19.4, quarter), (18.5, lambda t: 1.0 if t % (24 * HOUR) < HOUR else None)])
def test_a_deficit_alone_or_cuts_alone_are_not_a_limitation(air, held):
    m = SlabLimitMonitor()
    assert feed(m, T0, 72, air, held=held)[1] == []


def test_the_warm_up_after_a_setpoint_raise_is_not_observed():
    m = SlabLimitMonitor()
    t, _ = feed(m, T0, 24, 16.0, sp=16.0)
    before = m.figures()
    t, _ = feed(m, t, 5.9, 17.0, sp=19.5, held=1.0)
    assert m.figures()["slab_cut_h"] == 0.0 and m.figures()["deficit_c_h"] == 0.0
    assert m.figures()["observed_h"] == pytest.approx(before["observed_h"], abs=0.2)
    feed(m, t, 1, 17.0, sp=19.5, held=1.0)
    assert m.figures()["slab_cut_h"] > 0.0


def test_gaps_and_pauses_are_not_observed():
    m = SlabLimitMonitor()
    m.observe(T0, 18.0, 19.5, 1.0)
    m.observe(T0 + 2 * HOUR, 18.0, 19.5, 1.0)
    assert m.figures()["observed_h"] == 0.0
    m.pause()
    m.observe(T0 + 2 * HOUR + 300, 18.0, 19.5, 1.0)
    assert m.figures()["observed_h"] == 0.0


def test_saved_and_restored_and_unknown_after_two_days_without_observation():
    m = SlabLimitMonitor()
    t, _ = feed(m, T0, 30, 18.8, held=quarter)
    m2 = SlabLimitMonitor()
    m2.load(m.to_dict(), t)
    assert m2.active_since == m.active_since and m2.figures() == m.figures()
    assert m2.observe(t + 60, 18.8, 19.5, None) is None                 # not announced twice
    m2.observe(t + 60 * HOUR, 18.8, 19.5, None)
    assert m2.active_since is None and not m2.ended
    for bad in (None, [], {"buckets": "x"}, {"buckets": [[1, 2]], "active_since": "a"}, {"buckets": [[t, -1, 0, 0, 0]]}):
        m3 = SlabLimitMonitor()
        m3.load(bad, t)
        assert m3.buckets == [] and m3.active_since is None


# -- through the algorithm ------------------------------------------------------------------------


class Receipt:
    hvac_mode, cycle_duration_sec = "heat", CYCLE

    def __init__(self, u):
        self.applied_on_percent = u


def run_cold_room(algo, clk, days, power=1430.0, area=11.85, t_ext=-10.0):
    """The starting model itself as the room, held in a cold climate."""
    p = FloorModelParams.default_for_power(power, area)
    plant = DiscreteModel(p)
    x = [25.0, 19.0, (p.G_aw * 19.0 + p.G_we * t_ext) / (p.G_aw + p.G_we)]     # cold for a long time
    start, u_cmd, seen = None, 0.0, set()
    for _ in range(int(days * 86400 / 300)):
        now = clk[0]
        end = start is None or now >= start + CYCLE
        algo.last_measurement_ts = now
        u = algo.calculate(19.5, round(x[1], 2), t_ext, hvac_mode="heat", cycle_boundary=end) or 0.0
        seen.add(algo._last_decision.reason)
        if end or u != u_cmd:
            algo.on_command_receipt(Receipt(u))
            start, u_cmd = now, u
        x = plant.step(x, 1.0 if now < start + u_cmd * CYCLE else 0.0, t_ext, 300.0)
        clk[0] += 300.0
    return seen


def make(clk, area, slab_cut_c=27.0):
    return FloorPredictAlgorithm("room", 30, FloorModelParams.default_for_power(1430.0, area),
                                 ControllerConfig(cycle_s=CYCLE, min_on_s=CYCLE, slab_cut_c=slab_cut_c),
                                 clock=lambda: clk[0], learning=LearningConfig())


def test_limited_room_is_reported_kept_across_a_restart_and_cleared_by_a_reset():
    clk = [T0]
    algo = make(clk, 11.85)
    assert "slab_cut" in run_cold_room(algo, clk, 3)
    d = algo.diagnostics()
    assert d["slab_limited"] and d["slab_limited_since_iso"] and d["slab_limit"]["slab_cut_h"] > 2
    assert [e["kind"] for e in algo.manager.events].count("slab_limited_start") == 1
    saved = algo.save_state()
    again = make(clk, 11.85)
    assert again.load_state(saved) and again.diagnostics()["slab_limited"]
    other = make(clk, 20.0)                            # another area: another model, other figures
    other.load_state(saved)
    assert not other.diagnostics()["slab_limited"] and other.diagnostics()["slab_limit"]["observed_h"] == 0.0
    del saved["slab_limit"]                            # state of 0.5.2
    old = make(clk, 11.85)
    assert old.load_state(saved) and not old.diagnostics()["slab_limited"]
    again.reset()
    assert not again.diagnostics()["slab_limited"]


def test_a_room_not_limited_is_not_reported():
    clk = [T0]
    algo = make(clk, 11.85)
    run_cold_room(algo, clk, 3, t_ext=5.0)
    d = algo.diagnostics()
    assert not d["slab_limited"] and d["slab_limit"]["observed_h"] > 40


@pytest.mark.parametrize("how", ["off", "shedding", "safety", "stale"])
def test_nothing_is_observed_without_regulation(how):
    clk = [T0]
    algo = make(clk, 11.85)
    if how == "safety":
        algo.safety_probe = lambda: True
    for _ in range(40):
        algo.last_measurement_ts = clk[0] if how != "stale" else T0 - 2.9 * HOUR
        algo.calculate(19.5, 18.0, -10.0, hvac_mode="off" if how == "off" else "heat", power_shedding=how == "shedding")
        clk[0] += 10.0
    assert algo.diagnostics()["slab_limit"]["observed_h"] == 0.0
