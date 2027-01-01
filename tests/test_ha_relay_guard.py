"""Relay guard:
bounded follow-up of the relay after an effective 0 % demand. Fake thermostat: the relay states
are set by the test; the real VTherm scenarios are in tests_vtherm."""
import asyncio
from datetime import timedelta

import pytest
from unittest.mock import PropertyMock, patch

from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.vtherm_floorpredict.const import CONF_POWER_W, CONF_TARGET_VTHERM, DEFAULT_OPTIONS, DOMAIN
from custom_components.vtherm_floorpredict.factory import FloorPredictHandlerFactory
from custom_components.vtherm_floorpredict.handler import (
    RELAY_GUARD_CHECKS_S,
    RELAY_GUARD_MAX_RECONCILE,
    RELAY_GUARD_MAX_OFF,
)

from custom_components.vtherm_floorpredict.messages import TEXTS

from .fakes.runtime import FakeScheduler, FakeThermostat

NOTIFY = "custom_components.vtherm_floorpredict.handler.persistent_notification.async_create"
RELAY_UNCONFIRMED_TITLE = TEXTS["en"]["relay_unconfirmed_title"]
A, B = "switch.relay_a", "switch.relay_b"


async def _build(hass, relays=(A,)):
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS), title="FloorPredict defaults").add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-uid_bureau",
                    data={CONF_TARGET_VTHERM: "uid_bureau", CONF_POWER_W: 880}).add_to_hass(hass)
    sched = FakeScheduler()
    t = FakeThermostat(hass, scheduler=sched, cycle_min=30,
                       entry_infos={"thermostat_type": "thermostat_over_switch", "underlying_entity_ids": list(relays)})
    handler = FloorPredictHandlerFactory().create(t)
    t._algo_handler = handler
    handler.init_algorithm()
    handler.on_scheduler_ready(sched)
    await handler.async_added_to_hass()
    return t, handler


def _relay(hass, eid, state):
    hass.states.async_set(eid, state)


async def _after(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def _closing_sent(hass, *relays, service="turn_on"):
    """A closing command really sent to the relays (as VTherm's UnderlyingSwitch.turn_on does)."""
    for eid in relays:
        hass.bus.async_fire(EVENT_CALL_SERVICE, {"domain": "switch", "service": service,
                                                 "service_data": {"entity_id": eid}})
    await hass.async_block_till_done()


async def _zero_demand_with_turn_on_in_flight(hass, handler, relays=(A,)):
    await _closing_sent(hass, *relays)                              # a cycle restart sent turn_on
    handler._new_command(0.0)
    assert handler._guard is not None


async def test_bounded_corrections_then_an_unconfirmed_alert(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    with patch(NOTIFY) as notify:
        await _zero_demand_with_turn_on_in_flight(hass, handler)
        _relay(hass, A, "on")                       # the restart's turn_on lands, the relay never opens
        for k, delay in enumerate(RELAY_GUARD_CHECKS_S):
            await _after(hass, delay + 1.0)
        assert t.turn_off_calls == RELAY_GUARD_MAX_OFF == 2        # bounded, no third command
        assert handler._guard is None and handler._guard_remove is None
        g = t.prop_algorithm.relay_guard
        assert g["state"] == "unconfirmed" and g["corrections"] == 2
        titles = [c[1]["title"] for c in notify.call_args_list]
        assert titles == [RELAY_UNCONFIRMED_TITLE]
        await _after(hass, 600.0)                   # no further timer: no loop, no repeated alert
        assert t.turn_off_calls == 2 and notify.call_count == 1
    excl = t.prop_algorithm.manager.learner.buffer.excl
    assert any(kind == "relay_mismatch" for _a, _b, kind in excl)


async def test_a_stop_is_confirmed_without_action_when_nothing_is_in_flight(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    with patch(NOTIFY) as notify:
        handler._new_command(0.0)                   # no turn_on commanded recently
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "confirmed"
        assert t.turn_off_calls == 0 and notify.call_count == 0


async def test_an_open_state_older_than_the_turn_on_in_flight_is_no_proof(hass, freezer):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    freezer.tick(timedelta(seconds=2.0))            # the relay has been open for 2 s
    with patch(NOTIFY):
        await _zero_demand_with_turn_on_in_flight(hass, handler)
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "following"   # not confirmed yet
        _relay(hass, A, "on")                       # late confirmation of the turn_on
        await _after(hass, RELAY_GUARD_CHECKS_S[1] + 1.0)
        assert t.turn_off_calls == 1
        _relay(hass, A, "off")                      # the relay reports the stop
        await _after(hass, RELAY_GUARD_CHECKS_S[2] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "confirmed"


async def test_a_non_zero_demand_cancels_the_follow_up(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    with patch(NOTIFY):
        await _zero_demand_with_turn_on_in_flight(hass, handler)
        _relay(hass, A, "on")
        # VTherm safety imposes 10 % just before the check: never cut it
        with patch.object(FakeThermostat, "on_percent", new_callable=PropertyMock, return_value=0.1):
            await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert t.turn_off_calls == 0 and handler._guard is None
        assert t.prop_algorithm.relay_guard["state"] == "cancelled"


async def test_a_new_heating_demand_supersedes_the_follow_up(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    await _zero_demand_with_turn_on_in_flight(hass, handler)
    _relay(hass, A, "on")
    handler._new_command(1.0)                       # legitimate relight
    await _after(hass, RELAY_GUARD_CHECKS_S[-1] + 1.0)
    assert t.turn_off_calls == 0 and handler._guard is None


async def test_repeated_zero_demands_keep_one_follow_up(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    await _zero_demand_with_turn_on_in_flight(hass, handler)
    gen, guard = handler._command_gen, handler._guard
    for _ in range(5):
        handler._new_command(0.0)
    assert handler._command_gen == gen and handler._guard is guard


async def test_remove_cancels_the_follow_up(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    await _zero_demand_with_turn_on_in_flight(hass, handler)
    _relay(hass, A, "on")
    handler.remove()
    await _after(hass, RELAY_GUARD_CHECKS_S[-1] + 1.0)
    assert t.turn_off_calls == 0 and handler._guard is None and handler._guard_remove is None


async def test_several_relays(hass, freezer):
    t, handler = await _build(hass, relays=(A, B))
    _relay(hass, A, "off")
    _relay(hass, B, "off")
    with patch(NOTIFY) as notify:
        await _zero_demand_with_turn_on_in_flight(hass, handler, relays=(A, B))
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, A, "on")                       # both closings land, the relays stay closed
        _relay(hass, B, "on")
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert t.turn_off_calls == 1                # one turn_off of the underlyings, not one per relay
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, B, "off")                      # B reports the stop, A not yet
        await _after(hass, RELAY_GUARD_CHECKS_S[1] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "following" and t.turn_off_calls == 2
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, A, "off")
        await _after(hass, RELAY_GUARD_CHECKS_S[2] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "confirmed" and notify.call_count == 0


async def test_several_relays_one_never_reporting_is_unconfirmed(hass, freezer):
    t, handler = await _build(hass, relays=(A, B))
    _relay(hass, A, "off")
    _relay(hass, B, "off")
    freezer.tick(timedelta(seconds=2.0))
    with patch(NOTIFY) as notify:
        await _zero_demand_with_turn_on_in_flight(hass, handler, relays=(A, B))
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, B, "on")                       # A never reports after the turn_on in flight
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, B, "off")
        for delay in RELAY_GUARD_CHECKS_S[1:]:
            await _after(hass, delay + 1.0)
        # an OFF of A older than the closing in flight is no proof: conservative, alerted
        assert t.prop_algorithm.relay_guard["state"] == "unconfirmed"
        assert [c[1]["title"] for c in notify.call_args_list] == [RELAY_UNCONFIRMED_TITLE]
        assert t.turn_off_calls == 1


async def test_an_open_relay_never_reported_after_the_turn_on_in_flight_is_unconfirmed(hass, freezer):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    freezer.tick(timedelta(seconds=2.0))
    with patch(NOTIFY) as notify:
        await _zero_demand_with_turn_on_in_flight(hass, handler)
        for delay in RELAY_GUARD_CHECKS_S:
            await _after(hass, delay + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "unconfirmed"
        assert t.turn_off_calls == 0                # never an action on an open state
        assert [c[1]["title"] for c in notify.call_args_list] == [RELAY_UNCONFIRMED_TITLE]


async def test_a_failing_turn_off_is_reported_not_fatal(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")

    async def failing():
        t.turn_off_calls += 1
        raise RuntimeError("service unavailable")

    t.async_underlying_entity_turn_off = failing
    with patch(NOTIFY) as notify:
        await _zero_demand_with_turn_on_in_flight(hass, handler)
        _relay(hass, A, "on")
        for delay in RELAY_GUARD_CHECKS_S:
            await _after(hass, delay + 1.0)
        assert t.turn_off_calls == 2
        assert t.prop_algorithm.relay_guard["state"] == "unconfirmed"
        assert [c[1]["title"] for c in notify.call_args_list] == [RELAY_UNCONFIRMED_TITLE]


async def test_unknown_state_is_never_a_confirmed_stop(hass):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    with patch(NOTIFY) as notify:
        await _zero_demand_with_turn_on_in_flight(hass, handler)
        _relay(hass, A, "unknown")
        for delay in RELAY_GUARD_CHECKS_S:
            await _after(hass, delay + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "unconfirmed" and t.turn_off_calls == 0
        assert notify.call_count == 1


async def test_thermostat_off_starts_the_follow_up(hass):
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.5
    await handler.control_heating(timestamp=object())           # heating
    _relay(hass, A, "on")
    t.vtherm_hvac_mode = "off"
    t.is_device_active = True
    await handler.control_heating(timestamp=None)
    assert handler._guard is not None


async def test_shedding_starts_the_follow_up(hass, freezer):
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.5
    _relay(hass, A, "off")
    with patch(NOTIFY):
        await handler.control_heating(timestamp=object())           # heating
        await _closing_sent(hass, A)                               # VTherm's turn_on of that cycle
        assert handler._relay_on_cmd.get(A) is not None and handler._guard is None
        t.is_overpowering_detected = True                          # VTherm sheds just after
        await handler.control_heating(timestamp=None)
        assert t.prop_algorithm.on_percent == 0.0 and handler._guard is not None
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, A, "on")                                      # the closing in flight lands
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert t.turn_off_calls == 1
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, A, "off")
        await _after(hass, RELAY_GUARD_CHECKS_S[1] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "confirmed"


async def test_a_stop_is_confirmed_when_the_last_closing_was_followed_by_a_state_change(hass, freezer):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    await _closing_sent(hass, A)
    freezer.tick(timedelta(seconds=1.0))
    _relay(hass, A, "on")                           # the closing landed long ago
    freezer.tick(timedelta(seconds=600.0))
    _relay(hass, A, "off")                          # VTherm's own cut, reported
    with patch(NOTIFY) as notify:
        handler._new_command(0.0)
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "confirmed"
        assert t.turn_off_calls == 0 and notify.call_count == 0


async def test_opening_commands_and_other_relays_are_not_closings(hass):
    t, handler = await _build(hass)
    await _closing_sent(hass, A, service="turn_off")
    await _closing_sent(hass, B)                    # not an underlying of this thermostat
    assert handler._relay_on_cmd == {}
    await _closing_sent(hass, A, service="select_option")   # vswitch command: a possible closing
    assert A in handler._relay_on_cmd


async def test_an_inverted_switch_closes_with_turn_off(hass):
    t, handler = await _build(hass)
    t.entry_infos["inverse_switch_command"] = True
    await _closing_sent(hass, A, service="turn_on")
    assert handler._relay_on_cmd == {}
    await _closing_sent(hass, A, service="turn_off")
    assert A in handler._relay_on_cmd


async def test_an_old_closing_never_acknowledged_is_no_proof(hass, freezer):
    """A closing sent 11 s (or 10 min) before the 0 % demand and never acknowledged is
    still unresolved: the old OFF state is no proof; a late ON is then caught by the follow-up."""
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    freezer.tick(timedelta(seconds=100.0))
    await _closing_sent(hass, A)
    freezer.tick(timedelta(seconds=11.0))
    with patch(NOTIFY) as notify:
        handler._new_command(0.0)
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "following"
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, A, "on")                       # the late acknowledgment of the old closing
        await _after(hass, RELAY_GUARD_CHECKS_S[1] + 1.0)
        assert t.turn_off_calls == 1
        freezer.tick(timedelta(seconds=1.0))
        _relay(hass, A, "off")
        await _after(hass, RELAY_GUARD_CHECKS_S[2] + 1.0)
        assert t.prop_algorithm.relay_guard["state"] == "confirmed" and notify.call_count == 0


async def test_an_old_closing_never_acknowledged_ends_unconfirmed(hass, freezer):
    t, handler = await _build(hass)
    _relay(hass, A, "off")
    freezer.tick(timedelta(seconds=100.0))
    await _closing_sent(hass, A)
    freezer.tick(timedelta(seconds=600.0))
    with patch(NOTIFY) as notify:
        handler._new_command(0.0)
        for delay in RELAY_GUARD_CHECKS_S:
            await _after(hass, delay + 1.0)
        g = t.prop_algorithm.relay_guard
        assert g["state"] == "unconfirmed" and g["observed"] == "unconfirmed" and t.turn_off_calls == 0
        message = notify.call_args[0][1]
        assert "after a request" in message and "of checks" in message      # real elapsed time, not a nominal 30 s


def _interleaved_turn_off(hass, t, handler, during):
    """turn_off of the underlyings that yields to the loop and runs ``during`` nested in it (the
    harshest case: a VTherm callback re-entering control_heating during the guard's own await;
    the separate-task case is test_control_heating_waits_for_a_guard_command_in_progress)."""
    async def turn_off():
        t.turn_off_calls += 1
        await asyncio.sleep(0)
        await during()
        await asyncio.sleep(0)
    t.async_underlying_entity_turn_off = turn_off


async def _relay_left_closed(hass, freezer, t, handler):
    _relay(hass, A, "off")
    await _zero_demand_with_turn_on_in_flight(hass, handler)
    freezer.tick(timedelta(seconds=1.0))
    _relay(hass, A, "on")


async def test_new_heating_during_the_turn_off_is_the_final_demand(hass, freezer):
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    await _relay_left_closed(hass, freezer, t, handler)
    sched = t.cycle_scheduler

    async def relight():
        t.target_temperature = 21.0                 # the user raises the setpoint meanwhile
        await handler.control_heating(timestamp=None)

    _interleaved_turn_off(hass, t, handler, relight)
    with patch(NOTIFY):
        n = len(sched.calls)
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        await hass.async_block_till_done()
    calls = sched.calls[n:]
    assert t.prop_algorithm.on_percent > 0.0
    assert calls and calls[-1][1] > 0.0, calls                 # the last scheduler demand is the heating
    assert not [c for c in calls if c[1] == 0.0], calls        # no stale 0 % from the old follow-up
    assert handler._guard is None and handler._guard_remove is None
    assert t.prop_algorithm.relay_guard["state"] == "cancelled"


async def test_safety_power_during_the_turn_off_cancels_without_zero(hass, freezer):
    t, handler = await _build(hass)
    await _relay_left_closed(hass, freezer, t, handler)
    sched = t.cycle_scheduler
    imposed = {"on": None}

    async def safety():
        imposed["on"] = 0.1

    _interleaved_turn_off(hass, t, handler, safety)
    with patch.object(FakeThermostat, "on_percent", new_callable=PropertyMock,
                      side_effect=lambda: imposed["on"] if imposed["on"] is not None else 0.0):
        n = len(sched.calls)
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
        assert not [c for c in sched.calls[n:] if c[1] == 0.0]
        assert handler._guard is None and handler._guard_remove is None
        assert t.prop_algorithm.relay_guard["state"] == "cancelled"
        await _after(hass, 600.0)
        assert t.turn_off_calls == 1


async def test_removal_during_the_turn_off(hass, freezer):
    t, handler = await _build(hass)
    await _relay_left_closed(hass, freezer, t, handler)
    sched = t.cycle_scheduler

    async def remove():
        handler.remove()

    _interleaved_turn_off(hass, t, handler, remove)
    n = len(sched.calls)
    await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
    assert sched.calls[n:] == [] and handler._guard is None and handler._guard_remove is None
    await _after(hass, 600.0)
    assert t.turn_off_calls == 1


async def test_a_new_follow_up_during_the_turn_off_is_left_alone(hass, freezer):
    """Relight then a new cut during the old follow-up's turn_off: the old callback neither sends
    0 % for the new demand, nor changes its diagnostic, nor arms a timer; the new follow-up runs."""
    t, handler = await _build(hass)
    await _relay_left_closed(hass, freezer, t, handler)
    sched = t.cycle_scheduler
    seen = {}

    async def relight_then_cut():
        handler._new_command(1.0)
        await _closing_sent(hass, A)
        handler._new_command(0.0)
        seen["guard"], seen["timer"] = handler._guard, handler._guard_remove

    _interleaved_turn_off(hass, t, handler, relight_then_cut)
    n = len(sched.calls)
    await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
    assert sched.calls[n:] == []
    assert handler._guard is seen["guard"] and handler._guard_remove is seen["timer"]
    assert handler._guard["attempts"] == 0 and t.prop_algorithm.relay_guard["state"] == "following"


async def test_several_relays_with_awaits(hass, freezer):
    t, handler = await _build(hass, relays=(A, B))
    t.target_temperature, t.current_temperature = 19.0, 18.85
    _relay(hass, A, "off")
    _relay(hass, B, "off")
    await _zero_demand_with_turn_on_in_flight(hass, handler, relays=(A, B))
    freezer.tick(timedelta(seconds=1.0))
    _relay(hass, A, "on")
    _relay(hass, B, "on")
    sched = t.cycle_scheduler

    async def turn_off():                           # one await per relay, heating arrives in between
        t.turn_off_calls += 1
        await asyncio.sleep(0)
        _relay(hass, A, "off")
        t.target_temperature = 21.0
        await handler.control_heating(timestamp=None)
        await asyncio.sleep(0)
        _relay(hass, B, "off")

    t.async_underlying_entity_turn_off = turn_off
    with patch(NOTIFY):
        n = len(sched.calls)
        await _after(hass, RELAY_GUARD_CHECKS_S[0] + 1.0)
    calls = sched.calls[n:]
    assert calls and calls[-1][1] > 0.0 and not [c for c in calls if c[1] == 0.0], calls


async def test_control_heating_waits_for_a_guard_command_in_progress(hass, freezer):
    """The scheduler command of control_heating is sent after the guard's commands, never in
    the middle of them."""
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    await _relay_left_closed(hass, freezer, t, handler)
    sched = t.cycle_scheduler
    order = []
    gate = asyncio.Event()

    async def turn_off():
        t.turn_off_calls += 1
        order.append("guard off start")
        await gate.wait()
        order.append("guard off end")

    t.async_underlying_entity_turn_off = turn_off
    orig = sched.start_cycle

    async def start_cycle(mode, on_percent, force=False, **kw):
        order.append(("scheduler", on_percent))
        await orig(mode, on_percent, force, **kw)

    sched.start_cycle = start_cycle
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=RELAY_GUARD_CHECKS_S[0] + 1.0))
    await asyncio.sleep(0)
    for _ in range(5):
        await asyncio.sleep(0)
    assert order == ["guard off start"]
    t.target_temperature = 21.0
    task = hass.async_create_task(handler.control_heating(timestamp=None))
    for _ in range(5):
        await asyncio.sleep(0)
    assert order == ["guard off start"]             # waiting for the guard command
    gate.set()
    await task
    await hass.async_block_till_done()
    assert order[1] == "guard off end" and order[-1][0] == "scheduler" and order[-1][1] > 0.0, order
    assert ("scheduler", 0.0) not in order


WAIT = "custom_components.vtherm_floorpredict.handler.RELAY_GUARD_COMMAND_WAIT_S"


async def _late_zero_restart(hass, freezer, t, handler):
    """The guard's forced 0 % start is held (a slow scheduler) until ``release`` is set."""
    sched = t.cycle_scheduler
    entered, release = asyncio.Event(), asyncio.Event()
    orig = sched.start_cycle

    async def start_cycle(mode, on_percent, force=False, **kw):
        if on_percent == 0.0 and asyncio.current_task() is handler._guard_task:
            entered.set()
            await release.wait()
        await orig(mode, on_percent, force, **kw)

    sched.start_cycle = start_cycle
    await _relay_left_closed(hass, freezer, t, handler)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=RELAY_GUARD_CHECKS_S[0] + 1.0))
    for _ in range(50):
        if entered.is_set():
            break
        await asyncio.sleep(0)
    assert entered.is_set()
    return sched, release


async def _with_clock(freezer, coro, limit_s=2.0):
    """Run ``coro`` while moving the frozen clock (the loop's timers follow it)."""
    task = asyncio.ensure_future(coro)
    moved = 0.0
    while not task.done() and moved < limit_s:
        freezer.tick(timedelta(seconds=0.01))
        moved += 0.01
        await asyncio.sleep(0)
    assert task.done(), "still waiting"
    return task.result()


async def test_timeout_the_old_zero_is_never_the_final_command(hass, freezer):
    """The wait of control_heating expires while the guard's 0 % start
    is still running; the 100 % demand is applied, then the old 0 % ends: the guard applies the
    latest demand again, once, and the follow-up of the new demand is untouched."""
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    with patch(WAIT, 0.05), patch(NOTIFY):
        sched, release = await _late_zero_restart(hass, freezer, t, handler)
        n = len(sched.calls)
        t.target_temperature = 21.0
        await _with_clock(freezer, handler.control_heating(timestamp=None))   # waits 0.05 s, then 100 %
        assert sched.calls[n:] and sched.calls[-1][1] == pytest.approx(1.0)
        assert handler._guard is None and handler._guard_busy is None   # no later wait on it
        release.set()
        await hass.async_block_till_done()
    calls = [c[1] for c in sched.calls[n:]]
    assert calls[-1] == pytest.approx(1.0), calls                # the latest demand is the final one
    assert calls.count(0.0) == 1 and len(calls) == 3, calls      # 100 %, old 0 %, 100 % again: no loop
    assert any(e["kind"] == "relay_guard_reconciled" for e in t.prop_algorithm.manager.events)
    assert handler._guard_task is None and handler._guard_remove is None
    await _after(hass, 600.0)
    assert [c[1] for c in sched.calls[n:]] == calls


async def test_timeout_a_stop_keeps_priority(hass, freezer):
    """Same, the latest demand being a stop: nothing is relit."""
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    with patch(WAIT, 0.05), patch(NOTIFY):
        sched, release = await _late_zero_restart(hass, freezer, t, handler)
        n = len(sched.calls)
        t.vtherm_hvac_mode = "off"
        offs = t.turn_off_calls
        await _with_clock(freezer, handler.control_heating(timestamp=None))
        release.set()
        await hass.async_block_till_done()
    assert all(c[1] == 0.0 for c in sched.calls[n:]), sched.calls[n:]
    assert t.turn_off_calls >= offs + 2                          # OFF path, then OFF applied again


async def test_timeout_then_removal_applies_nothing(hass, freezer):
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    with patch(WAIT, 0.05), patch(NOTIFY):
        sched, release = await _late_zero_restart(hass, freezer, t, handler)
        t.target_temperature = 21.0
        await _with_clock(freezer, handler.control_heating(timestamp=None))
        n = len(sched.calls)
        handler.remove()
        release.set()
        await hass.async_block_till_done()
    assert [c[1] for c in sched.calls[n:]] == [0.0]              # the old 0 % ends, nothing re-applied
    assert handler._guard is None and handler._guard_remove is None


async def test_reconciliation_is_bounded(hass, freezer):
    """New demands keep overlapping the guard's commands: at most RELAY_GUARD_MAX_RECONCILE
    re-applications, then an error in the log, no loop."""
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    sched = t.cycle_scheduler
    orig = sched.start_cycle

    async def start_cycle(mode, on_percent, force=False, **kw):
        if asyncio.current_task() is handler._guard_task:
            handler._command_seq += 1                          # a new command every time
        await orig(mode, on_percent, force, **kw)

    sched.start_cycle = start_cycle
    with patch(NOTIFY):
        await _relay_left_closed(hass, freezer, t, handler)
        t.target_temperature = 21.0
        await handler.control_heating(timestamp=None)
        handler._new_command(0.0)                               # a new cut: a new follow-up
        handler._guard_task = None
        g, gen = handler._guard, handler._command_gen
        t.target_temperature = 19.0
        n = len(sched.calls)
        with patch.object(FakeThermostat, "on_percent", new_callable=PropertyMock, return_value=1.0):
            await handler._guard_turn_off(g, gen)
    assert len(sched.calls[n:]) <= 1 + RELAY_GUARD_MAX_RECONCILE, sched.calls[n:]


async def _held_reapplication(hass, freezer, t, handler):
    """The guard's 0 % start is held beyond the wait; a 100 % demand is applied meanwhile; when the
    0 % ends, the guard's re-application of 100 % is held in its turn. Returns the scheduler and
    the release of the re-application."""
    sched, release_zero = await _late_zero_restart(hass, freezer, t, handler)
    held, release = asyncio.Event(), asyncio.Event()
    inner = sched.start_cycle

    async def start_cycle(mode, on_percent, force=False, **kw):
        if on_percent > 0.0 and asyncio.current_task() is handler._guard_task:
            held.set()
            await release.wait()
        await inner(mode, on_percent, force, **kw)

    sched.start_cycle = start_cycle
    t.target_temperature = 21.0
    await _with_clock(freezer, handler.control_heating(timestamp=None))      # 100 % after the wait
    release_zero.set()
    for _ in range(50):
        if held.is_set():
            break
        await asyncio.sleep(0)
    assert held.is_set()
    return sched, release


async def test_a_cut_during_the_reapplication_is_the_final_command(hass, freezer):
    """Review of the reconciliation: the guard re-applies 100 %; a newer 0 % demand is
    applied meanwhile, thermostat still in heat; the late 100 % ends: the 0 % is sent again."""
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    with patch(WAIT, 0.05), patch(NOTIFY):
        sched, release = await _held_reapplication(hass, freezer, t, handler)
        n = len(sched.calls)
        t.target_temperature = 18.0                 # the user lowers the setpoint: a cut, in heat
        await _with_clock(freezer, handler.control_heating(timestamp=None))
        assert t.prop_algorithm.on_percent == 0.0 and t.vtherm_hvac_mode == "heat"
        release.set()
        await hass.async_block_till_done()
    calls = [c[1] for c in sched.calls[n:]]
    assert calls[-1] == 0.0, calls                  # the latest demand is the final one
    assert calls == [0.0, 1.0, 0.0], calls          # cut, late re-application, cut sent again
    texts = [e["text"] for e in t.prop_algorithm.manager.events if e["kind"] == "relay_guard_reconciled"]
    assert texts and "(100 %)" in texts[0] and "(0 %)" in texts[-1], texts   # values really sent


async def test_no_heating_resent_after_a_shedding(hass, freezer):
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    with patch(WAIT, 0.05), patch(NOTIFY):
        sched, release = await _held_reapplication(hass, freezer, t, handler)
        n = len(sched.calls)
        t.is_overpowering_detected = True           # VTherm sheds during the re-application
        await _with_clock(freezer, handler.control_heating(timestamp=None))
        release.set()
        await hass.async_block_till_done()
    calls = [c[1] for c in sched.calls[n:]]
    assert calls[-1] == 0.0 and calls.count(1.0) == 1, calls   # only the late one, then 0 % again


async def test_heating_during_the_zero_then_cut_during_the_reapplication(hass, freezer):
    """Both directions in one sequence: 0 -> heating (old 0 % late), heating -> 0 (late 100 %)."""
    t, handler = await _build(hass)
    t.target_temperature, t.current_temperature = 19.0, 18.85
    with patch(WAIT, 0.05), patch(NOTIFY):
        sched, release = await _held_reapplication(hass, freezer, t, handler)
        first = [c[1] for c in sched.calls]
        assert first[-2:] == [1.0, 0.0], first      # 100 % after the wait, then the old 0 % ended
        t.target_temperature = 18.0
        await _with_clock(freezer, handler.control_heating(timestamp=None))
        release.set()
        await hass.async_block_till_done()
        t.target_temperature = 21.0                 # a later relight is normal, guard over
        await handler.control_heating(timestamp=None)
    assert sched.calls[-2][1] == 0.0 and sched.calls[-1][1] == 1.0
    assert handler._guard_busy is None and handler._guard_task is None
