"""FloorPredict against the real Versatile Thermostat (10.6.6 and vtherm_api 0.14.1 by default).

Each scenario runs the configuration of a real room (``harness.py``) on the real VTherm
thermostat, cycle scheduler, safety and central power managers, with a switch entity as relay
and Home Assistant started as in production. Only the clocks are simulated (freezegun, with the
processing delay of a cycle start) and the thermal state of the observer is set where a scenario
needs a given decision.

Contract points: the deferral timer of point 1, the fractional cycles, the
imposed stops (thermostat OFF, load shedding) with the bounded resume of point 6, the stale
sensor window between the freshness limit of FloorPredict (90 min) and the safety delay of VTherm
(180 min), and the VTherm safety mode with its imposed power.

The defect of a relay left closed after a 0 % demand is corrected in VTherm since 10.6.5: the
native scenario checks that no FloorPredict correction is needed, and the tests of FloorPredict's guard
inject the old failure.
"""
from contextlib import nullcontext
from unittest.mock import PropertyMock, patch

import pytest
from homeassistant.components.climate import HVACMode

from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm
from custom_components.vtherm_floorpredict.floorpredict.observer import STALE_SENSOR_S

from .harness import CENTRAL, build_house, restart_vtherm

CYCLE = 1800.0
SAFETY_DELAY_S = CENTRAL["safety_delay_min"] * 60.0
SAFETY_ON = CENTRAL["safety_default_on_percent"]
WARM_SLAB = [19.6, 18.85, 16.5]       # one more full cycle would overshoot: partial last cycle


async def _pulse(hass, freezer, **kwargs):
    h = await build_house(hass, freezer, **kwargs)
    if kwargs.get("relay_confirm_s"):
        await h.advance(kwargs["relay_confirm_s"] + 0.5, step=0.5)    # the relay reports ON
    t0 = h.algo.controller.state.last_on_ts
    assert h.relay.is_on and h.algo.on_percent == 1.0 and t0 is not None
    return h, t0


async def test_floorpredict_is_bound_to_the_real_vtherm(hass, freezer):
    h, t0 = await _pulse(hass, freezer)
    v = h.vtherm
    assert v.proportional_function == "floorpredict" and isinstance(h.algo, FloorPredictAlgorithm)
    # one decision for the two calls VTherm makes on the setpoint change
    assert h.algo._last_decision.reason == "relight" and v.on_percent == 1.0
    assert [d[1] for d in h.decisions if d[0] >= t0] == ["relight"]
    # the handler is bound to the real scheduler through the command receipts
    assert h.handler._receipt_remove is not None
    await h.advance(60.0, step=10.0)
    assert h.algo.trace.mean(t0 + 1.0, h.now) == pytest.approx(1.0)


# -- point 1: deadline, deferral timer, fractional cycle ---------------------------------------

async def _deferred_partial(h, t0, timer_delay_s=0.0):
    """Warm slab; a sensor publication 0.5 s before the end of the minimum on time. Returns the
    deferred decision (ts, reason, fraction, setpoint)."""
    deadline = t0 + CYCLE
    h.algo.controller.observer.state.x = list(WARM_SLAB)
    await h.advance(deadline - 30.0 - h.now, step=30.0)
    await h.advance(deadline - 0.5 - h.now, step=0.5)
    n0 = len(h.decisions)
    h.set_room(18.9)
    await h.settle()
    assert len(h.decisions) == n0, h.decisions[n0:]
    assert h.algo.next_decision_ts == pytest.approx(deadline, abs=1e-6)
    assert h.handler._deferred_remove is not None
    await h.advance(1.0, step=0.01)
    if timer_delay_s:
        await h.advance(timer_delay_s, step=0.01)
    new = h.decisions[n0:]
    assert len(new) == 1, new
    # deferral consumed; the timer now waits for the end of the partial cycle
    assert h.algo.next_decision_ts is None
    assert h.handler._deferred_ts == h.algo.partial_end_call_ts == pytest.approx(new[0][0] + CYCLE - LEAD)
    return new[0]


@pytest.mark.parametrize("phase_s,latency_s,trigger", [
    (0.0, 0.0, "periodic"),       # no processing delay: the 120 s recalculation falls on the deadline
    (0.0, 0.005, "timer"),        # production: the periodic call comes a few ms before, deferred
    (1000.0, 0.005, "timer"),     # pulse off the phase of the periodic calls
])
async def test_deferred_decision_and_partial_cycle(hass, freezer, phase_s, latency_s, trigger):
    """A decision less than 1 s before the end of the minimum on time is deferred to that end; the
    decision there is the partial last cycle, applied once by the real scheduler."""
    h, t0 = await _pulse(hass, freezer, phase_s=phase_s, latency_s=latency_s)
    deadline = t0 + CYCLE
    decided_at, reason, frac, _sp = await _deferred_partial(h, t0)
    assert reason == "cut_partial" and 0.0 < frac < 1.0
    expected = deadline if trigger == "periodic" else deadline + 0.05
    assert decided_at == pytest.approx(expected, abs=0.011)
    # the relay stays closed through the decision and opens at the end of the fraction (VTherm
    # truncates the on time to the second), until the end of the partial cycle
    end = decided_at + CYCLE
    planned = h.algo.controller.state.planned_off_ts
    assert planned == pytest.approx(decided_at + frac * CYCLE, abs=1e-3)
    await h.advance(end - 5.0 - h.now, step=1.0)
    assert [on for _ts, on in h.relay.changes] == [True, False], h.relay.changes
    opened = h.relay.changes[1][0]
    assert opened == pytest.approx(planned, abs=1.5)
    # applied power from the real receipts: one full cycle, then the fraction
    assert h.algo.trace.mean(t0 + 1.0, deadline - 1.0) == pytest.approx(1.0)
    assert h.algo.trace.mean(decided_at, end - 5.0) == pytest.approx(frac * CYCLE / (CYCLE - 5.0), abs=2.0 / CYCLE)


@pytest.mark.parametrize("phase_s", [0.0])
async def test_in_phase_partial_pulse_is_not_repeated(hass, freezer, phase_s):
    """In phase (pulse started by a periodic call), the decision at the end of the partial cycle
    precedes the automatic restart of the scheduler: the cut is recorded, no new pulse."""
    h, t0 = await _pulse(hass, freezer, phase_s=phase_s)
    decided_at, _reason, _frac, _sp = await _deferred_partial(h, t0)
    await h.advance(decided_at + CYCLE + 60.0 - h.now, step=5.0)
    assert [on for _ts, on in h.relay.changes] == [True, False], h.relay.changes
    assert not h.algo.controller.state.heating
    assert len(h.algo.controller.cut_forecasts.pending) == 3


# after a partial cycle the handler calls the algorithm 0.5 s before its end,
# so the cut is decided before the automatic restart of the scheduler, in phase or not
async def test_off_phase_partial_pulse_is_not_repeated(hass, freezer):
    h, t0 = await _pulse(hass, freezer, phase_s=1000.0)
    decided_at, _reason, _frac, _sp = await _deferred_partial(h, t0)
    await h.advance(decided_at + CYCLE + 150.0 - h.now, step=5.0)
    assert [on for _ts, on in h.relay.changes] == [True, False], h.relay.changes


# a decision taken while min_on runs (the cycle-long periodic call of VTherm,
# from half a cycle after the last decision, after a pulse started off its phase) is re-evaluated at
# the end of min_on by the handler's one-shot timer, not one cycle later
@pytest.mark.parametrize("phase_s", [37.0, 600.0])
async def test_off_phase_pulse_is_reevaluated_at_the_end_of_min_on(hass, freezer, phase_s):
    h, t0 = await _pulse(hass, freezer, phase_s=phase_s)
    h.algo.controller.observer.state.x = list(WARM_SLAB)
    await h.advance(t0 + CYCLE + 5.0 - h.now, step=1.0)
    # as with a pulse in phase: the final fraction is decided at the end of the minimum on time
    cut = next(d for d in h.decisions if d[1] in ("cut_partial", "cut_peak"))
    assert cut[0] == pytest.approx(t0 + CYCLE + 0.05, abs=0.1), h.decisions
    # the pulse is the one of a pulse in phase: one full cycle and the final fraction
    await h.advance(t0 + 2 * CYCLE + 120.0 - h.now, step=5.0)
    on_s = sum(b - a for a, b in h.relay.on_intervals(h.now))
    assert on_s == pytest.approx(CYCLE + cut[2] * CYCLE, abs=6.0), (on_s, h.relay.changes)


# -- late callbacks of the Home Assistant loop ---------

LEAD = 10.0        # PARTIAL_END_LEAD_S


@pytest.mark.parametrize("delay_s", [0.0, 5.0, LEAD - 0.5])
async def test_late_partial_end_call_within_its_lead(hass, freezer, delay_s):
    """Off phase, the call that ends a partial cycle fires late but within its 10 s lead: the cut
    still precedes the automatic restart, the partial pulse is not repeated."""
    h, t0 = await _pulse(hass, freezer, phase_s=1000.0, timer_delay_s=delay_s)
    decided_at, _reason, frac, _sp = await _deferred_partial(h, t0, timer_delay_s=delay_s)
    await h.advance(decided_at + CYCLE - LEAD - 1.0 - h.now, step=5.0)
    await h.advance(LEAD + 1.0 + 5.0, step=0.05)
    await h.advance(150.0, step=5.0)
    assert [on for _ts, on in h.relay.changes] == [True, False], h.relay.changes
    cut = next(d for d in h.decisions if d[0] > decided_at and d[1] == "cut_peak")
    assert cut[0] == pytest.approx(decided_at + CYCLE - LEAD + 0.05 + delay_s, abs=0.06)


@pytest.mark.parametrize("delay_s", [LEAD + 2.0, 30.0])
async def test_late_partial_end_call_beyond_its_lead(hass, freezer, delay_s):
    """The lead is consumed: VTherm repeats the partial cycle at its end (relay closed again) and
    the late cut opens the relay a few seconds later. The repetition is bounded by the excess
    delay and recorded in the applied power (receipts)."""
    h, t0 = await _pulse(hass, freezer, phase_s=1000.0, timer_delay_s=delay_s)
    decided_at, _reason, frac, _sp = await _deferred_partial(h, t0, timer_delay_s=delay_s)
    end = decided_at + CYCLE
    await h.advance(end - 5.0 - h.now, step=5.0)
    await h.advance(delay_s + 5.0, step=0.05)
    await h.advance(120.0, step=5.0)
    ons = [ts for ts, on in h.relay.changes if on]
    offs = [ts for ts, on in h.relay.changes if not on]
    assert len(ons) == 2 and len(offs) == 2, h.relay.changes
    repeated = offs[1] - ons[1]
    assert ons[1] == pytest.approx(end, abs=1.0)
    assert repeated <= delay_s - LEAD + 1.0, (repeated, h.relay.changes)
    # FloorPredict knows: the receipts of the repetition are in the applied power
    assert h.algo.trace.mean(ons[1], offs[1]) == pytest.approx(frac, abs=0.02) or h.algo.trace.mean(ons[1], offs[1]) > 0.0


@pytest.mark.parametrize("delay_s", [0.0, 2.0, 5.0])
async def test_late_call_with_a_fraction_close_to_100_percent(hass, freezer, delay_s):
    """With a final fraction of 99.8 % the call waits for the
    end of the heated fraction + 1 s, so its effective lead is 2.6 s, not 10 s. Within that lead a
    late callback still cuts before the automatic restart; beyond it the repetition lasts the
    excess delay."""
    h, t0 = await _pulse(hass, freezer, phase_s=1000.0, timer_delay_s=delay_s)
    h.algo.controller.observer.state.x = list(WARM_SLAB)
    h.algo.controller._final_pulse_fraction = lambda t_ext, target: 0.998
    await h.advance(t0 + CYCLE - 1.0 - h.now, step=5.0)
    await h.advance(2.0 + delay_s, step=0.01)
    partial = next(d for d in h.decisions if d[1] == "cut_partial")
    assert partial[2] == pytest.approx(0.998)
    lead = h.algo.partial_end_lead_s
    assert lead == pytest.approx(0.002 * CYCLE - 1.0, abs=1e-6)       # 2.6 s
    end = partial[0] + CYCLE
    await h.advance(end - 5.0 - h.now, step=5.0)
    await h.advance(delay_s + 6.0, step=0.01)
    await h.advance(120.0, step=5.0)
    ons = [ts for ts, on in h.relay.changes if on]
    offs = [ts for ts, on in h.relay.changes if not on]
    if delay_s + 0.05 < lead:
        assert len(ons) == 1 and len(offs) == 1, h.relay.changes        # no repetition
    else:
        assert len(ons) == 2, h.relay.changes                            # repeated, then cut
        repeated = offs[-1] - ons[-1]
        assert repeated <= delay_s - lead + 0.1, (repeated, h.relay.changes)


async def test_late_deferred_decision(hass, freezer):
    """Off phase, the deferred decision fires 5 s late: VTherm repeats the full cycle at
    the deadline (relay kept closed), then the late partial decision restarts the cycle with the
    fraction: 5 s more at full power, the relay never opens in between."""
    h, t0 = await _pulse(hass, freezer, phase_s=1000.0, timer_delay_s=5.0)
    decided_at, reason, frac, _sp = await _deferred_partial(h, t0, timer_delay_s=5.0)
    assert reason == "cut_partial"
    assert decided_at == pytest.approx(t0 + CYCLE + 0.05 + 5.0, abs=0.02)
    await h.advance(decided_at + frac * CYCLE + 10.0 - h.now, step=1.0)
    assert [on for _ts, on in h.relay.changes] == [True, False], h.relay.changes
    assert h.relay.changes[1][0] == pytest.approx(decided_at + frac * CYCLE, abs=1.5)


# -- interruptions: thermostat OFF and load shedding ---------------------------------------------

@pytest.mark.parametrize("off_s,resumed", [(600.0, True), (2400.0, False)])
async def test_thermostat_off_during_a_pulse(hass, freezer, off_s, resumed):
    h, t0 = await _pulse(hass, freezer, room=18.85)
    await h.advance(600.0, step=10.0)
    stop = h.now
    await h.vtherm.async_set_hvac_mode(HVACMode.OFF)
    await h.settle()
    # the relay opens at once; FloorPredict dates the imposed stop and keeps its context
    assert not h.relay.is_on
    st = h.algo.controller.state
    assert st.off_imposed and st.imposed_ctx["off_ts"] == pytest.approx(stop, abs=0.1)
    assert st.last_off_ts == pytest.approx(stop, abs=0.1)
    await h.advance(off_s, step=10.0)
    assert not h.relay.is_on and h.algo.trace.mean(stop + 1.0, h.now) == pytest.approx(0.0)
    h.set_room(18.85)                      # fresh reading at the return
    back = h.now
    await h.vtherm.async_set_hvac_mode(HVACMode.HEAT)
    await h.settle()
    assert h.vtherm.target_temperature == 19.0
    first = h.decisions_since(back)[0]
    if resumed:
        # shorter than one cycle, same setpoint and settings: the end-of-heating rule decides
        assert first[1] in ("resume", "resume_partial", "resume_not_needed"), h.decisions_since(back)
    else:
        # longer than one cycle: the normal relight path
        assert not first[1].startswith("resume"), h.decisions_since(back)
    # the inactive period is excluded from the learning buffer
    assert any(kind == "off" and a <= stop + 1.0 and b >= stop + off_s - 1.0
               for a, b, kind in h.algo.manager.learner.buffer.excl), h.algo.manager.learner.buffer.excl


async def test_load_shedding_during_a_pulse(hass, freezer):
    h, t0 = await _pulse(hass, freezer, room=18.85)
    await h.advance(600.0, step=10.0)
    h.set_house_power(12600.0)          # above the 12 000 VA subscribed
    await h.settle()
    await h.advance(30.0, step=1.0)
    assert h.vtherm.is_overpowering_detected and not h.relay.is_on
    st = h.algo.controller.state
    assert st.off_imposed and st.imposed_ctx is not None
    assert t0 + 600.0 <= st.imposed_ctx["off_ts"] <= t0 + 631.0
    await h.advance(300.0, step=10.0)
    assert h.algo.manager.inactive_kind == "shedding"
    h.set_house_power(1500.0)
    back = h.now
    await h.settle()
    await h.advance(30.0, step=1.0)
    assert not h.vtherm.is_overpowering_detected
    assert h.decisions_since(back)[0][1] in ("resume", "resume_partial", "resume_not_needed")
    assert any(kind == "shedding" for _a, _b, kind in h.algo.manager.learner.buffer.excl)


# VTherm calls the algorithm twice on every state change (recalculate(),
# then async_control_heating(force=True)); the second call, same instant and inputs, keeps the
# first decision instead of cutting the partial pulse that has just started
@pytest.mark.parametrize("stop", ["off", "shedding"])
async def test_resumed_partial_pulse_is_applied(hass, freezer, stop):
    h, t0 = await _pulse(hass, freezer, room=18.85)
    await h.advance(600.0, step=10.0)
    if stop == "off":
        await h.vtherm.async_set_hvac_mode(HVACMode.OFF)
    else:
        h.set_house_power(12600.0)
    await h.settle()
    await h.advance(600.0, step=10.0)
    h.set_room(18.85)
    back = h.now
    if stop == "off":
        await h.vtherm.async_set_hvac_mode(HVACMode.HEAT)
    else:
        h.set_house_power(1500.0)
    await h.settle()
    await h.advance(30.0, step=1.0)
    assert h.decisions_since(back)[0][1] == "resume_partial"     # this house resumes partially
    assert h.relay.is_on and h.algo.on_percent > 0.0, h.decisions_since(back)


async def test_resumed_partial_pulse_with_a_sensor_event_not_yet_taken_by_vtherm(hass, freezer):
    """The sensor reports (same value) and the thermostat goes back to heat before
    VTherm has taken the event; Home Assistant 2026.2 delivered every state event one loop
    iteration later, here VTherm's listener is delayed the same way. The entity already holds the
    new date: VTherm's direct call and the handler's call must read it alike, otherwise the second
    one is a new evaluation and cuts the partial pulse that has just started."""
    import asyncio

    from custom_components.versatile_thermostat.base_thermostat import BaseThermostat

    h, _t0 = await _pulse(hass, freezer, room=18.85)
    await h.advance(600.0, step=10.0)
    await h.vtherm.async_set_hvac_mode(HVACMode.OFF)
    await h.settle()
    await h.advance(600.0, step=10.0)
    update_temp = BaseThermostat._async_update_temp      # where VTherm's listener takes the reading
    taken = []

    async def late(self, state):
        await asyncio.sleep(0)
        taken.append(h.now)
        return await update_temp(self, state)

    with patch.object(BaseThermostat, "_async_update_temp", late):
        h.set_room(18.85)
        back = h.now
        before = h.vtherm.last_temperature_measure
        await h.vtherm.async_set_hvac_mode(HVACMode.HEAT)
        assert not taken and h.vtherm.last_temperature_measure == before   # VTherm has not taken it yet
        await h.settle()
    assert taken
    await h.advance(30.0, step=1.0)
    assert [d[1] for d in h.decisions_since(back)] == ["resume_partial"], h.decisions_since(back)
    assert h.relay.is_on and h.algo.on_percent > 0.0


# -- stale sensor and VTherm safety ----------------------------------------------------------------

async def _silent_room(h, minutes: int):
    """The room sensor stops publishing; the outdoor sensor keeps publishing every 10 min."""
    states = []
    for _ in range(minutes // 10):
        await h.advance(600.0, step=10.0)
        h.set_outdoor(8.0)
        await h.settle()
        states.append((h.now, h.vtherm.safety_manager.is_safety_detected, h.algo.diagnostics()))
    return states


async def test_stale_window_between_90_and_180_min(hass, freezer):
    """Between FloorPredict's freshness limit (90 min) and VTherm's safety delay (180 min, then the
    dead-sensor policy, see below): no fallback, no VTherm safety, the command on the model alone,
    the window excluded from the learning."""
    h, t0 = await _pulse(hass, freezer, room=18.0)
    last_reading = h.now
    states = await _silent_room(h, 170)
    for ts, safety, diag in states:
        age = ts - last_reading
        # no fallback on a stale sensor (one reading never proves a divergence) and no VTherm
        # safety before its own delay: the command runs on the model alone
        assert diag["mode"] == "predictive" and diag["fallback_reason"] is None
        assert diag["sensor_stale"] is (age > STALE_SENSOR_S)
        assert not diag["sensor_dead"] and not safety
    # the window past the freshness limit is excluded from the learning
    # (from the last event before the staleness was seen, at most 90 min after the reading)
    excl = [(a, b) for a, b, kind in h.algo.manager.learner.buffer.excl if kind == "stale"]
    assert excl and last_reading < excl[0][0] <= last_reading + STALE_SENSOR_S + 1.0
    # recorded up to the last event, extended at the next one
    assert excl[-1][1] >= h.decisions[-1][0] - 1.0
    # meanwhile FloorPredict cut on its own prediction (148 min in this house)
    assert not h.relay.is_on and h.algo.calculated_on_percent < CENTRAL["safety_min_on_percent"]


async def _silent_outdoor(h, minutes: int, room: float):
    """The outdoor sensor stops publishing; the room sensor keeps publishing every 10 min."""
    states = []
    for _ in range(minutes // 10):
        await h.advance(600.0, step=10.0)
        h.set_room(room)
        await h.settle()
        states.append((h.now, h.vtherm.safety_manager.is_safety_detected, h.algo.diagnostics()))
    return states


def _duty(h, a, b):
    return sum(max(0.0, min(e, b) - max(s0, a)) for s0, e in h.relay.on_intervals(b)) / (b - a)


async def test_dead_indoor_sensor_policy(hass, freezer):
    """dead indoor sensor: beyond VTherm's safety delay (180 min) FloorPredict stops deciding on its
    model and commands the safety power itself (10 %); its demand stays under
    safety_min_on_percent, so the VTherm safety never toggles; the learning excludes the period;
    the first new reading brings back the normal decisions."""
    from unittest.mock import patch

    from custom_components.vtherm_floorpredict.messages import TEXTS
    DEGRADED_TITLE, DEGRADED_END_TITLE = TEXTS["en"]["degraded_title"], TEXTS["en"]["degraded_end_title"]

    h, t0 = await _pulse(hass, freezer, room=18.0)
    last_reading = h.now
    notify = patch("custom_components.vtherm_floorpredict.handler.persistent_notification.async_create").start()
    states = await _silent_room(h, 600)
    # alert: one persistent notification at the start of the degraded mode, none repeated
    assert [c[1]["title"] for c in notify.call_args_list] == [DEGRADED_TITLE], notify.call_args_list
    assert not any(safety for _ts, safety, _d in states)                 # no VTherm safety, no toggling
    dead = [ts for ts, _s, d in states if d["sensor_dead"]]
    assert dead and SAFETY_DELAY_S < dead[0] - last_reading <= SAFETY_DELAY_S + 600.0 + 1.0
    assert h.algo.dead_sensor_after_s == SAFETY_DELAY_S and h.algo.dead_sensor_power == SAFETY_ON
    # no decision on the model while the sensor is dead, the safety power on the relay
    assert not [d for d in h.decisions if d[0] > dead[0]], h.decisions
    assert _duty(h, dead[0] + CYCLE, h.now) == pytest.approx(SAFETY_ON, abs=0.01)
    assert h.algo.trace.mean(dead[0] + CYCLE, h.now) == pytest.approx(SAFETY_ON, abs=0.01)
    assert any(kind == "sensor_dead" for _a, _b, kind in h.algo.manager.learner.buffer.excl)
    # the sensor comes back: normal decision (relight path, not a resume), policy ended
    back = h.now
    h.set_room(18.0)
    await h.settle()
    await h.advance(5.0, step=1.0)
    assert not h.algo.diagnostics()["sensor_dead"]
    first = h.decisions_since(back)[0]
    assert not first[1].startswith("resume") and first[1] in ("relight", "relight_deficit", "heating"), first
    assert h.relay.is_on
    # the same notification updated with the end of the degraded mode
    assert [c[1]["title"] for c in notify.call_args_list] == [DEGRADED_TITLE, DEGRADED_END_TITLE]
    assert len({c[1]["notification_id"] for c in notify.call_args_list}) == 1
    patch.stopall()


async def test_vtherm_safety_on_the_outdoor_sensor_is_held(hass, freezer):
    """VTherm safety (outdoor sensor too old, room sensor fresh): FloorPredict takes no decision on
    the 7 degC technical setpoint of the 'safety' preset, VTherm holds its 10 % without toggling,
    FloorPredict records it as applied; the outdoor sensor back ends the safety and the decisions."""
    h, t0 = await _pulse(hass, freezer, room=18.0)
    states = await _silent_outdoor(h, 300, room=18.0)
    on = [ts for ts, safety, _d in states if safety]
    assert on, "the VTherm safety never started"
    toggles = sum(1 for a, b in zip(states, states[1:]) if a[1] != b[1])
    assert toggles == 1, toggles                                           # entered once, held
    start = on[0]
    assert all(d["vtherm_safety_hold"] for ts, safety, d in states if safety)
    assert not [d for d in h.decisions if d[0] > start + 1.0 and d[3] == 7.0], "decided on the safety preset"
    assert _duty(h, start + CYCLE, h.now) == pytest.approx(SAFETY_ON, abs=0.01)
    assert h.algo.trace.mean(start + CYCLE, h.now) == pytest.approx(SAFETY_ON, abs=0.01)
    # outdoor sensor back: end of the safety, decisions on the real setpoint again
    back = h.now
    h.set_outdoor(8.0)
    await h.settle()
    await h.advance(1200.0, step=10.0)
    assert not h.vtherm.safety_manager.is_safety_detected
    assert h.vtherm.target_temperature == 19.0
    assert any(d[3] == 19.0 for d in h.decisions_since(back)), h.decisions_since(back)


async def test_safety_during_an_off_phase_partial_pulse(hass, freezer):
    """VTherm's safety starts (outdoor sensor too old) while an off-phase partial pulse runs,
    the end-of-partial call due during the safety. No call is re-armed in a loop; VTherm holds its
    10 %; once the outdoor sensor is back, the decisions resume (setpoint 19 degC)."""
    from datetime import timedelta

    h, t0 = await _pulse(hass, freezer, phase_s=1000.0, room=18.85)
    h.algo.controller.observer.state.x = [19.4, 18.85, 16.5]      # final fraction about 58 %
    await h.advance(t0 + CYCLE + 1.0 - h.now, step=5.0)
    partial = next(d for d in h.decisions if d[1] == "cut_partial")
    assert partial[2] >= CENTRAL["safety_min_on_percent"]          # VTherm safety will start on it
    # the outdoor sensor has been silent for 4 h (the real VTherm safety manager decides)
    h.vtherm._last_ext_temperature_measure = h.vtherm.now - timedelta(hours=4)
    calls = []
    control = h.handler.control_heating

    async def counted(timestamp=None, force=False):
        calls.append(h.now)
        return await control(timestamp=timestamp, force=force)

    h.handler.control_heating = counted
    h.set_room(18.86)
    await h.settle()
    await h.advance(2.0, step=0.05)
    assert h.vtherm.safety_manager.is_safety_detected and h.algo.diagnostics()["vtherm_safety_hold"]
    assert h.algo.next_call_ts is None and h.handler._deferred_remove is None
    start = h.now
    end_call = partial[0] + CYCLE - 10.0
    assert start < end_call                                         # the due time falls in the safety
    n0 = len(calls)
    cycle_start = partial[0] + CYCLE                                # first cycle after the partial one
    await h.advance(cycle_start + 2 * CYCLE + 5.0 - h.now, step=0.5)
    window = h.now - start
    # periodic calls only (120 s recalculation, cycle-long VTherm interval), no 50 ms loop
    assert len(calls) - n0 <= window / 120.0 + window / CYCLE + 3, len(calls) - n0
    assert not [d for d in h.decisions if d[0] > start + 1.0 and d[3] == 7.0]
    # two whole cycles at VTherm's safety power
    assert _duty(h, cycle_start, cycle_start + 2 * CYCLE) == pytest.approx(SAFETY_ON, abs=0.01)
    # outdoor back: end of the safety, normal decisions on 19 degC
    back = h.now
    h.set_outdoor(8.0)
    await h.settle()
    await h.advance(300.0, step=1.0)
    assert not h.vtherm.safety_manager.is_safety_detected and not h.algo.diagnostics()["vtherm_safety_hold"]
    assert any(d[3] == 19.0 for d in h.decisions_since(back)), h.decisions_since(back)


async def test_quick_return_of_the_indoor_sensor(hass, freezer):
    """the indoor sensor comes back one minute after the start of the dead-sensor policy, which
    interrupted a pulse: the return takes the normal relight path, never a resume of the pulse."""
    h, t0 = await _pulse(hass, freezer, room=17.5)
    last_reading = h.now
    # keep the outdoor sensor alive; the room sensor silent until the policy starts
    while not h.algo.diagnostics()["sensor_dead"]:
        await h.advance(60.0, step=10.0)
        if int(h.now - last_reading) % 600 < 60:
            h.set_outdoor(8.0)
            await h.settle()
    entry = h.now
    assert entry - last_reading <= SAFETY_DELAY_S + 70.0
    assert not h.algo.controller.state.off_imposed and h.algo.controller.state.imposed_ctx is None
    await h.advance(60.0, step=5.0)
    back = h.now
    h.set_room(17.5)
    await h.settle()
    await h.advance(2.0, step=1.0)
    first = h.decisions_since(back)[0]
    assert not first[1].startswith("resume"), first
    assert not h.algo.diagnostics()["sensor_dead"]


@pytest.mark.parametrize("downtime_s", [0.0, 25 * 3600.0], ids=["short", "over_24h"])
async def test_degraded_mode_survives_a_real_restart(hass, freezer, downtime_s):
    """A degraded episode already established goes on across a
    restart of the thermostat, its alert is notified again at once, and VTherm's start stamp (the
    cached value republished at start) is not taken for a new measurement; a real new measurement
    ends it. Over 24 h down, the thermal state is stale and dropped, the fault is not."""
    from unittest.mock import patch

    from custom_components.vtherm_floorpredict.messages import TEXTS
    DEGRADED_TITLE, DEGRADED_END_TITLE = TEXTS["en"]["degraded_title"], TEXTS["en"]["degraded_end_title"]

    notify = patch("custom_components.vtherm_floorpredict.handler.persistent_notification.async_create").start()
    h, t0 = await _pulse(hass, freezer, room=18.0)
    while not h.algo.diagnostics()["sensor_dead"]:
        await h.advance(600.0, step=10.0)
        h.set_outdoor(8.0)
        await h.settle()
    since = h.algo.degraded_since
    assert [c[1]["title"] for c in notify.call_args_list] == [DEGRADED_TITLE]
    await h.advance(1200.0, step=10.0)
    # restart: the room sensor republishes its cached value (18.0) at start, VTherm dates it now
    def republish():
        h.set_room(18.0)
        h.set_outdoor(8.0)

    await restart_vtherm(h, republish=republish, downtime_s=downtime_s)
    restart = h.now
    assert h.vtherm.last_temperature_measure.timestamp() == pytest.approx(restart, abs=2.0)
    await h.advance(5.0, step=1.0)
    d = h.algo.diagnostics()
    assert d["sensor_dead"] and d["degraded_restart_hold"], d
    assert h.algo.degraded_since == pytest.approx(since)
    # the alert is back at once (Home Assistant does not keep its notifications), same id
    assert [c[1]["title"] for c in notify.call_args_list] == [DEGRADED_TITLE, DEGRADED_TITLE]
    assert len({c[1]["notification_id"] for c in notify.call_args_list}) == 1
    # one hour later: still degraded (no 180 min reset), safety power, no decision on the model
    n0 = len(h.decisions)
    for _ in range(6):
        await h.advance(600.0, step=10.0)
        h.set_outdoor(8.0)
        await h.settle()
    assert h.algo.diagnostics()["sensor_dead"] and len(h.decisions) == n0
    assert _duty(h, restart + CYCLE, h.now) == pytest.approx(SAFETY_ON, abs=0.02)
    # a real new measurement: end of the degraded mode, the same notification updated
    h.set_room(17.6)
    await h.settle()
    await h.advance(5.0, step=1.0)
    assert not h.algo.diagnostics()["sensor_dead"]
    assert [c[1]["title"] for c in notify.call_args_list][-1] == DEGRADED_END_TITLE
    assert len(h.decisions) > n0


async def test_restart_with_a_fresh_sensor_is_normal(hass, freezer):
    """No degraded episode before the restart: the start is normal (no hold, no alert)."""
    from unittest.mock import patch

    notify = patch("custom_components.vtherm_floorpredict.handler.persistent_notification.async_create").start()
    h, t0 = await _pulse(hass, freezer, room=18.85)
    await h.advance(1200.0, step=10.0)
    await restart_vtherm(h, republish=lambda: h.set_room(18.85))
    await h.advance(60.0, step=5.0)
    d = h.algo.diagnostics()
    assert not d["sensor_dead"] and not d["degraded_restart_hold"]
    assert notify.call_count == 0


# -- relay guard: bounded follow-up after an effective 0 % demand ------

GUARD = "custom_components.vtherm_floorpredict.handler.persistent_notification.async_create"


async def _late_closing_race(hass, freezer, confirm_s, emulate_late_closing=True, **kwargs):
    """Off-phase partial pulse, end-of-partial call late beyond its lead: VTherm restarts the
    partial cycle (turn_on sent, confirmed by the relay ``confirm_s`` later) and the late cut comes
    1 s after the restart, before the confirmation. Guard scenarios explicitly restore the old
    defect on corrected VTherm by hiding the commanded ON state during that race only. The
    native upstream scenario opts out and runs the unmodified 10.6.5 scheduler."""
    h, t0 = await _pulse(hass, freezer, phase_s=1000.0, timer_delay_s=LEAD + 1.0, relay_confirm_s=confirm_s, **kwargs)
    decided_at, _reason, frac, _sp = await _deferred_partial(h, t0, timer_delay_s=LEAD + 1.0)
    await h.advance(confirm_s + 1.0, step=0.5)
    end = decided_at + CYCLE
    await h.advance(end - 2.0 - h.now, step=5.0)
    from custom_components.versatile_thermostat.underlyings import UnderlyingSwitch

    legacy = (
        patch.object(UnderlyingSwitch, "is_on_part_running", new_callable=PropertyMock, return_value=False)
        if emulate_late_closing else nullcontext()
    )
    with legacy:
        await h.advance(2.0 + 1.0 + 0.5, step=0.05)             # restart at end, late cut at end + 1.05
    cut = next(d for d in h.decisions if d[0] > decided_at and d[1] == "cut_peak")
    assert end < cut[0] < end + confirm_s, (cut, end)
    return h, end, cut[0]


async def test_guard_opens_a_relay_left_closed(hass, freezer):
    notify = patch(GUARD).start()
    h, end, cut = await _late_closing_race(hass, freezer, confirm_s=3.0)
    # the receipt says 0 %, the relay closes 3 s after the restart
    assert h.algo.trace.mean(cut + 0.1, cut + 1.0) == pytest.approx(0.0)
    await h.advance(40.0, step=0.5)
    ons = [ts for ts, on in h.relay.changes if on and ts > end - 1.0]
    offs = [ts for ts, on in h.relay.changes if not on and ts > end - 1.0]
    assert len(ons) == 1 and len(offs) == 1, h.relay.changes
    closed = offs[0] - ons[0]
    # seconds, not a whole cycle: first check 5 s after the cut, late by the 11 s of the loop
    # emulated here (all the handler timers are late), then 3 s for the relay to report OFF
    assert closed <= 5.0 + LEAD + 1.0 + 3.0 + 1.0, closed
    g = h.algo.diagnostics()["relay_guard"]
    assert g["state"] == "confirmed" and g["corrections"] == 1, g
    assert any(kind == "relay_mismatch" and a <= cut + 1.0 for a, _b, kind in h.algo.manager.learner.buffer.excl)
    assert not [c for c in notify.call_args_list if "relais" in str(c).lower()], notify.call_args_list


async def test_upstream_shutdown_needs_no_floorpredict_correction(hass, freezer):
    """Same delayed relay/race as the guard tests, with the released scheduler unmodified."""
    notify = patch(GUARD).start()
    h, end, cut = await _late_closing_race(hass, freezer, confirm_s=3.0, emulate_late_closing=False)
    await h.advance(40.0, step=0.5)
    ons = [ts for ts, on in h.relay.changes if on and ts > end - 1.0]
    offs = [ts for ts, on in h.relay.changes if not on and ts > end - 1.0]
    assert len(ons) == 1 and len(offs) == 1, h.relay.changes
    assert offs[0] <= cut + 3.0 + 0.5, (cut, h.relay.changes)
    g = h.algo.diagnostics()["relay_guard"]
    assert not h.relay.is_on and g["state"] == "confirmed" and g["corrections"] == 0, g
    assert not [c for c in notify.call_args_list if "relais" in str(c).lower()], notify.call_args_list


async def test_guard_with_a_confirmation_later_than_the_first_check(hass, freezer):
    h, end, cut = await _late_closing_race(hass, freezer, confirm_s=8.0)
    await h.advance(60.0, step=0.5)
    offs = [ts for ts, on in h.relay.changes if not on and ts > end - 1.0]
    ons = [ts for ts, on in h.relay.changes if on and ts > end - 1.0]
    assert len(ons) == 1 and len(offs) == 1, h.relay.changes
    assert offs[0] - ons[0] <= 15.0 + LEAD + 1.0 + 8.0 + 1.0
    g = h.algo.diagnostics()["relay_guard"]
    assert g["state"] == "confirmed" and g["corrections"] == 1, g


async def test_guard_never_cuts_a_new_legitimate_heating(hass, freezer):
    h, end, cut = await _late_closing_race(hass, freezer, confirm_s=3.0)
    # just after the cut, the user raises the setpoint: deep deficit, legitimate relight
    await h.vtherm.async_set_temperature(temperature=21.0)
    await h.settle()
    assert h.algo.on_percent == 1.0
    await h.advance(30.0 + LEAD + 1.0 + 10.0, step=0.5)
    assert h.relay.is_on                                             # the old follow-up did not cut it
    assert h.algo.diagnostics()["relay_guard"]["state"] == "cancelled"


async def test_guard_reports_an_unconfirmed_stop(hass, freezer):
    from custom_components.vtherm_floorpredict.messages import TEXTS
    RELAY_UNCONFIRMED_TITLE = TEXTS["en"]["relay_unconfirmed_title"]

    notify = patch(GUARD).start()
    h, end, cut = await _late_closing_race(hass, freezer, confirm_s=3.0)
    h.relay._attr_available = False                                  # the relay stops answering
    h.relay.async_write_ha_state()
    h.relay.confirm_delay_s = 10_000.0
    # three checks, each late by the 11 s of the emulated loop
    await h.advance(30.0 + 3 * (LEAD + 1.0) + 5.0, step=0.5)
    g = h.algo.diagnostics()["relay_guard"]
    assert g["state"] == "unconfirmed", g
    titles = [c[1]["title"] for c in notify.call_args_list]
    assert titles.count(RELAY_UNCONFIRMED_TITLE) == 1, titles


async def test_guard_is_silent_on_a_normal_cut(hass, freezer):
    """In phase, no defect: the follow-up confirms the stop without any command."""
    notify = patch(GUARD).start()
    h, t0 = await _pulse(hass, freezer, relay_confirm_s=0.5)
    decided_at, _r, _f, _sp = await _deferred_partial(h, t0)
    await h.advance(decided_at + CYCLE + 60.0 - h.now, step=1.0)
    off_commands = [ts for ts, on in h.relay.commands if not on and ts > decided_at + CYCLE - 15.0]
    g = h.algo.diagnostics()["relay_guard"]
    assert g["state"] == "confirmed" and g.get("corrections", 0) == 0, g
    assert len(off_commands) <= 1                                     # VTherm's own, none from the guard
    assert notify.call_count == 0


async def _closing_in_flight(hass, freezer, confirm_s=3.0):
    """VTherm restarts an off-phase partial cycle at its end (turn_on sent, the relay reports ON
    ``confirm_s`` later); FloorPredict's own end-of-partial call is late by 70 s (all the handler timers
    are), so only the imposed stop acts. Returns the house 0.5 s after the restart, ON not yet
    reported."""
    h, t0 = await _pulse(hass, freezer, phase_s=1000.0, timer_delay_s=LEAD + 60.0, relay_confirm_s=confirm_s)
    decided_at, _r, _f, _sp = await _deferred_partial(h, t0, timer_delay_s=LEAD + 60.0)
    await h.advance(confirm_s + 1.0, step=0.5)
    end = decided_at + CYCLE
    await h.advance(end - 2.0 - h.now, step=5.0)
    await h.advance(2.0 + 0.5, step=0.05)
    ons = [ts for ts, on in h.relay.commands if on and ts > end - 1.0]
    assert len(ons) == 1 and not h.relay.is_on, (h.relay.commands, h.relay.is_on)
    return h, end, ons[0]


async def test_thermostat_off_with_a_closing_in_flight(hass, freezer):
    """OFF while a closing is in flight. The OFF path of the handler turns
    the relays off unconditionally (before: only if is_device_active, false until the relay
    reports ON, and the relay stayed closed for the whole OFF period). The guard then confirms
    the stop without any command of its own."""
    notify = patch(GUARD).start()
    h, end, on_cmd = await _closing_in_flight(hass, freezer)
    stop = h.now
    await h.vtherm.async_set_hvac_mode(HVACMode.OFF)
    await h.settle()
    await h.advance(150.0, step=0.5)
    ons = [ts for ts, on in h.relay.changes if on and ts > end - 1.0]
    offs = [ts for ts, on in h.relay.changes if not on and ts > end - 1.0]
    assert len(ons) == 1 and len(offs) == 1 and offs[0] > ons[0], h.relay.changes
    # closed only between the late report of the old closing and the report of the OFF command
    assert offs[0] - ons[0] <= 1.0 and offs[0] - stop <= 3.0 + 0.5, (ons, offs, stop)
    assert not h.relay.is_on
    g = h.algo.diagnostics()["relay_guard"]
    assert g["state"] == "confirmed" and g.get("corrections", 0) == 0, g
    assert notify.call_count == 0


async def test_load_shedding_with_a_closing_in_flight(hass, freezer):
    """load shedding while a closing is in flight. VTherm 10.6.2 sheds only
    a device it sees active, and turns it off unconditionally (set_overpowering ->
    async_underlying_entity_turn_off): the closing in flight is not shed at once; once the relay
    reports ON, VTherm's shedding (20 s after the power change) opens it. FloorPredict's 0 % follows
    the shedding, its guard confirms the stop and sends nothing; the shedding state is VTherm's."""
    notify = patch(GUARD).start()
    h, end, on_cmd = await _closing_in_flight(hass, freezer)
    over = h.now
    h.set_house_power(12600.0)
    await h.settle()
    await h.advance(150.0, step=0.5)
    assert h.vtherm.is_overpowering_detected
    ons = [ts for ts, on in h.relay.changes if on and ts > end - 1.0]
    offs = [ts for ts, on in h.relay.changes if not on and ts > end - 1.0]
    assert len(ons) == 1 and len(offs) == 1, h.relay.changes
    assert offs[0] - over <= 20.0 + 3.0 + 1.0, (offs, over)        # VTherm's debounce + report
    assert not h.relay.is_on and h.algo.on_percent == 0.0
    g = h.algo.diagnostics()["relay_guard"]
    assert g["state"] == "confirmed" and g.get("corrections", 0) == 0, g
    after = [ts for ts, on in h.relay.commands if ts > offs[0]]
    assert after == [], h.relay.commands                            # nothing from the guard afterwards
    assert notify.call_count == 0


async def test_guard_late_zero_restart_is_never_the_final_command(hass, freezer):
    """With the real scheduler: the guard's forced 0 % start is held
    longer than the 5 s wait; meanwhile the user raises the setpoint, control_heating waits 5 s,
    then applies 100 %; the old 0 % ends afterwards (VTherm opens the relay); the guard applies the
    latest demand again: the relay is closed and VTherm's cycle is the 100 % one."""
    import asyncio
    from datetime import timedelta

    from custom_components.vtherm_floorpredict.handler import RELAY_GUARD_COMMAND_WAIT_S

    from .harness import async_fire_time_changed_exact

    patch(GUARD).start()
    h, end, cut = await _late_closing_race(hass, freezer, confirm_s=3.0)
    sched = h.vtherm.cycle_scheduler
    handler = h.handler
    real = sched.start_cycle
    held, release, applied = asyncio.Event(), asyncio.Event(), []

    async def start_cycle(mode, on_percent, force=False, *args, **kwargs):
        if on_percent == 0.0 and asyncio.current_task() is handler._guard_task:
            held.set()
            await release.wait()                    # a scheduler command slower than the wait
        applied.append(on_percent)
        return await real(mode, on_percent, force, *args, **kwargs)

    async def step(seconds, dt=0.25):
        # as h.advance, without async_block_till_done (it would wait for the held guard task)
        moved = 0.0
        while moved < seconds - 1e-9:
            freezer.tick(timedelta(seconds=dt))
            async_fire_time_changed_exact(hass)
            for _ in range(20):
                await asyncio.sleep(0)
            moved += dt
            if held.is_set() and not release.is_set() and stop_when_held:
                return

    sched.start_cycle = start_cycle
    stop_when_held = True
    await step(40.0)                                # the guard sees the relay closed, turn_off
    assert held.is_set() and handler._guard_busy is not None, h.algo.diagnostics()["relay_guard"]
    stop_when_held = False
    task = asyncio.ensure_future(h.vtherm.async_set_temperature(temperature=21.0))
    await step(RELAY_GUARD_COMMAND_WAIT_S + 1.0)
    assert task.done() and applied and applied[-1] == 1.0, applied   # applied after the 5 s wait
    release.set()
    await h.settle()
    await h.advance(20.0, step=0.5)
    assert applied[-2:] == [0.0, 1.0], applied      # the old 0 % ends, then the latest demand again
    assert h.algo.on_percent == 1.0 and h.vtherm.on_percent == 1.0
    assert h.relay.is_on
    assert h.algo.trace.mean(h.now - 10.0, h.now) == pytest.approx(1.0)
    assert any(e["kind"] == "relay_guard_reconciled" for e in h.algo.manager.events)
    n = len(applied)
    await h.advance(120.0, step=1.0)
    # no loop: only the periodic calls of the 100 % demand, no 0 %, one re-application in all
    assert 0.0 not in applied[n:] and h.relay.is_on and handler._guard_busy is None, applied[n:]
    assert sum(e["kind"] == "relay_guard_reconciled" for e in h.algo.manager.events) == 1


async def test_guard_cut_during_a_late_reapplication_is_the_final_command(hass, freezer):
    """Review of the reconciliation, real scheduler, the inverse case: the guard's 0 % is
    held, 100 % is applied after the wait, the old 0 % ends, the guard re-applies 100 % and that
    command is held in its turn; the user lowers the setpoint (a cut, thermostat in heat); the
    0 % is applied after the wait; the late 100 % ends: the guard sends the 0 % again. The relay
    ends open and VTherm's cycle is the 0 % one."""
    import asyncio
    from datetime import timedelta

    from custom_components.vtherm_floorpredict.handler import RELAY_GUARD_COMMAND_WAIT_S

    from .harness import async_fire_time_changed_exact

    patch(GUARD).start()
    h, end, cut = await _late_closing_race(hass, freezer, confirm_s=3.0)
    sched = h.vtherm.cycle_scheduler
    handler = h.handler
    real = sched.start_cycle
    gates = {"zero": (asyncio.Event(), asyncio.Event()), "heat": (asyncio.Event(), asyncio.Event())}
    applied = []

    async def start_cycle(mode, on_percent, force=False, *args, **kwargs):
        if asyncio.current_task() is handler._guard_task:
            held, release = gates["zero" if on_percent == 0.0 else "heat"]
            if not release.is_set():
                held.set()
                await release.wait()
        applied.append(on_percent)
        return await real(mode, on_percent, force, *args, **kwargs)

    async def step(seconds, until=None, dt=0.25):
        moved = 0.0
        while moved < seconds - 1e-9 and not (until is not None and until.is_set()):
            freezer.tick(timedelta(seconds=dt))
            async_fire_time_changed_exact(hass)
            for _ in range(20):
                await asyncio.sleep(0)
            moved += dt

    sched.start_cycle = start_cycle
    await step(40.0, until=gates["zero"][0])
    assert gates["zero"][0].is_set()
    relight = asyncio.ensure_future(h.vtherm.async_set_temperature(temperature=21.0))
    await step(RELAY_GUARD_COMMAND_WAIT_S + 1.0)
    assert relight.done() and applied[-1] == 1.0, applied
    gates["zero"][1].set()                           # the old 0 % ends; the guard re-applies 100 %
    await step(2.0, until=gates["heat"][0])
    assert gates["heat"][0].is_set() and applied[-2:] == [1.0, 0.0], applied
    lower = asyncio.ensure_future(h.vtherm.async_set_temperature(temperature=18.0))
    await step(RELAY_GUARD_COMMAND_WAIT_S + 1.0)
    assert lower.done() and h.algo.on_percent == 0.0 and applied[-1] == 0.0, applied
    assert str(h.vtherm.vtherm_hvac_mode) == "heat"
    gates["heat"][1].set()                           # the late 100 % ends
    await h.settle()
    # at once, not through a later check of the new follow-up: the cut is sent again
    assert applied[-3:] == [0.0, 1.0, 0.0], applied
    assert h.vtherm.on_percent == 0.0
    corrections = h.algo.diagnostics()["relay_guard"].get("corrections", 0)
    await h.advance(30.0, step=0.5)
    assert not h.relay.is_on
    assert h.algo.diagnostics()["relay_guard"].get("corrections", 0) == corrections
    texts = [e["text"] for e in h.algo.manager.events if e["kind"] == "relay_guard_reconciled"]
    assert len(texts) == 2 and "(100 %)" in texts[0] and "(0 %)" in texts[1], texts
    n = len(applied)
    await h.advance(120.0, step=1.0)
    assert all(p == 0.0 for p in applied[n:]) and not h.relay.is_on and handler._guard_busy is None


async def _noop():
    return None


async def test_forced_zero_right_after_a_cycle_restart_opens_the_relay(hass, freezer):
    """VTherm only: the relay is open (partial cycle over), the scheduler restarts the cycle at
    its end and a forced 0 % start follows in the same loop iteration."""
    # Keep the observed state OFF until after the forced zero. With immediate state
    # feedback, cycle-end callbacks can let HA consume the ON report before the cut.
    h, t0 = await _pulse(hass, freezer, relay_confirm_s=3.0)
    sched = h.vtherm.cycle_scheduler
    # VTherm alone: no FloorPredict decision during the scenario
    h.handler.control_heating = lambda timestamp=None, force=False: _noop()
    end_of_cycle = sched._on_master_cycle_end
    race_states = []

    async def restart_then_zero(now):
        await end_of_cycle(now)
        under = h.vtherm._underlyings[0]
        race_states.append(("before_zero", under.is_device_active, getattr(under, "is_on_part_running", None)))
        await sched.start_cycle(h.vtherm.vtherm_hvac_mode, 0.0, force=True)
        race_states.append(("after_zero", under.is_device_active, getattr(under, "is_on_part_running", None)))

    sched._on_master_cycle_end = restart_then_zero
    # Install before start_cycle captures the bound callback in its timer. Patching it
    # after the timer was armed never executed restart_then_zero (and never sent 0 %).
    await sched.start_cycle(h.vtherm.vtherm_hvac_mode, 0.25, force=True)
    start = h.now
    await h.advance(600.0, step=5.0)
    assert not h.relay.is_on
    h.handler._stop_recalc_timer()
    h.handler._cancel_deferred()
    await h.advance(start + CYCLE + 60.0 - h.now, step=5.0)
    assert len(race_states) == 2, race_states
    assert race_states[0][1] is False, race_states
    assert sched._active_on_time_sec == 0
    assert not h.relay.is_on, (h.relay.changes, race_states, h.relay.commands)
