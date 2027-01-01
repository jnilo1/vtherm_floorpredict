"""Temperature plateau with a live sensor, on the real VTherm.

In production (MQTT sensors of Zigbee2MQTT, recorder of a month) a message with an
unchanged temperature writes no new state: no ``state_changed`` event, ``last_reported`` not
advanced either. VTherm subscribes only to the state changes of the room sensor, so its
``last_temperature_measure`` (the date FloorPredict reads) stays at the last *different* value.
Here a transmission at an identical value is ``async_set`` with the same state and attributes and
no ``force_update``: Home Assistant fires no ``state_changed`` event for it, as in production.

VTherm has an option for this case, ``last_seen_temperature_sensor_entity_id``: a sensor whose state
changes at every message of the device (``sensor.therm_<room>_last_seen`` of Zigbee2MQTT, present
and live in production).
"""
from datetime import timedelta

import pytest

from custom_components.vtherm_floorpredict.floorpredict.observer import STALE_SENSOR_S

from .harness import CENTRAL, ROOM, build_house, restart_vtherm

SAFETY_DELAY_S = CENTRAL["safety_delay_min"] * 60.0
LAST_SEEN = "sensor.therm_chambre_last_seen"
SEND_S = 1800.0       # the room sensor: one message about every 30 min on a plateau
VALUE = 18.0


def _send_same_value(h, value: float = VALUE) -> None:
    """A message of the sensor with an unchanged temperature: no state change in HA."""
    assert h.hass.states.get(ROOM).state == f"{value:.2f}"
    h.hass.states.async_set(ROOM, f"{value:.2f}", {"unit_of_measurement": "°C", "device_class": "temperature"})


def _send_last_seen(h) -> None:
    ts = h.now
    from datetime import datetime, timezone

    h.hass.states.async_set(LAST_SEEN, datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds"),
                            {"device_class": "timestamp"})


async def _plateau(h, minutes: int, last_seen: bool):
    """The sensor keeps sending the same value every 30 min; the outdoor sensor every 10 min."""
    states, elapsed = [], 0.0
    while elapsed < minutes * 60.0:
        await h.advance(600.0, step=10.0)
        elapsed += 600.0
        h.set_outdoor(8.0)
        if elapsed % SEND_S == 0:
            _send_same_value(h)
            if last_seen:
                _send_last_seen(h)
        await h.settle()
        states.append((h.now, h.vtherm.safety_manager.is_safety_detected, h.algo.diagnostics()))
    return states


async def _house(hass, freezer, last_seen: bool):
    data = {"last_seen_temperature_sensor_entity_id": LAST_SEEN} if last_seen else None
    if last_seen:
        hass.states.async_set(LAST_SEEN, "2026-11-12T07:00:00+00:00", {"device_class": "timestamp"})
    h = await build_house(hass, freezer, room=VALUE, vtherm_data=data)
    h.set_room(VALUE)      # the last different value, dated now
    await h.settle()
    return h, h.now


async def test_identical_message_is_not_a_state_change(hass, freezer):
    """Premise of the scenarios: the message at an identical value leaves VTherm's date as it was."""
    h, t_read = await _house(hass, freezer, last_seen=False)
    await h.advance(SEND_S, step=10.0)
    _send_same_value(h)
    await h.settle()
    assert hass.states.get(ROOM).last_updated.timestamp() == pytest.approx(t_read, abs=1.0)
    assert h.vtherm.last_temperature_measure.timestamp() == pytest.approx(t_read, abs=1.0)


async def test_plateau_without_last_seen_ends_in_the_dead_sensor_policy(hass, freezer):
    """The limit of section 6.10, verified: messages every 30 min at the same value, yet FloorPredict
    sees the sensor stale beyond 90 min and dead beyond 180 min (safety delay of VTherm), and
    commands the safety power, exactly as for a sensor that stopped sending."""
    h, t_read = await _house(hass, freezer, last_seen=False)
    states = await _plateau(h, 240, last_seen=False)
    stale = [ts for ts, _s, d in states if d["sensor_stale"]]
    dead = [ts for ts, _s, d in states if d["sensor_dead"]]
    assert stale and STALE_SENSOR_S < stale[0] - t_read <= STALE_SENSOR_S + 600.0 + 1.0
    assert dead and SAFETY_DELAY_S < dead[0] - t_read <= SAFETY_DELAY_S + 600.0 + 1.0
    assert h.algo.calculated_on_percent == pytest.approx(CENTRAL["safety_default_on_percent"])
    # the measurement date is the last change of value, not the last message
    assert states[-1][2]["measurement_age_min"] >= 230.0


async def test_plateau_with_last_seen_keeps_the_sensor_alive(hass, freezer):
    """With VTherm's last seen option, each message advances VTherm's date (the contact): FloorPredict
    never declares the sensor dead on the plateau and VTherm's safety does not start either. The
    value keeps its own date: beyond 90 min it is stale, as before, since a message at an
    unchanged value does not establish a new temperature reading."""
    h, t_read = await _house(hass, freezer, last_seen=True)
    states = await _plateau(h, 600, last_seen=True)
    assert not any(d["sensor_dead"] for _ts, _s, d in states)
    assert not any(safety for _ts, safety, _d in states)
    assert all(d["contact_age_min"] <= SEND_S / 60.0 + 10.0 for _ts, _s, d in states)
    assert h.vtherm.last_temperature_measure.timestamp() > t_read + 9 * 3600.0
    # the value date is the last change: stale beyond 90 min, its age published
    stale = [ts for ts, _s, d in states if d["sensor_stale"]]
    assert stale and STALE_SENSOR_S < stale[0] - t_read <= STALE_SENSOR_S + 600.0 + 1.0
    assert states[-1][2]["measurement_age_min"] == pytest.approx((states[-1][0] - t_read) / 60.0, abs=0.2)
    assert h.algo.last_measurement_ts == pytest.approx(t_read, abs=1.0)
    # FloorPredict kept deciding on its model (no safety power)
    assert h.algo.calculated_on_percent != pytest.approx(CENTRAL["safety_default_on_percent"])


async def test_last_seen_adds_no_observation_of_the_same_value(hass, freezer):
    """0.4.7: the observations are dated by the value (the write of the temperature entity), not
    by the last message of the device.
    - A humidity message 0.127 s after the reading (08:26:25.988 and 08:26:26.115 on the second test room,
      ): one observation, at the reading (0.4.6 made a second one 0.127 s later).
    - On a plateau: no observation added by the messages at an unchanged value (one per
      message)."""
    h, _t = await _house(hass, freezer, last_seen=True)
    await h.advance(600.0, step=10.0)
    buf = h.algo.manager.learner.buffer
    value = VALUE + 0.02
    h.set_room(value)
    await h.settle()
    t_change = hass.states.get(ROOM).last_updated.timestamp()
    h.freezer.tick(timedelta(seconds=0.127))
    _send_last_seen(h)
    await h.settle()
    await h.advance(300.0, step=10.0)       # until the next call of the algorithm
    new = [(round(o[0] - t_change, 3), o[1]) for o in buf.obs if o[0] >= t_change - 1e-3]
    assert [d for d, _v in new] == [0.0] and new[0][1] == pytest.approx(value)
    n1 = len(buf.obs)
    for _ in range(4):
        await h.advance(SEND_S, step=10.0)
        _send_same_value(h, value)
        _send_last_seen(h)
        await h.settle()
    await h.advance(300.0, step=10.0)
    assert len(buf.obs) == n1
    # a new value is observed at its own date
    h.set_room(value + 0.01)
    await h.settle()
    t_next = hass.states.get(ROOM).last_updated.timestamp()
    await h.advance(60.0, step=10.0)
    assert [round(o[0] - t_next, 3) for o in buf.obs[n1:]] == [0.0]


# -- provenance of the value with the last seen option ----------

def _obs_since(h, ts):
    return [o for o in h.algo.manager.learner.buffer.obs if o[0] > ts]


async def _dated_reading(h, value):
    h.set_room(value)
    await h.settle()
    return h.hass.states.get(ROOM).last_updated.timestamp()


async def test_entity_loss_and_return_with_last_seen(hass, freezer):
    """The room entity becomes unavailable while the device keeps sending: no observation, the
    value keeps its date, the contact advances; the value back is observed at its own date."""
    h, _t = await _house(hass, freezer, last_seen=True)
    await h.advance(600.0, step=10.0)
    t1 = await _dated_reading(h, VALUE + 0.02)
    await h.advance(300.0, step=10.0)
    hass.states.async_set(ROOM, "unavailable")
    for _ in range(4):
        await h.advance(SEND_S, step=10.0)
        _send_last_seen(h)
        await h.settle()
    await h.advance(300.0, step=10.0)
    assert h.vtherm.current_temperature == pytest.approx(VALUE + 0.02)       # VTherm keeps its value
    assert _obs_since(h, t1 + 1e-3) == []
    d = h.algo.diagnostics()
    assert h.algo.last_measurement_ts == pytest.approx(t1, abs=1e-3) and d["contact_age_min"] <= 35.0
    assert d["sensor_stale"] and not d["sensor_dead"]
    t2 = await _dated_reading(h, VALUE + 0.05)
    await h.advance(60.0, step=10.0)
    assert [round(o[0] - t2, 3) for o in _obs_since(h, t1 + 1e-3)] == [0.0]
    assert not h.algo.diagnostics()["sensor_stale"]


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf"])
async def test_non_finite_values_with_last_seen(hass, freezer, bad):
    """VTherm rejects a non-finite value and keeps its previous one: FloorPredict gives it no new date."""
    h, _t = await _house(hass, freezer, last_seen=True)
    await h.advance(600.0, step=10.0)
    t1 = await _dated_reading(h, VALUE + 0.02)
    await h.advance(600.0, step=10.0)
    hass.states.async_set(ROOM, bad, {"unit_of_measurement": "°C", "device_class": "temperature"})
    _send_last_seen(h)
    await h.settle()
    await h.advance(300.0, step=10.0)
    assert h.vtherm.current_temperature == pytest.approx(VALUE + 0.02)
    assert _obs_since(h, t1 + 1e-3) == []
    assert h.algo.last_measurement_ts == pytest.approx(t1, abs=1e-3)


async def _silence(h, minutes):
    for _ in range(minutes // 10):
        await h.advance(600.0, step=10.0)
        h.set_outdoor(8.0)
        await h.settle()


async def test_real_silence_then_contact_only_with_last_seen(hass, freezer):
    """No message at all: dead beyond 180 min, as without the option. A contact alone ends the
    degraded mode as "contact restored", without a new temperature: no observation, still stale;
    the next temperature is observed at its date."""
    from unittest.mock import patch

    from custom_components.vtherm_floorpredict.messages import TEXTS
    DEGRADED_TITLE, DEGRADED_END_TITLE = TEXTS["en"]["degraded_title"], TEXTS["en"]["degraded_end_title"]

    notify = patch("custom_components.vtherm_floorpredict.handler.persistent_notification.async_create").start()
    h, _t = await _house(hass, freezer, last_seen=True)
    t1 = h.algo.last_measurement_ts
    await _silence(h, 200)
    assert h.algo.diagnostics()["sensor_dead"]
    n = len(h.algo.manager.learner.buffer.obs)
    _send_last_seen(h)
    await h.settle()
    await h.advance(150.0, step=10.0)
    d = h.algo.diagnostics()
    assert not d["sensor_dead"] and h.algo.degraded_end_kind == "contact"
    assert d["sensor_stale"] and len(h.algo.manager.learner.buffer.obs) == n
    assert h.algo.last_measurement_ts == pytest.approx(t1, abs=1e-3)
    titles = [c[1]["title"] for c in notify.call_args_list]
    assert titles == [DEGRADED_TITLE, DEGRADED_END_TITLE]
    assert "contact with the device restored" in notify.call_args_list[-1][0][1]
    events = [e for e in h.algo.manager.events if e["kind"] == "degraded_end"]
    assert events and "contact with the device back" in events[-1]["text"]
    t2 = await _dated_reading(h, VALUE + 0.03)
    await h.advance(60.0, step=10.0)
    assert [o[0] for o in h.algo.manager.learner.buffer.obs[n:]] == [pytest.approx(t2, abs=1e-3)]
    patch.stopall()


async def test_degraded_restart_with_last_seen(hass, freezer):
    """Degraded episode across a restart, with the option: the cached value republished at start is
    not a new reading (it keeps the date of the last observation); a contact alone ends the
    episode, without an observation."""
    h, _t = await _house(hass, freezer, last_seen=True)
    await h.advance(600.0, step=10.0)
    t1 = await _dated_reading(h, VALUE + 0.02)
    await h.advance(60.0, step=10.0)
    await _silence(h, 200)
    assert h.algo.diagnostics()["sensor_dead"]

    def republish():
        h.set_room(VALUE + 0.02)        # cached value, new last_updated
        h.set_outdoor(8.0)

    await restart_vtherm(h, republish=republish)
    restart = h.now
    await h.advance(5.0, step=1.0)
    assert h.algo.diagnostics()["sensor_dead"] and h.algo.diagnostics()["degraded_restart_hold"]
    assert h.algo.last_measurement_ts == pytest.approx(t1, abs=1e-3)
    await h.advance(600.0, step=10.0)
    _send_last_seen(h)
    await h.settle()
    await h.advance(150.0, step=10.0)
    d = h.algo.diagnostics()
    assert not d["sensor_dead"] and h.algo.degraded_end_kind == "contact" and d["sensor_stale"]
    assert [o for o in h.algo.manager.learner.buffer.obs if o[0] >= restart - 5.0] == []
    assert h.algo.last_measurement_ts == pytest.approx(t1, abs=1e-3)


# -- reload with a known temperature (reload) -------------

@pytest.mark.parametrize("last_seen", [False, True], ids=["without_last_seen", "with_last_seen"])
async def test_reload_with_a_known_temperature_adds_no_observation(hass, freezer, last_seen):
    """The thermostat is reloaded (configuration change) while its room sensor already holds a value:
    VTherm starts and calls calculate() directly (recalculate) before the handler reads the dates.
    0.4.7 observed the current value dated at the reload. Observations compared by date and value,
    the observer's date and the freshness checked; then a contact alone adds nothing and the next real
    change is observed once, at its date."""
    h, _t = await _house(hass, freezer, last_seen=last_seen)
    await h.advance(600.0, step=10.0)
    t1 = await _dated_reading(h, VALUE + 0.04)
    await h.advance(900.0, step=10.0)
    before = [list(o) for o in h.algo.manager.learner.buffer.obs]
    assert before[-1] == [pytest.approx(t1, abs=1e-3), pytest.approx(VALUE + 0.04)]
    if last_seen:
        _send_last_seen(h)                                  # a contact after the reading
        await h.settle()
    await restart_vtherm(h)                                 # reload, the sensor keeps its value
    reload_ts = h.now
    for _ in range(3):                                      # more direct calls of VTherm
        h.vtherm.recalculate()
    await h.advance(30.0, step=1.0)
    a = h.algo
    after = [list(o) for o in a.manager.learner.buffer.obs]
    assert [o for o in after if o[0] >= reload_ts - 5.0] == []
    assert after[: len(before)] == before and len(after) == len(before)
    assert a.controller.observer.state.last_obs_ts == pytest.approx(t1, abs=1e-3)
    assert a.last_measurement_ts == pytest.approx(t1, abs=1e-3) and a.value_date_source == "entity"
    assert not a.diagnostics()["sensor_stale"]
    if last_seen:
        _send_last_seen(h)                                  # a contact alone: nothing observed
        await h.settle()
        await h.advance(150.0, step=10.0)
        assert len(a.manager.learner.buffer.obs) == len(before)
        assert a.contact_ts > a.last_measurement_ts
    t2 = await _dated_reading(h, VALUE + 0.01)
    await h.advance(60.0, step=10.0)
    new = [(round(o[0] - t2, 3), o[1]) for o in a.manager.learner.buffer.obs[len(before):]]
    assert new == [(0.0, pytest.approx(VALUE + 0.01))]
