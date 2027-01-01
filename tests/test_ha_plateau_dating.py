"""Two dates of the indoor sensor, HA part: the handler reads the contact from VTherm
(``last_temperature_measure``) and dates the value VTherm passes (``current_temperature``) by the
write of the temperature entity holding exactly that value (a date belongs to a value; an unreadable or non-finite
entity never gives a recent date to an
old temperature; unknown date = no observation, no resume, stale)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.vtherm_floorpredict import vtherm_access

from .fakes.runtime import FakeScheduler
from .test_ha_handler import _build

ROOM = "sensor.therm_chambre_temperature"
LAST_SEEN = "sensor.therm_chambre_last_seen"


def _set_room(hass, value: str, when: datetime) -> None:
    hass.states.async_set(ROOM, value, {"unit_of_measurement": "°C"}, timestamp=when.timestamp())


async def _house(hass, last_seen=True):
    t, handler = await _build(hass, power=595, scheduler=FakeScheduler(), entry_options={})
    t._temp_sensor_entity_id = ROOM
    t._last_seen_temp_sensor_entity_id = LAST_SEEN if last_seen else None
    return t, handler, t.prop_algorithm


def _obs(algo):
    return list(algo.manager.learner.buffer.obs)


async def test_value_date_from_the_entity_contact_from_vtherm(hass):
    t, handler, algo = await _house(hass)
    now = datetime.now(timezone.utc)
    changed, seen = now - timedelta(minutes=140), now - timedelta(minutes=10)
    _set_room(hass, "18.84", changed)
    t.current_temperature = 18.84
    t.last_temperature_measure = seen          # advanced by the last seen option
    await handler.control_heating(timestamp=object())
    assert algo.last_measurement_ts == pytest.approx(changed.timestamp(), abs=0.01)
    assert algo.last_contact_ts == pytest.approx(seen.timestamp(), abs=0.01)
    d = algo.diagnostics()
    assert d["measurement_age_min"] == pytest.approx(140.0, abs=0.2)
    assert d["contact_age_min"] == pytest.approx(10.0, abs=0.2)
    assert d["sensor_stale"] and not d["sensor_dead"] and d["value_date_source"] == "entity"


async def test_a_date_belongs_to_its_value(hass):
    """The entity holds a newer value than VTherm passes (not taken yet, or rejected): the value in
    use keeps its own date; no date is made from two desynchronised sources."""
    t, handler, algo = await _house(hass)
    now = datetime.now(timezone.utc)
    t1, t2 = now - timedelta(minutes=30), now - timedelta(seconds=1)
    _set_room(hass, "18.85", t1)
    t.current_temperature, t.last_temperature_measure = 18.85, t1
    handler._note_measurement(algo)
    assert algo.last_measurement_ts == pytest.approx(t1.timestamp(), abs=0.01)
    _set_room(hass, "18.90", t2)
    t.last_temperature_measure = now - timedelta(minutes=5)      # a contact in between
    handler._note_measurement(algo)
    assert algo.last_measurement_ts == pytest.approx(t1.timestamp(), abs=0.01)
    t.current_temperature, t.last_temperature_measure = 18.90, t2
    handler._note_measurement(algo)
    assert algo.last_measurement_ts == pytest.approx(t2.timestamp(), abs=0.01)


@pytest.mark.parametrize("state", ["unavailable", "unknown", "nan", "inf", "-inf", None])
async def test_unreadable_entity_keeps_the_date_of_the_value(hass, state):
    """18.85 degC dated, then the entity becomes
    unreadable (or non-finite, rejected by VTherm) while contacts go on: the value keeps its date
    and no observation is added."""
    t, handler, algo = await _house(hass)
    now = datetime.now(timezone.utc)
    t1 = now - timedelta(minutes=40)
    _set_room(hass, "18.85", t1)
    t.current_temperature, t.last_temperature_measure = 18.85, t1
    await handler.control_heating(timestamp=object())
    n = len(_obs(algo))
    assert n >= 1 and _obs(algo)[-1][0] == pytest.approx(t1.timestamp(), abs=0.01)
    if state is None:
        hass.states.async_remove(ROOM)
    else:
        hass.states.async_set(ROOM, state)
    t.last_temperature_measure = now                               # contact of the device
    await handler.control_heating(timestamp=object())
    assert algo.last_measurement_ts == pytest.approx(t1.timestamp(), abs=0.01)
    assert algo.last_contact_ts == pytest.approx(now.timestamp(), abs=0.01)
    assert len(_obs(algo)) == n
    assert vtherm_access.temperature_reading(hass, t)[0] == "unreadable"


@pytest.mark.parametrize("state", ["unavailable", "nan"])
async def test_no_established_date_means_unknown(hass, state):
    """No value dated yet (start, entity unreadable): the date is unknown, not now and not the
    contact: no observation, stale, no age."""
    t, handler, algo = await _house(hass)
    now = datetime.now(timezone.utc)
    hass.states.async_set(ROOM, state)
    t.current_temperature, t.last_temperature_measure = 18.85, now
    n = len(_obs(algo))
    await handler.control_heating(timestamp=object())
    d = algo.diagnostics()
    assert algo.last_measurement_ts is None and d["value_date_source"] == "unknown"
    assert d["sensor_stale"] and d["measurement_age_min"] is None and not d["sensor_dead"]
    assert len(_obs(algo)) == n


async def test_vtherm_date_only_when_contact_and_measurement_are_the_same(hass):
    """Entity unknowable (no id): VTherm's date stands for the value only if the last seen option
    is known to be off; otherwise unknown."""
    t, handler, algo = await _house(hass)
    measured = datetime.now(timezone.utc) - timedelta(minutes=20)
    t._temp_sensor_entity_id = None
    t.last_temperature_measure = measured
    t._last_seen_temp_sensor_entity_id = None
    handler._note_measurement(algo)
    assert algo.last_measurement_ts == pytest.approx(measured.timestamp()) and algo.value_date_source == "vtherm"
    t._last_seen_temp_sensor_entity_id = LAST_SEEN
    handler._note_measurement(algo)
    assert algo.last_measurement_ts is None and algo.value_date_source == "unknown"
    del t._last_seen_temp_sensor_entity_id
    handler._note_measurement(algo)
    assert algo.last_measurement_ts is None and algo.value_date_source == "unknown"


def test_temperature_reading_is_defensive(hass):
    room = SimpleNamespace(_temp_sensor_entity_id=ROOM)
    assert vtherm_access.temperature_reading(None, room)[0] == "unsupported"
    assert vtherm_access.temperature_reading(hass, SimpleNamespace())[0] == "unsupported"
    assert vtherm_access.temperature_reading(hass, SimpleNamespace(_temp_sensor_entity_id=42))[0] == "unsupported"
    assert vtherm_access.temperature_reading(hass, room) == ("unreadable", None, None)
    for bad in ("nan", "inf", "-inf", "NaN", "abc"):
        hass.states.async_set(ROOM, bad)
        assert vtherm_access.temperature_reading(hass, room) == ("unreadable", None, None), bad
    hass.states.async_set(ROOM, "18.5")
    status, value, ts = vtherm_access.temperature_reading(hass, room)
    assert status == "ok" and value == 18.5 and ts == pytest.approx(hass.states.get(ROOM).last_updated.timestamp())
    assert vtherm_access.last_seen_configured(SimpleNamespace()) is None
    assert vtherm_access.last_seen_configured(SimpleNamespace(_last_seen_temp_sensor_entity_id=None)) is False
    assert vtherm_access.last_seen_configured(SimpleNamespace(_last_seen_temp_sensor_entity_id=LAST_SEEN)) is True


async def test_both_sources_unavailable_then_a_dated_value(hass):
    """Through the handler: no VTherm date and an unreadable entity, several calls: unknown, no
    observation, stale; then a readable value VTherm passes, with its VTherm date: one observation."""
    t, handler, algo = await _house(hass)
    algo.last_contact_ts = algo.last_measurement_ts = None
    hass.states.async_set(ROOM, "unavailable")
    t.current_temperature, t.last_temperature_measure = 18.85, None
    n = len(_obs(algo))
    for _ in range(3):
        await handler.control_heating(timestamp=object())
        d = algo.diagnostics()
        assert algo.value_date_source == "unknown" and algo.last_contact_ts is None
        assert d["sensor_stale"] and not d["sensor_dead"] and len(_obs(algo)) == n
    now = datetime.now(timezone.utc)
    _set_room(hass, "18.85", now)
    t.last_temperature_measure = now
    await handler.control_heating(timestamp=object())
    await handler.control_heating(timestamp=object())
    assert [o[0] for o in _obs(algo)[n:]] == [pytest.approx(now.timestamp(), abs=0.01)]
    assert not algo.diagnostics()["sensor_stale"]


async def test_no_date_at_all_with_the_option_off_is_unknown_under_the_handler(hass):
    """0.4.8: the historical path (value dated at the call) is never taken
    under the handler; with no date from VTherm and none established, the date is unknown."""
    t, handler, algo = await _house(hass, last_seen=False)
    t._temp_sensor_entity_id = None
    t.last_temperature_measure = None
    handler._note_measurement(algo)
    assert algo.value_date_source == "unknown" and algo.last_measurement_ts is None
    # a date already established is kept
    algo.set_value_date(1000.0, "vtherm")
    handler._note_measurement(algo)
    assert algo.last_measurement_ts == 1000.0 and algo.value_date_source == "vtherm"


async def test_reload_with_a_known_temperature_adds_no_observation(hass):
    """A thermostat reloaded with its saved state
    while the room temperature is already known. VTherm calls calculate() directly (recalculate)
    before the handler's first control call: no observation may be dated at those calls, in the
    buffer or in the observer; the provenance stays unknown through the loading of the state.
    Since the dates are read at every calculation (``measurement_probe``), the direct
    calls already date the value from the entity: same value, same date as the last observation
    saved, nothing is added; the next real change is observed once."""
    from custom_components.vtherm_floorpredict.handler import FloorPredictHandler
    from .fakes.runtime import FakeScheduler as Sched, FakeThermostat

    t, handler, algo = await _house(hass)
    now = datetime.now(timezone.utc)
    t1 = now - timedelta(minutes=40)
    _set_room(hass, "18.85", t1)
    t.current_temperature, t.last_temperature_measure = 18.85, t1
    await handler.control_heating(timestamp=object())
    t2 = now - timedelta(minutes=10)
    _set_room(hass, "18.80", t2)
    t.current_temperature, t.last_temperature_measure = 18.80, t2
    await handler.control_heating(timestamp=object())
    saved_obs = list(algo.manager.learner.buffer.obs)
    assert saved_obs[-1] == [pytest.approx(t2.timestamp(), abs=0.01), 18.80]
    await handler._store.save_now(algo)
    handler.remove()

    # reload: a new handler and algorithm, the temperature already known, contacts newer
    r = FakeThermostat(hass, scheduler=Sched())
    r._temp_sensor_entity_id, r._last_seen_temp_sensor_entity_id = ROOM, LAST_SEEN
    r.current_temperature, r.last_temperature_measure = 18.80, now
    h2 = FloorPredictHandler(r)
    h2.init_algorithm()
    a2 = r.prop_algorithm
    await h2.async_added_to_hass()                      # saved state loaded
    obs_ts = a2.controller.observer.state.last_obs_ts
    assert a2.value_date_source == "unknown" and a2.last_measurement_ts is None   # nothing read yet
    for _ in range(3):                                  # VTherm's direct calls, before any control call
        a2.calculate(19.5, 18.80, 5.0, hvac_mode="heat")
    # the defect of 0.4.7: an observation of 18.80 dated at the call, in the buffer and the observer
    assert a2.manager.learner.buffer.obs == saved_obs
    assert a2.controller.observer.state.last_obs_ts == obs_ts
    # the value has the date of its entity, not the date of the call
    assert a2.last_measurement_ts == pytest.approx(t2.timestamp(), abs=0.01) and a2.value_date_source == "entity"
    await h2.control_heating(timestamp=object())        # the handler's call: same value, same date
    assert a2.manager.learner.buffer.obs == saved_obs
    assert a2.last_measurement_ts == pytest.approx(t2.timestamp(), abs=0.01) and a2.value_date_source == "entity"
    t3 = now + timedelta(seconds=30)
    _set_room(hass, "18.76", t3)
    r.current_temperature, r.last_temperature_measure = 18.76, t3
    await h2.control_heating(timestamp=object())
    assert [(round(o[0], 2), o[1]) for o in a2.manager.learner.buffer.obs[len(saved_obs):]] == [(round(t3.timestamp(), 2), 18.76)]
    h2.remove()
