"""Alert of the degraded mode (dead-sensor policy),
one local persistent notification per thermostat, created when the policy starts,
updated when a usable measurement comes back, never repeated at each recalculation; start and end
events in the journal and on the bus; no effect on the command or the learning."""
from datetime import datetime, timezone
from unittest.mock import patch

from homeassistant.util import dt as dt_util
from homeassistant.core import callback
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vtherm_floorpredict.const import (
    CONF_BACKUP_MILD_CUT,
    CONF_BACKUP_OUTDOOR_DURATION_H,
    CONF_BACKUP_OUTDOOR_MAX_AGE_H,
    CONF_BACKUP_OUTDOOR_MIN_C,
    CONF_POWER_W,
    CONF_TARGET_VTHERM,
    DEFAULT_OPTIONS,
    DOMAIN,
    EVENT_FLOORPREDICT,
)
from custom_components.vtherm_floorpredict.factory import FloorPredictHandlerFactory
from custom_components.vtherm_floorpredict.messages import TEXTS

from .fakes.runtime import FakeScheduler, FakeThermostat

DEGRADED_TITLE, DEGRADED_END_TITLE = TEXTS["fr"]["degraded_title"], TEXTS["fr"]["degraded_end_title"]

T0 = 1_800_000_000.0
DELAY_S = 180 * 60.0
NOTIFY = "custom_components.vtherm_floorpredict.handler.persistent_notification.async_create"


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def _dt(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc)


async def _build(hass, with_entries=True, options=None, language="fr"):
    hass.config.language = language
    if with_entries:
        MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={**DEFAULT_OPTIONS, **(options or {})}, title="FloorPredict defaults").add_to_hass(hass)
        MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-uid_bureau",
                        data={CONF_TARGET_VTHERM: "uid_bureau", CONF_POWER_W: 880}).add_to_hass(hass)
    sched = FakeScheduler()
    t = FakeThermostat(hass, scheduler=sched, cycle_min=30,
                       entry_infos={"safety_delay_min": 180, "safety_default_on_percent": 0.1})
    handler = FloorPredictHandlerFactory().create(t)
    t._algo_handler = handler
    handler.init_algorithm()
    handler.on_scheduler_ready(sched)
    await handler.async_added_to_hass()
    clock = Clock(T0)
    t.prop_algorithm._clock = clock
    t.target_temperature, t.current_temperature, t.current_outdoor_temperature = 19.0, 18.85, 8.0
    return t, handler, clock


async def _call(hass, t, handler, clock, at, measured_at=None, mode="heat"):
    clock.t = T0 + at
    if measured_at is not None:
        t.last_temperature_measure = _dt(T0 + measured_at)
    t.vtherm_hvac_mode = mode
    await handler.control_heating(timestamp=object())
    await hass.async_block_till_done()


async def test_one_alert_per_degraded_episode(hass):
    events = []
    hass.bus.async_listen(EVENT_FLOORPREDICT, callback(lambda e: events.append(e.data)))
    t, handler, clock = await _build(hass)
    with patch(NOTIFY) as notify:
        await _call(hass, t, handler, clock, 0.0, measured_at=0.0)            # fresh: heating
        assert notify.call_count == 0
        await _call(hass, t, handler, clock, DELAY_S + 60.0)                   # dead: alert
        assert notify.call_count == 1
        args, kwargs = notify.call_args
        assert kwargs["title"] == DEGRADED_TITLE
        assert kwargs["notification_id"] == f"{DOMAIN}_degraded_uid_bureau"
        message = args[1]
        assert "Bureau" in message and "10 %" in message and "confort n'est plus garanti" in message
        assert "3 h 01 min" in message                                         # age of the last measurement
        assert "panne" in message                                              # not asserted as a failure
        # prolonged degraded mode: recalculations, OFF and back, no new notification
        for k in range(1, 30):
            await _call(hass, t, handler, clock, DELAY_S + 60.0 + k * 120.0)
        await _call(hass, t, handler, clock, DELAY_S + 4000.0, mode="off")
        await _call(hass, t, handler, clock, DELAY_S + 4200.0, mode="heat")
        assert notify.call_count == 1
        # a usable measurement: the same notification is updated with the end, once
        await _call(hass, t, handler, clock, DELAY_S + 5000.0, measured_at=DELAY_S + 4990.0)
        assert notify.call_count == 2
        args, kwargs = notify.call_args
        assert kwargs["title"] == DEGRADED_END_TITLE and kwargs["notification_id"] == f"{DOMAIN}_degraded_uid_bureau"
        await _call(hass, t, handler, clock, DELAY_S + 5200.0, measured_at=DELAY_S + 5190.0)
        assert notify.call_count == 2
        # a new episode later: a new start alert, same notification id
        await _call(hass, t, handler, clock, 2 * DELAY_S + 5300.0)
        assert notify.call_count == 3 and notify.call_args[1]["title"] == DEGRADED_TITLE
    kinds = [e["type"] for e in events]
    assert kinds == ["degraded_start", "degraded_end", "degraded_start"]
    diag = t.prop_algorithm.diagnostics()
    assert diag["sensor_dead"] and diag["degraded_since_iso"] and diag["degraded_last_measurement_iso"]
    journal = [e["kind"] for e in t.prop_algorithm.manager.events]
    assert journal.count("degraded_start") == 2 and journal.count("degraded_end") == 1


async def test_alert_after_a_restart_is_not_duplicated(hass):
    t, handler, clock = await _build(hass)
    with patch(NOTIFY) as notify:
        await _call(hass, t, handler, clock, 0.0, measured_at=0.0)
        await _call(hass, t, handler, clock, DELAY_S + 60.0)
        assert notify.call_count == 1
        # Home Assistant restarts: its notifications are not kept; the new handler notifies once
        t2, handler2, clock2 = await _build(hass, with_entries=False)
        t2.last_temperature_measure = t.last_temperature_measure
        for k in range(5):
            await _call(hass, t2, handler2, clock2, DELAY_S + 600.0 + k * 120.0)
        assert notify.call_count == 2
        assert {c[1]["notification_id"] for c in notify.call_args_list} == {f"{DOMAIN}_degraded_uid_bureau"}


async def test_shedding_during_the_degraded_mode_sends_nothing_new(hass):
    t, handler, clock = await _build(hass)
    with patch(NOTIFY) as notify:
        await _call(hass, t, handler, clock, 0.0, measured_at=0.0)
        await _call(hass, t, handler, clock, DELAY_S + 60.0)
        t.is_overpowering_detected = True
        await _call(hass, t, handler, clock, DELAY_S + 300.0)
        t.is_overpowering_detected = False
        await _call(hass, t, handler, clock, DELAY_S + 600.0)
        assert notify.call_count == 1


async def test_the_alert_changes_neither_the_command_nor_the_learning(hass):
    async def scenario(alert: bool):
        t, handler, clock = await _build(hass, with_entries=False)
        if not alert:
            handler._update_degraded_alert = lambda algo: None
        out = []
        for at, measured in ((0.0, 0.0), (900.0, 900.0), (1800.0, None), (DELAY_S + 1000.0, None),
                             (DELAY_S + 3000.0, None), (DELAY_S + 3600.0, DELAY_S + 3590.0), (DELAY_S + 5400.0, None)):
            await _call(hass, t, handler, clock, at, measured_at=measured)
            out.append((t.prop_algorithm.on_percent, t.prop_algorithm.decisions))
        return out, [tuple(x) for x in t.prop_algorithm.manager.learner.buffer.excl]

    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS), title="FloorPredict defaults").add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-uid_bureau",
                    data={CONF_TARGET_VTHERM: "uid_bureau", CONF_POWER_W: 880}).add_to_hass(hass)
    with patch(NOTIFY):
        with_alert = await scenario(True)
        without = await scenario(False)
    assert with_alert == without


# -- outdoor temperature, reminder, languages -------------------

HOUR = 3600.0
MILD = {CONF_BACKUP_MILD_CUT: True, CONF_BACKUP_OUTDOOR_DURATION_H: 24, CONF_BACKUP_OUTDOOR_MAX_AGE_H: 3}


async def _dead_in_frost(hass, language="fr", outdoor=9.0, options=MILD):
    """A silent room sensor in frost, 25 h of outdoor history at ``outdoor``."""
    t, handler, clock = await _build(hass, options=options, language=language)
    t.requested_preset = "frost"
    algo = t.prop_algorithm
    await _call(hass, t, handler, clock, 0.0, measured_at=0.0)
    for k in range(51):
        clock.t = T0 + k * HOUR / 2
        algo.backup.observe(outdoor, clock.t, clock.t)
    return t, handler, clock, algo


async def test_cold_during_the_mild_cut_restores_the_backup_and_alerts_at_once(hass):
    events = []
    hass.bus.async_listen(EVENT_FLOORPREDICT, callback(lambda e: events.append(e.data)))
    with patch(NOTIFY) as notify:
        t, handler, clock, algo = await _dead_in_frost(hass)
        await _call(hass, t, handler, clock, 25 * HOUR)
        assert t.cycle_scheduler.calls[-1][1] == 0.0 and algo.backup_reason == "mild"
        assert "ne chauffe pas" in notify.call_args[0][1] and "10 %" in notify.call_args[0][1] and "9,0 °C" in notify.call_args[0][1]
        algo.backup.observe(4.9, T0 + 25.2 * HOUR, T0 + 25.2 * HOUR)
        await _call(hass, t, handler, clock, 25.2 * HOUR)
        assert t.cycle_scheduler.calls[-1] == ("heat", 0.1, True)               # the cycle restarts now
        assert notify.call_count == 2 and notify.call_args[1]["title"] == TEXTS["fr"]["degraded_cold_title"]
        # around the threshold: no second cold alert before the outdoor temperature is 1 degC above it
        for k, value in enumerate((5.1, 4.8, 5.4, 4.7)):
            at = (25.4 + 0.2 * k) * HOUR
            algo.backup.observe(value, T0 + at, T0 + at)
            await _call(hass, t, handler, clock, at)
        assert notify.call_count == 2
        for at, value in ((26.4 * HOUR, 6.1), (26.6 * HOUR, 4.0)):
            algo.backup.observe(value, T0 + at, T0 + at)
            await _call(hass, t, handler, clock, at)
        assert notify.call_count == 3
    assert [(e["type"], e["fallback_power"], e["outdoor_temperature"], e["cold"]) for e in events] == [
        ("degraded_start", 0.0, 9.0, False), ("degraded_cold", 0.1, 4.9, True), ("degraded_cold", 0.1, 4.0, True)]
    kinds = [e["kind"] for e in algo.manager.events]
    assert kinds.count("backup_power") == 2                                      # to 0 %, then back


async def test_daily_reminder_only_while_heating_is_asked(hass):
    with patch(NOTIFY) as notify:
        t, handler, clock, _algo = await _dead_in_frost(hass, options=None)
        await _call(hass, t, handler, clock, 25 * HOUR)
        assert notify.call_count == 1 and "10 %" in notify.call_args[0][1]
        await _call(hass, t, handler, clock, 48.9 * HOUR)
        assert notify.call_count == 1
        await _call(hass, t, handler, clock, 49.1 * HOUR, mode="off")
        assert notify.call_count == 1
        await _call(hass, t, handler, clock, 49.2 * HOUR)
        assert notify.call_count == 2 and "toujours aucune mesure" in notify.call_args[0][1]
        assert "inconnue" in notify.call_args[0][1]                             # outdoor reading too old
        await _call(hass, t, handler, clock, 60 * HOUR)
        assert notify.call_count == 2


async def test_the_notifications_follow_the_language_of_home_assistant(hass):
    with patch(NOTIFY) as notify:
        t, handler, clock, _algo = await _dead_in_frost(hass, language="de")     # neither: English
        await _call(hass, t, handler, clock, 25 * HOUR)
        text = notify.call_args[0][1]
        assert notify.call_args[1]["title"] == TEXTS["en"]["degraded_title"]
        assert "is not heating" in text and "9.0 °C" in text and "18.9 °C" in text and "pipes" in text


def test_both_languages_have_the_same_keys_and_placeholders():
    import string

    fields = lambda text: {name for _t, name, _f, _c in string.Formatter().parse(text) if name}
    assert TEXTS["fr"].keys() == TEXTS["en"].keys()
    for key in TEXTS["fr"]:
        assert fields(TEXTS["fr"][key]) == fields(TEXTS["en"][key]), key


async def test_every_outdoor_reading_enters_the_history_even_off(hass, freezer):
    """The outdoor sensor is followed between two calculations and in OFF; the option set in the
    entry reaches the policy."""
    hass.states.async_set("sensor.out", "9.0")
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={**DEFAULT_OPTIONS, **MILD, CONF_BACKUP_OUTDOOR_MIN_C: 6.0}).add_to_hass(hass)
    t = FakeThermostat(hass, scheduler=FakeScheduler(), cycle_min=30, entry_infos={CONF_POWER_W: 880})
    t._ext_temp_sensor_entity_id, t.vtherm_hvac_mode = "sensor.out", "off"
    handler = FloorPredictHandlerFactory().create(t)
    t._algo_handler = handler
    handler.init_algorithm()
    await handler.async_added_to_hass()
    t.prop_algorithm._clock = lambda: dt_util.utcnow().timestamp()        # frozen time
    policy = t.prop_algorithm.backup
    assert policy.config.mild_cut and policy.config.outdoor_min_c == 6.0
    freezer.tick(60.0)
    hass.states.async_set("sensor.out", "7.0")
    await hass.async_block_till_done()
    assert policy.last_value == 7.0 and policy.mild_since is not None
    freezer.tick(60.0)
    hass.states.async_set("sensor.out", "5.9")
    await hass.async_block_till_done()
    freezer.tick(60.0)
    hass.states.async_set("sensor.out", "unavailable")
    await hass.async_block_till_done()
    assert policy.last_value == 5.9 and policy.mild_since is None
    handler.remove()
    freezer.tick(60.0)
    hass.states.async_set("sensor.out", "8.0")
    await hass.async_block_till_done()
    assert policy.last_value == 5.9
