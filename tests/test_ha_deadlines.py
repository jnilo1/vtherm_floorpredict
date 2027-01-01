"""Decision deadlines, snapshots and stores, Home Assistant part.

Point 1: a decision deferred to the end of a minimum duration is triggered by a one-shot timer of
the handler, through the thermostat's control path, with one forced cycle restart only.
"""
from datetime import timedelta

import pytest

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.vtherm_floorpredict.const import CONF_POWER_W, CONF_TARGET_VTHERM, DEFAULT_OPTIONS, DOMAIN
from custom_components.vtherm_floorpredict.factory import FloorPredictHandlerFactory
from custom_components.vtherm_floorpredict.floorpredict.algo import PARTIAL_END_LEAD_S

from .fakes.runtime import FakeScheduler, FakeThermostat


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


async def _build(hass, scheduler, cycle_min=30, power=880):
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS), title="FloorPredict defaults").add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-uid_bureau",
                    data={CONF_TARGET_VTHERM: "uid_bureau", CONF_POWER_W: power}).add_to_hass(hass)
    t = FakeThermostat(hass, scheduler=scheduler, cycle_min=cycle_min)
    handler = FloorPredictHandlerFactory().create(t)
    t._algo_handler = handler
    handler.init_algorithm()
    handler.on_scheduler_ready(scheduler)
    await handler.async_added_to_hass()
    return t, handler


async def test_deferred_decision_is_triggered_by_the_handler_timer(hass):
    sched = FakeScheduler()
    t, handler = await _build(hass, sched)
    algo = t.prop_algorithm
    clock = Clock(1_000_000.0)
    algo._clock = clock
    t.target_temperature = 19.0
    t.current_temperature = 18.85
    t.current_outdoor_temperature = 8.0
    await handler.control_heating(timestamp=object())
    assert sched.calls[-1] == ("heat", 1.0, True)
    algo.controller.observer.state.x = [19.6, 18.85, 16.5]
    n_calls, n_dec = len(sched.calls), algo.decisions
    # the 120 s recalculation lands 0.5 s before the end of the minimum on time
    clock.t += 1800.0 - 0.5
    t.current_temperature = 18.9
    await handler.control_heating(timestamp=None)
    assert algo.decisions == n_dec                      # nothing decided early
    assert sched.calls[-1] == ("heat", 1.0, False)      # the cycle in force goes on
    assert handler._deferred_remove is not None
    # the timer fires at the deadline: one decision, the partial cycle, one forced restart. Since
    # The same one-shot timer was armed at the first decision for the end of min_on (the loop
    # clock of the test is not the algorithm clock: move it by the full delay)
    clock.t += 0.5 + 0.05
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1801))
    await hass.async_block_till_done()
    assert t.control_heating_calls == 1
    assert algo.decisions == n_dec + 1
    assert algo._last_decision.reason == "cut_partial"
    forced = [c for c in sched.calls[n_calls:] if c[2]]
    assert len(forced) == 1 and 0.0 < forced[0][1] < 1.0
    # the timer now waits for the end of the partial cycle
    assert algo.next_decision_ts is None
    assert handler._deferred_ts == algo.partial_end_call_ts == algo._last_decision_ts + 1800.0 - PARTIAL_END_LEAD_S


async def test_partial_cycle_end_is_called_before_the_scheduler_repeats_it(hass):
    """After a partial cycle, one call PARTIAL_END_LEAD_S before its end (never
    before the end of the heated fraction) records the cut, before the scheduler repeats it."""
    sched = FakeScheduler()
    t, handler = await _build(hass, sched)
    algo = t.prop_algorithm
    clock = Clock(1_000_000.0)
    algo._clock = clock
    t.target_temperature = 19.0
    t.current_temperature = 18.85
    t.current_outdoor_temperature = 8.0
    await handler.control_heating(timestamp=object())
    algo.controller.observer.state.x = [19.6, 18.85, 16.5]
    clock.t += 1800.0
    await handler.control_heating(timestamp=object())
    assert algo._last_decision.reason == "cut_partial"
    decided = algo._last_decision_ts
    assert handler._deferred_ts == pytest.approx(decided + 1800.0 - PARTIAL_END_LEAD_S)
    n_dec = algo.decisions
    clock.t = decided + 1800.0 - PARTIAL_END_LEAD_S + 0.05
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1800))
    await hass.async_block_till_done()
    assert algo.decisions == n_dec + 1
    assert algo._last_decision.reason == "cut_peak" and algo.on_percent == 0.0
    assert sched.calls[-1][1] == 0.0 and sched.calls[-1][2]       # forced 0 %: no repetition
    assert handler._deferred_remove is None and algo.next_call_ts is None


async def test_deferred_timer_is_cancelled_on_remove(hass):
    sched = FakeScheduler()
    t, handler = await _build(hass, sched)
    algo = t.prop_algorithm
    clock = Clock(1_000_000.0)
    algo._clock = clock
    t.target_temperature = 19.0
    t.current_temperature = 18.85
    await handler.control_heating(timestamp=object())
    algo.controller.observer.state.x = [19.6, 18.85, 16.5]
    clock.t += 1800.0 - 0.5
    await handler.control_heating(timestamp=None)
    assert handler._deferred_remove is not None
    handler.remove()
    assert handler._deferred_remove is None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert t.control_heating_calls == 0


# -- point 5: disabled dedicated entries -------------------------------------------------------

from unittest.mock import patch  # noqa: E402

from homeassistant.config_entries import ConfigEntryDisabler  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers.dispatcher import async_dispatcher_send  # noqa: E402

from custom_components.vtherm_floorpredict.const import SIGNAL_FLOORPREDICT_TARGET_UPDATED, VT_DOMAIN  # noqa: E402
from custom_components.vtherm_floorpredict.device_link import get_diagnostic_entity_id  # noqa: E402


def _vtherm(hass, uid):
    vt = MockConfigEntry(domain=VT_DOMAIN, unique_id=uid, data={"proportional_function": "floorpredict", "name": uid})
    vt.add_to_hass(hass)
    ce = er.async_get(hass).async_get_or_create("climate", VT_DOMAIN, uid, config_entry=vt, suggested_object_id=uid)
    hass.states.async_set(ce.entity_id, "heat")
    return vt


async def _signal(hass, uid=None):
    """What the handler sends after the VTherm reload that follows an entry change."""
    async_dispatcher_send(hass, SIGNAL_FLOORPREDICT_TARGET_UPDATED, uid)
    await hass.async_block_till_done()


def _sensor(hass, uid):
    eid = get_diagnostic_entity_id(hass, uid)
    return eid, (er.async_get(hass).async_get(eid) if eid else None), (hass.states.get(eid) if eid else None)


async def test_disabled_dedicated_entry_hands_the_sensor_to_the_global_entry_and_back(hass, caplog):
    _vtherm(hass, "uid_a")
    _vtherm(hass, "uid_b")
    with patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=True), \
         patch("custom_components.vtherm_floorpredict._reload_affected_vtherms"):
        glob = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS))
        glob.add_to_hass(hass)
        ded = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-uid_a", data={CONF_TARGET_VTHERM: "uid_a"})
        ded.add_to_hass(hass)
        assert await hass.config_entries.async_setup(glob.entry_id)
        await hass.async_block_till_done()
        _eid_a, reg_a, st_a = _sensor(hass, "uid_a")
        _eid_b, reg_b, st_b = _sensor(hass, "uid_b")
        assert reg_a.config_entry_id == ded.entry_id and st_a.state != "unavailable"
        assert reg_b.config_entry_id == glob.entry_id and st_b.state != "unavailable"

        # the dedicated entry is disabled: uid_a inherits the defaults, the global entry serves it
        await hass.config_entries.async_set_disabled_by(ded.entry_id, ConfigEntryDisabler.USER)
        await hass.async_block_till_done()
        await _signal(hass, "uid_a")
        eid_a, reg_a, st_a = _sensor(hass, "uid_a")
        assert reg_a.config_entry_id == glob.entry_id and reg_a.disabled_by is None
        assert st_a is not None and st_a.state != "unavailable"
        _eid_b, reg_b, st_b = _sensor(hass, "uid_b")
        assert reg_b.config_entry_id == glob.entry_id and st_b.state != "unavailable"

        # reload of the global entry: still one sensor per target
        assert await hass.config_entries.async_reload(glob.entry_id)
        await hass.async_block_till_done()
        assert _sensor(hass, "uid_a")[1].config_entry_id == glob.entry_id
        assert _sensor(hass, "uid_a")[2].state != "unavailable"

        # enabled again: the dedicated entry takes its sensor back, without duplicate
        await hass.config_entries.async_set_disabled_by(ded.entry_id, None)
        await hass.async_block_till_done()
        await _signal(hass, "uid_a")
        eid_a2, reg_a, st_a = _sensor(hass, "uid_a")
        assert eid_a2 == eid_a and reg_a.config_entry_id == ded.entry_id
        assert st_a.state != "unavailable"
        _eid_b, reg_b, st_b = _sensor(hass, "uid_b")
        assert reg_b.config_entry_id == glob.entry_id and st_b.state != "unavailable"
        floorpredict = [e for e in er.async_get(hass).entities.values() if e.platform == DOMAIN]
        assert len(floorpredict) == 2
    assert "already exists" not in caplog.text


async def test_user_disabled_sensor_stays_disabled(hass):
    _vtherm(hass, "uid_a")
    with patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=True), \
         patch("custom_components.vtherm_floorpredict._reload_affected_vtherms"):
        glob = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS))
        glob.add_to_hass(hass)
        ded = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-uid_a", data={CONF_TARGET_VTHERM: "uid_a"})
        ded.add_to_hass(hass)
        assert await hass.config_entries.async_setup(glob.entry_id)
        await hass.async_block_till_done()
        eid, _reg, _st = _sensor(hass, "uid_a")
        er.async_get(hass).async_update_entity(eid, disabled_by=er.RegistryEntryDisabler.USER)
        await hass.config_entries.async_set_disabled_by(ded.entry_id, ConfigEntryDisabler.USER)
        await hass.async_block_till_done()
        await _signal(hass, "uid_a")
        _eid, reg, st = _sensor(hass, "uid_a")
        assert reg.disabled_by is er.RegistryEntryDisabler.USER and st is None


# -- point 8: daily slot given back on an exception of the executor ----------------------------


async def test_executor_exception_gives_the_daily_slot_back(hass, caplog):
    from custom_components.vtherm_floorpredict.floorpredict.service import ServiceWindow

    sched = FakeScheduler()
    t, handler = await _build(hass, sched)
    algo = t.prop_algorithm
    clock = Clock(1_800_000_000.0)
    algo._clock = clock
    t.target_temperature = 19.5
    t.current_temperature = 19.5
    m = algo.manager
    m.learner.can_propose = lambda now: (True, "ok")
    w = ServiceWindow(seconds=48 * 3600.0, inband_s=48 * 3600.0, overshoot_max=0.05, n_obs=96, setpoint=19.5, started_ts=0.0, episodes=4)
    m.service.reference = {"window": w.to_dict(), "multipliers": m.state.validated.to_dict(), "since_ts": 0.0}
    previous = clock.t - 2 * 86400.0
    m.state.last_proposal_ts = previous

    def boom(snap):
        raise ValueError("scoring failed")

    algo.learning_compute = boom
    algo.last_measurement_ts = clock.t
    await handler.control_heating(timestamp=object())
    await hass.async_block_till_done()
    assert "FloorPredict learning tick failed" in caplog.text
    assert m.state.last_proposal_ts == previous
    assert m.compute_errors == 1 and m.last_compute_error["slot_released"]
    # no retry before the next learning tick
    clock.t += 60.0
    await handler.control_heating(timestamp=None)
    assert m.compute_errors == 1


# -- point 10: independent snapshot of the saved state -----------------------------------------


def _busy_algo():
    from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm
    from custom_components.vtherm_floorpredict.floorpredict.controller import ControllerConfig
    from custom_components.vtherm_floorpredict.floorpredict.learning import LearningConfig
    from custom_components.vtherm_floorpredict.floorpredict.model import FloorModelParams

    clock = Clock(1_800_000_000.0)
    a = FloorPredictAlgorithm("p10", 30, FloorModelParams.default_for_power(880.0), ControllerConfig(cycle_s=1800.0, min_on_s=1800.0),
                         clock=clock, learning=LearningConfig())

    class R:
        def __init__(self, u):
            self.applied_on_percent, self.hvac_mode, self.cycle_duration_sec = u, "heat", 1800.0

    def step(n, air):
        for _ in range(n):
            clock.t += 600.0
            a.last_measurement_ts = clock.t
            u = a.calculate(19.0, air, 8.0, hvac_mode="heat")
            a.on_command_receipt(R(u or 0.0))
            a.learning_tick()

    step(1, 18.0)
    return a, clock, step


async def test_snapshot_is_independent_of_later_mutations(hass):
    import json as _json

    from custom_components.vtherm_floorpredict.state_store import FloorPredictStateStore

    algo, clock, step = _busy_algo()
    step(12, 18.4)
    store = FloorPredictStateStore(hass, "vtherm_floorpredict.test_snapshot")
    snap = store._snapshot(algo)
    frozen = _json.dumps(snap, sort_keys=True)
    # assimilation, decisions, alerts, learning ticks after the capture
    step(30, 19.7)
    algo.manager.events.append({"ts": clock.t, "kind": "x", "text": "y"})
    algo.manager.learner.buffer.obs.append([clock.t + 1, 1.0])
    algo.controller.state.pulse_starts.append(clock.t)
    assert _json.dumps(snap, sort_keys=True) == frozen
    assert _json.dumps(algo.save_state(), sort_keys=True) != frozen


async def test_save_while_home_assistant_stops_writes_the_state_of_the_call(hass):
    import json as _json

    from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
    from homeassistant.core import CoreState
    from homeassistant.helpers.storage import Store

    from custom_components.vtherm_floorpredict.state_store import STORAGE_VERSION, FloorPredictStateStore

    algo, clock, step = _busy_algo()
    step(6, 18.4)
    store = FloorPredictStateStore(hass, "vtherm_floorpredict.test_snapshot_stop")
    hass.set_state(CoreState.stopping)
    try:
        expected = _json.dumps(algo.save_state(), sort_keys=True)
        await store.save_now(algo)            # kept until the final write
        step(10, 19.8)                         # the loop keeps mutating the state meanwhile
        hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
        await hass.async_block_till_done()
    finally:
        hass.set_state(CoreState.running)
    written = await Store(hass, STORAGE_VERSION, "vtherm_floorpredict.test_snapshot_stop").async_load()
    assert _json.dumps(written, sort_keys=True) == expected


async def test_a_past_due_time_that_was_called_is_not_rearmed(hass):
    """A due time already called and not consumed by
    the call (here forced by a stub) is never re-armed at +50 ms again and again."""
    from unittest.mock import PropertyMock, patch as mpatch

    from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm

    sched = FakeScheduler()
    t, handler = await _build(hass, sched)
    algo = t.prop_algorithm
    clock = Clock(1_000_000.0)
    algo._clock = clock
    t.target_temperature = 19.0
    t.current_temperature = 18.85
    t.current_outdoor_temperature = 8.0
    await handler.control_heating(timestamp=object())
    past = clock.t - 1.0
    with mpatch.object(FloorPredictAlgorithm, "next_call_ts", new_callable=PropertyMock, return_value=past), \
            mpatch.object(FloorPredictAlgorithm, "seconds_until_next_call", return_value=0.0):
        handler._schedule_deferred(algo)
        assert handler._deferred_remove is not None              # first call armed
        for _ in range(5):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
            await hass.async_block_till_done()
            handler._schedule_deferred(algo)                     # as control_heating does
        assert t.control_heating_calls == 1                      # called once, not re-armed
        assert handler._deferred_remove is None
