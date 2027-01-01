import pytest

from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.model import LEGACY_PRIOR_PARAMS, LEGACY_PRIOR_POWER_W, IDX_AIR, DiscreteModel, FloorModelParams

PARAMS = FloorModelParams(**LEGACY_PRIOR_PARAMS, power_w=LEGACY_PRIOR_POWER_W)
SP = 19.5
CYCLE = 900.0


def make(**overrides):
    return PredictiveCutController(PARAMS, ControllerConfig(**overrides))


def test_no_model_falls_back_to_hysteresis():
    c = PredictiveCutController(None)
    d = c.update(0.0, 19.0, 5.0, SP)
    assert d.mode == "fallback" and d.on_percent == 1.0 and d.reason == "fallback_relight"
    d = c.update(CYCLE, 19.6, 5.0, SP)
    assert d.on_percent == 1.0 and d.reason == "fallback_heating"
    d = c.update(2 * CYCLE, 19.71, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "fallback_cut"
    d = c.update(3 * CYCLE, 19.3, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "fallback_idle"
    assert c.diagnostics(3 * CYCLE)["model"] == "missing"


def test_cold_start_heats_then_cuts_before_setpoint():
    """Closed loop on the model itself: the cut comes before the air reaches SP
    and the subsequent free rise does not overshoot."""
    c = make(cycle_s=CYCLE)
    plant = DiscreteModel(PARAMS)
    x = [17.0, 17.0, 15.0]
    ts = 0.0
    u = 0.0
    cut_air = None
    peak_after_cut = -1.0
    for k in range(12 * 4):  # 12 h
        d = c.update(ts, x[IDX_AIR], 5.0, SP, u_applied=u)
        if cut_air is None and u > 0.0 and d.on_percent < u:
            cut_air = x[IDX_AIR]  # first decision that starts the cut (partial or full)
        u = d.on_percent
        for _ in range(3):
            x = plant.step(x, u, 5.0, 300.0)
        if cut_air is not None:
            peak_after_cut = max(peak_after_cut, x[IDX_AIR])
        ts += CYCLE
    assert cut_air is not None and cut_air < SP
    assert peak_after_cut < SP + 0.05


def test_partial_final_pulse():
    """When the cut falls inside the next cycle, a fractional on_percent is published."""
    c = make(cycle_s=CYCLE)
    plant = DiscreteModel(PARAMS)
    x = [17.0, 17.0, 15.0]
    ts, u = 0.0, 0.0
    reasons = []
    for k in range(16 * 4):
        d = c.update(ts, x[IDX_AIR], 5.0, SP, u_applied=u)
        reasons.append(d.reason)
        u = d.on_percent
        for _ in range(3):
            x = plant.step(x, u, 5.0, 300.0)
        ts += CYCLE
    assert "cut_partial" in reasons
    i = reasons.index("cut_partial")
    assert reasons[i + 1] == "cut_peak"  # the partial cycle is the last of the pulse
    # all-or-nothing variant never publishes fractions
    c2 = make(cycle_s=CYCLE, partial_pulse=False)
    x = [17.0, 17.0, 15.0]
    ts, u = 0.0, 0.0
    for k in range(16 * 4):
        d = c2.update(ts, x[IDX_AIR], 5.0, SP, u_applied=u)
        assert d.on_percent in (0.0, 1.0)
        u = d.on_percent
        for _ in range(3):
            x = plant.step(x, u, 5.0, 300.0)
        ts += CYCLE


def test_min_on_hold_then_cut():
    c = make(cycle_s=CYCLE, min_on_s=1800.0)
    # force heating state and a hot slab so the peak is immediately above SP
    d = c.update(0.0, 19.0, 5.0, SP)
    assert d.on_percent == 1.0 and d.reason == "relight"
    c.observer.state.x[0] = 26.0  # very hot slab -> peak >= SP
    d = c.update(CYCLE, 19.2, 5.0, SP)
    assert d.on_percent == 1.0 and d.reason == "min_on_hold"
    c.observer.state.x[0] = 26.0
    d = c.update(2 * CYCLE, 19.3, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "cut_peak"
    assert d.peak_c is not None and d.peak_c >= SP


def test_min_off_hold_and_deep_deficit_bypass():
    # legacy relight rule (air only): the forced hot slab would otherwise trigger "rising"
    c = make(cycle_s=CYCLE, min_off_s=3600.0, deep_deficit_c=0.5, relight_peak_check=False)
    c.update(0.0, 19.0, 5.0, SP)
    c.observer.state.x[0] = 26.0
    d = c.update(CYCLE, 19.3, 5.0, SP)
    assert d.reason == "cut_peak"
    # air drops under SP - 0.1 but the cut was 15 min ago: hold
    d = c.update(2 * CYCLE, 19.35, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "min_off_hold"
    # deep deficit (setpoint raised) waives the hold
    d = c.update(3 * CYCLE, 19.35, 5.0, 21.0)
    assert d.on_percent == 1.0 and d.reason == "relight_deficit"


def test_relight_after_min_off():
    c = make(cycle_s=CYCLE, min_off_s=3600.0, relight_peak_check=False)
    c.update(0.0, 19.0, 5.0, SP)
    c.observer.state.x[0] = 26.0
    assert c.update(CYCLE, 19.3, 5.0, SP).reason == "cut_peak"
    d = c.update(CYCLE + 3600.0, 19.39, 5.0, SP)
    assert d.on_percent == 1.0 and d.reason == "relight"
    assert c.pulses_last_24h(CYCLE + 3600.0) == 2


def test_idle_above_relight_threshold():
    c = make()
    d = c.update(0.0, 19.45, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "idle"


def test_hard_cut_overrides_everything():
    c = make(hard_cut_delta_c=0.3)
    c.update(0.0, 19.0, 5.0, SP)
    assert c.state.heating
    # min_on not elapsed, cold slab (no predicted peak) but air above SP + 0.3
    d = c.update(60.0, 19.85, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "hard_cut"


def test_divergence_switches_to_fallback_and_recovers():
    c = make(divergence_err_c=0.5, divergence_hold_s=3600.0, recovery_err_c=0.2, recovery_hold_s=3600.0)
    ts = 0.0
    c.update(ts, 19.0, 5.0, SP)
    # feed measurements that jump 1 degC every cycle relative to the model
    for k in range(1, 6):
        ts = k * CYCLE
        c.observer.state.x[IDX_AIR] -= 1.0  # make the model wrong by 1 degC
        d = c.update(ts, 19.0, 5.0, SP)
    assert d.mode == "fallback"
    assert c.state.fallback_since is not None
    assert d.reason.startswith("fallback")
    # consistent measurements for > 1 h bring predictive back
    for k in range(6, 12):
        ts = k * CYCLE
        x_air = c.observer.x[IDX_AIR]
        d = c.update(ts, x_air, 5.0, SP)
    assert d.mode == "predictive"


def test_state_roundtrip_through_dict():
    c = make()
    c.update(0.0, 19.0, 5.0, SP)
    c.update(CYCLE, 19.1, 5.0, SP, u_applied=1.0)
    saved = c.save_state()
    c2 = make()
    assert c2.load_state(saved)
    assert c2.state == c.state
    assert c2.observer.state == c.observer.state
    assert not c2.load_state(None)
    # a controller without model loading a predictive state ends up in fallback
    c3 = PredictiveCutController(None)
    c3.load_state(saved)
    assert c3.state.mode == "fallback"


def test_u_applied_defaults_to_previous_decision():
    c = make()
    c.update(0.0, 19.0, 5.0, SP)
    x_slab_before = c.observer.x[0]
    c.update(CYCLE, 19.0, 5.0, SP)  # u_applied None -> 1.0 (was heating)
    assert c.observer.x[0] > x_slab_before + 0.2  # slab warmed by 15 min at 1055 W (~0.24 degC)


def test_diagnostics_payload():
    c = make()
    c.update(0.0, 19.0, 5.0, SP)
    diag = c.diagnostics(0.0)
    assert diag["mode"] == "predictive" and diag["heating"] is True
    assert set(["t_slab_est_c", "t_air_est_c", "t_wall_est_c", "innovation_c", "pulses_24h"]) <= set(diag)
    assert diag["pulses_24h"] == 1


def test_config_validation():
    with pytest.raises(ValueError):
        ControllerConfig(cycle_s=0)
    with pytest.raises(ValueError):
        ControllerConfig(observer_gain=1.5)


def _run_plant(c, plant_params, hours, sp=SP, t_ext=5.0, x0=(17.0, 17.0, 15.0)):
    plant = DiscreteModel(plant_params)
    x = list(x0)
    ts, u = 0.0, 0.0
    reasons = []
    for _ in range(int(hours * 4)):
        d = c.update(ts, x[IDX_AIR], t_ext, sp, u_applied=u)
        reasons.append(d.reason)
        u = d.on_percent
        for _ in range(3):
            x = plant.step(x, u, t_ext, 300.0)
        ts += CYCLE
    return reasons


def test_forecast_checks_are_exact_when_plant_matches_model():
    c = make(cycle_s=CYCLE)
    _run_plant(c, PARAMS, 96)
    book = c.cut_forecasts.book
    assert c.cut_forecasts.evaluated() >= 10
    assert set(book.last_errors) <= {"1h", "2h", "4h"}
    # the residual error is the observer's own convergence (slab started 1.5 degC off)
    assert all(abs(v) < 0.03 for v in book.last_errors.values())
    assert all(v["abs_max_c"] is None or v["abs_max_c"] < 0.15 for v in book.summary().values())
    d = c.diagnostics(96 * 3600)
    assert d["forecasts_checked"] == c.cut_forecasts.evaluated()
    f = d["forecasts"]
    assert f["1h"]["evaluated"] >= 10 and f["1h"]["mae_c"] < 0.05 and abs(f["1h"]["bias_c"]) < 0.05
    # with the rising rule the 1 h and 2 h horizons are evaluated at every cut;
    # relights every 3-4 h still cancel most 4 h checks, and that is visible
    assert f["1h"]["cancelled"] == 0 and f["2h"]["cancelled"] == 0
    assert f["4h"]["cancelled"] > f["4h"]["evaluated"]
    assert sum(v["evaluated"] for v in f.values()) == c.cut_forecasts.evaluated()


def test_forecast_checks_reveal_a_wrong_model():
    wrong = FloorModelParams(**{**PARAMS.to_dict(), "C_s": PARAMS.C_s * 1.5, "G_sa": PARAMS.G_sa * 0.6})
    c = PredictiveCutController(wrong, ControllerConfig(cycle_s=CYCLE))
    _run_plant(c, PARAMS, 96)
    assert c.cut_forecasts.evaluated() >= 10
    assert max(v["abs_max_c"] or 0.0 for v in c.forecast_summary().values()) > 0.1


def test_relight_voids_pending_forecasts():
    c = make(cycle_s=CYCLE, min_off_s=0.0, relight_peak_check=False)
    c.update(0.0, 19.0, 5.0, SP)
    c.observer.state.x[0] = 26.0
    d = c.update(CYCLE, 19.3, 5.0, SP)
    assert d.reason == "cut_peak" and len(c.cut_forecasts.pending) == 3
    d = c.update(2 * CYCLE, 19.0, 5.0, SP)  # relight (min_off 0)
    assert d.on_percent == 1.0
    c.observer.state.x[0] = 18.0  # cold slab: keeps heating at the next decision
    d = c.update(3 * CYCLE, 19.1, 5.0, SP)
    assert d.on_percent == 1.0
    assert c.cut_forecasts.pending == [] and c.cut_forecasts.evaluated() == 0
    assert all(v["cancelled"] == 1 and v["evaluated"] == 0 for v in c.forecast_summary().values())


def test_slab_cut_safeguard():
    c = make(cycle_s=CYCLE, slab_cut_c=27.0)
    c.update(0.0, 17.0, 5.0, 25.0)
    assert c.state.heating
    c.observer.state.x[0] = 27.5  # estimated slab too hot although the predicted peak stays below the setpoint
    d = c.update(CYCLE, 17.2, 5.0, 25.0)
    assert d.on_percent == 0.0 and d.reason == "slab_cut"


def test_state_roundtrip_with_forecasts():
    c = make(cycle_s=CYCLE)
    _run_plant(c, PARAMS, 20)
    saved = c.save_state()
    c2 = make(cycle_s=CYCLE)
    assert c2.load_state(saved)
    assert c2.state == c.state


# -- relight conditioned on the predicted free rise ("rising") --------


def _cut_with_hot_slab(c, slab_c=26.0):
    """Start heating, force a hot slab estimate and get a cut at t = CYCLE."""
    c.update(0.0, 19.0, 5.0, SP)
    c.observer.state.x[0] = slab_c
    d = c.update(CYCLE, 19.3, 5.0, SP)
    assert d.reason == "cut_peak"
    return d


def test_rising_defers_relight_while_the_free_rise_still_reaches_the_threshold():
    """Test room, 02/11 09:44: air 19.20 <= SP - 0.1 after the 1 h hold, but the model
    predicted 19.46 without heating. The new rule waits instead of relighting."""
    c = make(cycle_s=CYCLE, min_off_s=3600.0)
    _cut_with_hot_slab(c)
    d = c.update(CYCLE + 3600.0, 19.2, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "rising" and d.peak_c >= SP - 0.1
    assert c.state.rising_since == CYCLE + 3600.0
    assert c.cut_forecasts.pending  # the free-rise forecasts stay scheduled


def test_rising_ends_when_the_prediction_becomes_insufficient():
    """Expert check 1: the wait stops as soon as the predicted peak drops under SP - 0.1."""
    c = make(cycle_s=CYCLE, min_off_s=0.0)
    _cut_with_hot_slab(c)
    assert c.update(2 * CYCLE, 19.3, 5.0, SP).reason == "rising"
    c.observer.state.x[0] = 19.0  # slab now cold: no rise left
    d = c.update(3 * CYCLE, 19.3, 5.0, SP)
    assert d.on_percent == 1.0 and d.reason == "relight" and d.peak_c < SP - 0.1
    assert c.state.rising_since is None


def test_rising_is_bounded_when_the_model_is_too_optimistic():
    """Expert check 2: a model that keeps promising a rise that never comes must
    not cool the room for ever. The wait is capped by rising_max_s (then relight)
    and, independently, a >0.5 degC innovation for 1 h switches to the fallback."""
    c = make(cycle_s=CYCLE, min_off_s=0.0, rising_max_s=2 * 3600.0)
    _cut_with_hot_slab(c)
    ts = 2 * CYCLE
    reasons = []
    for _ in range(12):  # 3 h of idle with the air stuck at 19.3
        c.observer.state.x[0] = 26.0  # the (wrong) model keeps the slab hot
        d = c.update(ts, 19.3, 5.0, SP)
        reasons.append(d.reason)
        ts += CYCLE
    assert reasons[0] == "rising"
    assert "relight" in reasons
    assert ts - c.state.last_off_ts <= 3 * 3600.0 + 2 * CYCLE
    first_relight = reasons.index("relight")
    assert all(r == "rising" for r in reasons[:first_relight])
    assert (first_relight) * CYCLE >= 2 * 3600.0 - CYCLE


def test_deep_deficit_relight_respects_rising():
    """Expert check 3: the deep-deficit bypass does not fire during a free rise that
    the model still predicts to be sufficient; it fires as soon as it is not."""
    c = make(cycle_s=CYCLE, min_off_s=3600.0, deep_deficit_c=0.5)
    _cut_with_hot_slab(c, slab_c=28.0)
    d = c.update(2 * CYCLE, 18.9, 5.0, SP)  # 0.6 under SP, 15 min after the cut
    assert d.on_percent == 0.0 and d.reason == "rising"
    c.observer.state.x[0] = 19.5  # slab cooled: the rise will not reach SP - 0.1
    d = c.update(3 * CYCLE, 18.9, 5.0, SP)
    assert d.on_percent == 1.0 and d.reason == "relight_deficit"


def test_rising_needs_a_real_rise_not_an_air_sitting_on_the_threshold():
    """Test room, 02/11 23:17 and 03/11 04:17: air exactly at SP - 0.1 and falling, the
    predicted peak equal to the current air (no rise left). 0.3.0 waited one cycle
    by equality; a relight is due instead."""
    c = make(cycle_s=CYCLE, min_off_s=3600.0)
    _cut_with_hot_slab(c)
    c.observer.state.x[0] = 19.0  # slab cold: free_rise_peak returns the current air
    d = c.update(CYCLE + 3600.0, SP - 0.1, 5.0, SP)
    assert d.peak_c is not None and d.peak_c - (SP - 0.1) < 0.02
    assert d.reason == "relight" and d.on_percent == 1.0
    assert c.state.rising_since is None


def test_rising_rule_can_be_disabled():
    c = make(cycle_s=CYCLE, min_off_s=3600.0, relight_peak_check=False)
    _cut_with_hot_slab(c)
    d = c.update(CYCLE + 3600.0, 19.2, 5.0, SP)
    assert d.reason == "relight" and c.state.rising_since is None


def test_rising_rule_reduces_pulses_and_keeps_forecasts_on_the_plant():
    """Closed loop on the model itself: compared with the air-only rule, the rising
    rule gives fewer pulses, no larger deviation, and evaluates the 2 h forecasts."""
    legacy = make(cycle_s=CYCLE, relight_peak_check=False)
    new = make(cycle_s=CYCLE)
    _run_plant(legacy, PARAMS, 96)
    _run_plant(new, PARAMS, 96)
    assert new.pulses_last_24h(96 * 3600) <= legacy.pulses_last_24h(96 * 3600)
    assert new.forecast_summary()["2h"]["evaluated"] > legacy.forecast_summary()["2h"]["evaluated"]


def test_observer_bookkeeping_in_diagnostics_and_state():
    c = make(cycle_s=CYCLE)
    c.update(0.0, 19.0, 5.0, SP)
    c.update(CYCLE, 19.2, 5.0, SP)
    c.update(2 * CYCLE, 19.1, 5.0, SP)
    d = c.diagnostics(2 * CYCLE)
    ob = c.observer.state
    assert d["corrections"] == ob.corrections == 2
    assert d["innovation_sum_c"] == pytest.approx(ob.innovation_sum, abs=1e-3)
    e = d["correction_energy_kwh"]
    assert set(e) == {"slab", "air", "wall"}
    # per-node energy of the corrections: gain x C x sum(innovation) for the hidden states
    assert e["wall"] == pytest.approx(0.15 * PARAMS.C_w * ob.innovation_sum / 3600.0, abs=2e-3)
    assert e["air"] == pytest.approx(PARAMS.C_a * ob.innovation_sum / 3600.0, abs=2e-3)
    c2 = make(cycle_s=CYCLE)
    assert c2.load_state(c.save_state())
    assert c2.observer.state.correction_energy_kwh == ob.correction_energy_kwh
    assert c2.observer.state.innovation_sum == ob.innovation_sum
    assert c2.state.rising_since == c.state.rising_since


# -- next event (display only) ----------------------------------------

def _pwm_loop(c, x, hours, t_ext=5.0, sp=SP):
    """Closed loop with a PWM plant equal to the model (on for frac*cycle, then off).
    Yields (ts, decision, previous u, controller state) at each cycle."""
    plant = DiscreteModel(PARAMS)
    ts, u = 0.0, 0.0
    for _ in range(int(hours * 3600 / CYCLE)):
        d = c.update(ts, x[IDX_AIR], t_ext, sp, u_applied=u)
        yield ts, d, u, c.state
        u = d.on_percent
        on = u * CYCLE
        if on > 0:
            x = plant.step(x, 1.0, t_ext, on)
        if on < CYCLE:
            x = plant.step(x, 0.0, t_ext, CYCLE - on)
        ts += CYCLE


def _exact_start(t_air=17.0):
    """Plant state equal to the observer's initial guess: the forecasts then
    only carry the PWM-vs-mean-power approximation of the observer input."""
    from floorpredict.observer import INIT_SLAB_OFFSET, INIT_WALL_OFFSET
    return [t_air + INIT_SLAB_OFFSET, t_air, t_air + INIT_WALL_OFFSET]


def test_next_event_forecasts_the_cut_and_the_relight():
    c = make(cycle_s=CYCLE)
    cut_fc = relight_fc = None
    cut_errors, relight_errors, kinds = [], [], set()
    for ts, d, u, st in _pwm_loop(c, _exact_start(), 30):
        kinds.add(st.next_event["kind"])
        if d.on_percent > 0 and u == 0.0 and relight_fc is not None:
            relight_errors.append(ts - relight_fc)
        if d.on_percent < 1.0 and u == 1.0 and cut_fc is not None:
            cut_errors.append(ts + d.on_percent * CYCLE - cut_fc)
        if d.on_percent == 1.0 and u == 0.0:
            assert st.next_event["kind"] == "cut" and st.next_event["temp_c"] == pytest.approx(SP)
            cut_fc = st.next_event["at_ts"]
        if d.on_percent == 0.0 and u > 0.0:
            assert st.next_event["kind"] in ("peak", "relight")
            relight_fc = st.relight_forecast["at_ts"]
    assert {"cut", "peak", "relight"} <= kinds
    assert len(cut_errors) >= 4 and len(relight_errors) >= 4
    # the cut is forecast at the relight within 10 min (several hours ahead)
    assert max(abs(e) for e in cut_errors) < 600.0
    # the relight fires at the first decision after the forecast crossing: within one cycle late
    assert all(-300.0 < e < CYCLE + 300.0 for e in relight_errors)


def test_next_event_partial_cycle_and_peak():
    c = make(cycle_s=CYCLE)
    seen_partial = seen_peak = False
    for ts, d, _u, st in _pwm_loop(c, _exact_start(), 10):
        if d.reason == "cut_partial":
            assert st.next_event["kind"] == "cut"
            assert st.next_event["at_ts"] == pytest.approx(ts + d.on_percent * CYCLE)
            seen_partial = True
        if st.next_event["kind"] == "peak":
            assert st.next_event["temp_c"] == pytest.approx(d.peak_c)
            assert st.next_event["at_ts"] == pytest.approx(ts + d.peak_in_s)
            assert st.relight_forecast is not None
            seen_peak = True
    assert seen_partial and seen_peak


def test_next_event_in_diagnostics_and_fallback():
    c = make(cycle_s=CYCLE)
    c.update(1_000_000.0, 19.0, 5.0, SP)
    diag = c.diagnostics(1_000_000.0 + 60.0)
    ev = diag["next_event"]
    assert ev["kind"] == "cut" and ev["temp_c"] == SP
    assert ev["at_iso"].endswith("+00:00")
    assert ev["in_min"] == pytest.approx((c.state.next_event["at_ts"] - 1_000_060.0) / 60.0, abs=0.06)
    assert diag["last_on_iso"] == "1970-01-12T13:46:40+00:00"
    assert diag["last_off_iso"] is None and diag["rising_since_iso"] is None
    assert diag["peak_target_c"] == SP
    assert diag["peak_margin_c"] == pytest.approx(diag["predicted_peak_c"] - SP, abs=1e-3)
    assert diag["relight_forecast"] is None
    # no model: no forecast
    f = PredictiveCutController(None)
    f.update(0.0, 19.0, 5.0, SP)
    assert f.diagnostics(0.0)["next_event"] == {"kind": None, "at_iso": None, "in_min": None, "temp_c": None}


def test_relight_forecast_beyond_horizon_and_min_off():
    c = make(cycle_s=CYCLE, relight_horizon_s=3600.0)
    c.update(0.0, 20.5, 5.0, SP)  # far above: idle, decay to 19.4 takes more than 1 h
    assert c.state.next_event["kind"] in ("relight", "peak")
    assert c.state.relight_forecast["at_ts"] is None
    c = make(cycle_s=CYCLE, min_off_s=4 * 3600.0)
    c.state.last_off_ts = 0.0
    c.update(60.0, 19.45, 5.0, SP)
    assert c.state.relight_forecast["at_ts"] >= 4 * 3600.0


def test_next_event_survives_the_state_roundtrip():
    c = make(cycle_s=CYCLE)
    c.update(0.0, 19.0, 5.0, SP)
    c2 = make(cycle_s=CYCLE)
    assert c2.load_state(c.save_state())
    assert c2.state.next_event == c.state.next_event
    assert c2.state.last_target_c == SP
    bad = c.save_state()
    bad["controller"]["next_event"] = "garbage"
    assert c2.load_state(bad) and c2.state.next_event is None


# -- cut dated at the end of a partial last cycle ---------------------

def _after_partial(c, frac=0.4, t0=0.0, on_since=-7200.0):
    """Controller state as left by a partial last cycle decided at t0."""
    st = c.state
    c.update(t0 - CYCLE, 19.0, 5.0, SP)  # initialise the observer
    st.heating, st.on_percent, st.last_on_ts = True, frac, on_since
    st.planned_off_ts = t0 + frac * CYCLE
    st.last_reason = "cut_partial"
    return t0 + frac * CYCLE


def test_cut_after_a_partial_cycle_is_dated_at_the_relay_opening():
    c = make(cycle_s=CYCLE)
    off = _after_partial(c)
    d = c.update(CYCLE, 19.3, 5.0, SP)
    assert d.on_percent == 0.0 and d.reason == "cut_peak"
    assert c.state.last_off_ts == pytest.approx(off)
    assert c.state.planned_off_ts is None
    assert c.diagnostics(CYCLE)["last_off_iso"] == "1970-01-01T00:06:00+00:00"
    # the free-rise forecasts still count from the decision (checks on the decision grid)
    assert [p[5] for p in c.cut_forecasts.pending] == [CYCLE + 3600.0, CYCLE + 7200.0, CYCLE + 14400.0]


def test_min_off_counts_from_the_relay_opening():
    c = make(cycle_s=CYCLE, relight_peak_check=False)
    off = _after_partial(c)
    c.update(CYCLE, 19.45, 5.0, SP)  # records the cut
    assert c.update(off + 3600.0 - 60.0, 19.3, 5.0, SP).reason == "min_off_hold"
    d = c.update(off + 3600.0 + 1.0, 19.3, 5.0, SP)
    assert d.reason == "relight"  # 0.3.2 counted from the decision: min_off_hold until CYCLE + 3600


def test_full_cycle_cut_and_early_cut_keep_the_decision_time():
    # a cut after full-power cycles: the relay opens at the decision
    c = make(cycle_s=CYCLE)
    c.update(0.0, 19.0, 5.0, SP)
    assert c.state.heating and c.state.planned_off_ts is None
    c.update(CYCLE, 19.9, 5.0, SP)  # hard cut
    assert c.state.last_off_ts == CYCLE
    # a decision that cuts before the planned end of a partial cycle (hard cut mid-cycle)
    c = make(cycle_s=CYCLE)
    off = _after_partial(c, frac=0.8)
    c.update(300.0, 19.9, 5.0, SP)
    assert c.state.last_off_ts == 300.0 < off
    # never before the start of the pulse
    c = make(cycle_s=CYCLE)
    _after_partial(c, frac=0.1, on_since=50.0)
    c.state.planned_off_ts = 10.0
    c.update(CYCLE, 19.9, 5.0, SP)
    assert c.state.last_off_ts == 50.0


def test_planned_off_survives_the_state_roundtrip():
    """HA restart between the partial cycle and the cut (seen in use)."""
    c = make(cycle_s=CYCLE)
    off = _after_partial(c)
    c2 = make(cycle_s=CYCLE)
    assert c2.load_state(c.save_state())
    assert c2.state.planned_off_ts == pytest.approx(off)
    c2.update(CYCLE + 60.0, 19.3, 5.0, SP)
    assert c2.state.last_off_ts == pytest.approx(off)
    # a 0.3.2 state has no planned_off_ts: the cut keeps the decision time
    saved = c.save_state()
    del saved["controller"]["planned_off_ts"]
    c3 = make(cycle_s=CYCLE)
    assert c3.load_state(saved) and c3.state.planned_off_ts is None
