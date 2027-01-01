"""FloorPredictAlgorithm (VTherm-facing wrapper) and AppliedPowerTrace, HA-free."""
import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.model import LEGACY_PRIOR_PARAMS, LEGACY_PRIOR_POWER_W, IDX_AIR, DiscreteModel, FloorModelParams
from floorpredict.power_trace import AppliedPowerTrace

PARAMS = FloorModelParams(**LEGACY_PRIOR_PARAMS, power_w=LEGACY_PRIOR_POWER_W)
SP = 19.5


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Receipt:
    def __init__(self, applied, hvac_mode="heat"):
        self.applied_on_percent = applied
        self.hvac_mode = hvac_mode


def make(clock, params=PARAMS, **cfg):
    return FloorPredictAlgorithm("Bureau", 15, params, ControllerConfig(cycle_s=900.0, min_on_s=900.0, **cfg), clock=clock)


def test_trace_mean_and_reset_on_clock_jump_back():
    tr = AppliedPowerTrace()
    assert tr.mean(0, 10) is None
    tr.record(0.0, 1.0)
    tr.record(600.0, 0.0)
    assert tr.mean(0.0, 900.0) == pytest.approx(600 / 900)
    assert tr.mean(700.0, 900.0) == 0.0
    assert tr.mean(-100.0, -50.0) == 1.0  # before first record: first value
    tr.record(100.0, 0.5)  # clock went backwards -> fresh trace
    assert tr.last == 0.5 and tr.mean(0, 200) == 0.5
    d = tr.to_dict()
    tr2 = AppliedPowerTrace()
    tr2.load(d)
    assert tr2.last == 0.5
    tr2.load({"segments": [["x", 1]]})
    assert tr2.last is None


def test_unknown_temperature_gives_none_and_off_modes_give_zero():
    clk = Clock()
    a = make(clk)
    assert a.calculate(SP, None, 5.0, hvac_mode="heat") is None
    assert a.on_percent is None
    assert a.calculate(SP, 19.0, 5.0, hvac_mode="off") == 0.0
    assert a.calculate(None, 19.0, 5.0, hvac_mode="heat") == 0.0
    assert a.calculate(SP, 19.0, 5.0, hvac_mode="heat", power_shedding=True) == 0.0
    assert a.decisions == 0


def test_decides_once_per_cycle_and_on_setpoint_change():
    clk = Clock()
    a = make(clk)
    assert a.calculate(SP, 19.0, 5.0, hvac_mode="heat") == 1.0
    assert a.decisions == 1
    clk.advance(120)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert a.decisions == 1  # mid-cycle: no new decision
    clk.advance(120)
    a.calculate(SP + 1.0, 19.0, 5.0, hvac_mode="heat")
    assert a.decisions == 2  # setpoint changed
    clk.advance(900)
    a.calculate(SP + 1.0, 19.0, 5.0, hvac_mode="heat")
    assert a.decisions == 3  # a cycle elapsed
    clk.advance(120)
    a.calculate(SP + 1.0, 19.0, 5.0, hvac_mode="heat", force=True)
    assert a.decisions == 4


def test_hard_cut_is_applied_mid_cycle():
    clk = Clock()
    a = make(clk)
    assert a.calculate(SP, 19.0, 5.0, hvac_mode="heat") == 1.0
    clk.advance(60)
    assert a.calculate(SP, SP + 0.35, 5.0, hvac_mode="heat") == 0.0
    assert a.controller.state.last_reason == "hard_cut"


def test_receipts_feed_the_observer():
    """Decision says 1.0 but the actuator applied 0 (receipt): the slab estimate must not warm."""
    clk = Clock()
    a = make(clk)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    slab0 = a.controller.observer.x[0]
    a.on_command_receipt(Receipt(0.0))
    clk.advance(900)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert a.controller.observer.x[0] < slab0 + 0.05
    # and with power really applied the slab warms
    b = make(Clock())
    b.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    slab0 = b.controller.observer.x[0]
    b.on_command_receipt(Receipt(1.0))
    b._clock.advance(900)
    b.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert b.controller.observer.x[0] > slab0 + 0.15


def test_closed_loop_with_receipts_does_not_overshoot():
    clk = Clock()
    a = make(clk)
    plant = DiscreteModel(PARAMS)
    x = [17.0, 17.0, 15.0]
    peak_after_cut, cut_seen = -1.0, False
    for _ in range(16 * 4):
        u = a.calculate(SP, x[IDX_AIR], 5.0, hvac_mode="heat")
        a.on_command_receipt(Receipt(u))
        if cut_seen is False and u == 0.0 and a.decisions > 2:
            cut_seen = True
        for _ in range(3):
            x = plant.step(x, u, 5.0, 300.0)
        if cut_seen:
            peak_after_cut = max(peak_after_cut, x[IDX_AIR])
        clk.advance(900)
    assert cut_seen and peak_after_cut < SP + 0.05


def test_no_model_runs_fallback_and_set_model_upgrades():
    clk = Clock()
    a = make(clk, params=None)
    assert a.mode == "fallback"
    assert a.calculate(SP, 19.0, 5.0, hvac_mode="heat") == 1.0
    a.set_model(PARAMS, "file:test.json")
    assert a.mode == "predictive" and a.model_source == "file:test.json"
    assert a.controller.state.heating  # timing state kept
    clk.advance(10)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")  # decides again right away after a model swap
    assert a.decisions == 2
    assert a.diagnostics()["model"]["tau_h"] == pytest.approx([2.1, 43.6, 110.7], abs=0.1)


def test_state_roundtrip_and_restart_gap():
    clk = Clock()
    a = make(clk)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    a.on_command_receipt(Receipt(1.0))
    saved = a.save_state()
    clk.advance(100)
    b = make(clk)
    assert b.load_state(saved)
    assert b.on_percent == 1.0 and b.controller.state == a.controller.state
    b.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert b.decisions == 1  # still inside the cycle: no new decision
    clk.advance(2000)
    c = make(clk)
    c.load_state(saved)
    c.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert c.decisions == 2  # long gap: decides immediately
    assert not make(clk).load_state({"version": 99})
    assert not make(clk).load_state(None)


def test_reset_and_diagnostics_payload():
    clk = Clock()
    a = make(clk)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    d = a.diagnostics()
    assert d["on_percent"] == 1.0 and d["decisions"] == 1 and d["inputs"]["target"] == SP
    assert d["model"]["power_w"] == LEGACY_PRIOR_POWER_W
    a.reset()
    assert a.on_percent is None and a.decisions == 0 and a.controller.state.heating is False


def test_vtherm_facing_surface():
    """Attributes VTherm 10.6.2 reads on prop_algorithm (safety manager, services, attributes)."""
    clk = Clock()
    a = make(clk)
    for name in ("on_percent", "calculated_on_percent", "calculate", "update_realized_power", "update_parameters"):
        assert hasattr(a, name), name
    assert a.calculated_on_percent == 0.0  # unknown -> 0, never None
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert a.calculated_on_percent == 1.0
    a.update_parameters(tpi_coef_int=0.6, tpi_coef_ext=0.01)  # tolerated no-op
    a.calculate(SP, None, 5.0, hvac_mode="heat")
    assert a.on_percent is None and a.calculated_on_percent == 0.0


def test_fallback_without_model_does_not_survive_a_loaded_model():
    clk = Clock()
    a = make(clk, params=None)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    saved = a.save_state()
    assert saved["controller"]["controller"]["mode"] == "fallback"
    b = make(clk)  # same room, model now available
    assert b.load_state(saved)
    assert b.mode == "predictive"
    # a genuine divergence fallback (fallback_since set) is kept
    saved["controller"]["controller"]["fallback_since"] = clk()
    c = make(clk)
    c.load_state(saved)
    assert c.mode == "fallback"


def test_stale_or_undated_saved_state_is_ignored():
    clk = Clock()
    a = make(clk)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    saved = a.save_state()
    clk.advance(25 * 3600)
    b = make(clk)
    assert not b.load_state(saved)
    assert b.on_percent is None and b.controller.observer.state is None
    c = make(clk)
    assert not c.load_state({**saved, "saved_at": None})
    clk2 = Clock(saved["saved_at"] + 3600)
    d = make(clk2)
    assert d.load_state(saved)  # one hour old: still used


# -- usage values of the user panel ------------------------------------

def test_trace_integral_and_24h_persistence():
    tr = AppliedPowerTrace()
    assert tr.integral(0.0, 100.0) == (0.0, 0.0)
    tr.record(0.0, 1.0)
    tr.record(1800.0, 0.5)
    tr.record(3600.0, 0.0)
    assert tr.integral(0.0, 7200.0) == pytest.approx((1800.0 + 900.0, 7200.0))
    assert tr.integral(-3600.0, 3600.0) == pytest.approx((2700.0, 3600.0))  # before the first record: not covered
    for k in range(40):  # more than the 8 segments persisted before 0.3.2
        tr.record(7200.0 + k * 900.0, k % 2)
    tr2 = AppliedPowerTrace()
    tr2.load(tr.to_dict())
    assert tr2.integral(0.0, 50_000.0) == tr.integral(0.0, 50_000.0)


def test_hourly_extrema():
    from floorpredict.power_trace import HourlyExtrema

    ex = HourlyExtrema()
    assert ex.extrema(0.0) == (None, None)
    ex.record(3600.0, 19.0)
    ex.record(3700.0, 19.6)
    ex.record(7300.0, 18.8)
    assert ex.extrema(7300.0) == (18.8, 19.6)
    assert ex.extrema(7300.0 + 86400.0) == (18.8, 18.8)  # the first hour left the 24 h window
    ex.record(7300.0 + 3 * 86400.0, 20.0)  # buckets older than 25 h are dropped
    assert ex.to_dict()["buckets"] == [[7200.0 + 3 * 86400.0, 20.0, 20.0]]
    ex2 = HourlyExtrema()
    ex2.load({"buckets": [["x", 1, 2]]})
    assert ex2.extrema(0.0) == (None, None)


def test_usage_diagnostics_heating_time_extrema_and_measurement_age():
    clk = Clock()
    a = make(clk)
    d = a.diagnostics()
    assert d["heating_hours_24h"] is None and d["heating_window_h"] == 0.0
    assert d["measurement_age_min"] is None and d["air_max_24h_c"] is None
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    a.on_command_receipt(Receipt(1.0))
    a.last_measurement_ts = clk()
    clk.advance(1800)
    a.calculate(SP, 19.2, 5.0, hvac_mode="heat")
    a.on_command_receipt(Receipt(0.0))
    clk.advance(1800)
    d = a.diagnostics()
    assert d["heating_hours_24h"] == 0.5 and d["heating_ratio_24h"] == 0.5 and d["heating_window_h"] == 1.0
    assert d["air_min_24h_c"] == 19.0 and d["air_max_24h_c"] == 19.2
    assert d["measurement_age_min"] == 60.0
    assert d["last_measurement_iso"].endswith("+00:00")
    # restored after a restart
    b = make(clk)
    assert b.load_state(a.save_state())
    db = b.diagnostics()
    assert db["heating_hours_24h"] == 0.5 and db["air_max_24h_c"] == 19.2


def test_next_event_is_cleared_when_the_controller_is_not_consulted():
    clk = Clock()
    a = make(clk)
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert a.diagnostics()["next_event"]["kind"] == "cut"
    a.calculate(SP, 19.0, 5.0, hvac_mode="off")
    d = a.diagnostics()
    assert d["next_event"]["kind"] is None and d["relight_forecast"] is None
    a.calculate(SP, 19.0, 5.0, hvac_mode="heat", power_shedding=True)
    assert a.diagnostics()["next_event"]["kind"] is None
