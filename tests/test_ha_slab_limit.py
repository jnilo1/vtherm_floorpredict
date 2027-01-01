"""Floor area in the forms and the handler; alert of a heating limited by the estimated slab."""
import logging
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from vtherm_api.vtherm_api import VThermAPI

from custom_components.vtherm_floorpredict.const import (
    CONF_POWER_W, CONF_ROOM_AREA_M2, CONF_TARGET_VTHERM, DEFAULT_OPTIONS, DOMAIN, EVENT_FLOORPREDICT,
)
from custom_components.vtherm_floorpredict.factory import FloorPredictHandlerFactory
from custom_components.vtherm_floorpredict.floorpredict.model import FloorModelParams
from custom_components.vtherm_floorpredict.messages import TEXTS

from .fakes.runtime import FakeScheduler, FakeThermostat

HANDLER = "custom_components.vtherm_floorpredict.handler.persistent_notification"


def build(hass, room=None, common=None, language="fr"):
    hass.config.language = language
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={**DEFAULT_OPTIONS, **(common or {})}).add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-uid_bureau",
                    data={CONF_TARGET_VTHERM: "uid_bureau", CONF_POWER_W: 1430, **(room or {})}).add_to_hass(hass)
    t = FakeThermostat(hass, scheduler=FakeScheduler(), cycle_min=30)
    handler = FloorPredictHandlerFactory().create(t)
    t._algo_handler = handler
    handler.init_algorithm()
    return t, handler


async def test_the_area_of_the_room_scales_its_model(hass):
    t, _ = build(hass, {CONF_ROOM_AREA_M2: 11.85})
    assert t.prop_algorithm.params == FloorModelParams.default_for_power(1430.0, 11.85)
    assert t.prop_algorithm.diagnostics()["room_area_m2"] == 11.85


async def test_an_area_in_the_common_settings_is_ignored(hass):
    t, _ = build(hass, common={CONF_ROOM_AREA_M2: 11.85})
    assert t.prop_algorithm.params == FloorModelParams.default_for_power(1430.0)
    assert t.prop_algorithm.diagnostics()["room_area_m2"] is None


@pytest.mark.parametrize("area,warned", [(11.85, False), (2.0, True), (100.0, True)])
async def test_an_unusual_power_per_m2_is_logged_and_the_area_still_used(hass, caplog, area, warned):
    with caplog.at_level(logging.WARNING):
        t, _ = build(hass, {CONF_ROOM_AREA_M2: area})
    assert ("unusual value" in caplog.text) is warned
    assert t.prop_algorithm.params == FloorModelParams.default_for_power(1430.0, area)


def fields(result):
    return {str(k) for k in result["data_schema"].schema}


async def test_forms_area_only_for_a_room_and_emptying_it_forgets_it(hass):
    vt = MockConfigEntry(domain="versatile_thermostat", title="Bureau")
    vt.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("climate", "versatile_thermostat", "uid_bureau", suggested_object_id="bureau", config_entry=vt)
    with patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=True):
        assert await async_setup_component(hass, DOMAIN, {})
        flow, options = hass.config_entries.flow, hass.config_entries.options
        await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        await hass.async_block_till_done()
        common = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DOMAIN)
        assert CONF_ROOM_AREA_M2 not in fields(await options.async_init(common.entry_id))

        r = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        r = await flow.async_configure(r["flow_id"], user_input={CONF_TARGET_VTHERM: "climate.bureau"})
        assert r["step_id"] == "thermostat_settings" and CONF_ROOM_AREA_M2 in fields(r)
        r = await flow.async_configure(r["flow_id"], user_input={CONF_POWER_W: 1430, CONF_ROOM_AREA_M2: 11.85})
        assert r["type"] == "create_entry" and r["data"][CONF_ROOM_AREA_M2] == 11.85
        await hass.async_block_till_done()
        room = r["result"]
        r = await options.async_init(room.entry_id)
        marker = next(k for k in r["data_schema"].schema if str(k) == CONF_ROOM_AREA_M2)
        assert marker.description == {"suggested_value": 11.85}
        r = await options.async_configure(r["flow_id"], user_input={CONF_POWER_W: 1430})
        await hass.async_block_till_done()
        assert {**room.data, **room.options}[CONF_ROOM_AREA_M2] == 0
    VThermAPI.reset_vtherm_api()


@pytest.mark.parametrize("language", ["fr", "en"])
async def test_one_alert_at_the_start_and_one_at_the_end(hass, language):
    events = []
    hass.bus.async_listen(EVENT_FLOORPREDICT, callback(lambda e: events.append(e.data)))
    t, handler = build(hass, {CONF_ROOM_AREA_M2: 11.85}, language=language)
    algo = t.prop_algorithm
    t.vtherm_hvac_mode = "heat"
    limit = algo.slab_limit
    now = algo._clock()
    limit.buckets = [[now - 40 * 3600.0, 30 * 3600.0, 0.7 * 30 * 3600.0, 9 * 3600.0, 9 * 3600.0]]
    with patch(f"{HANDLER}.async_create") as create, patch(f"{HANDLER}.async_dismiss") as dismiss:
        handler._update_slab_alert(algo)
        assert create.call_count == 0
        limit.active_since = now
        handler._update_slab_alert(algo)
        handler._update_slab_alert(algo)
        assert create.call_count == 1 and create.call_args[1]["title"] == TEXTS[language]["slab_limited_start_title"]
        text = create.call_args[0][1]
        assert "27 °C" in text and ("0,7 °C" if language == "fr" else "0.7 °C") in text and "9 h" in text
        limit.active_since, limit.ended = None, True
        handler._update_slab_alert(algo)
        handler._update_slab_alert(algo)
        assert create.call_count == 2 and create.call_args[1]["title"] == TEXTS[language]["slab_limited_end_title"]
        # a reset takes the notification away without announcing an end
        limit.active_since = now
        handler._update_slab_alert(algo)
        algo.reset()
        handler._update_slab_alert(algo)
        assert create.call_count == 3 and dismiss.call_count == 1
    await hass.async_block_till_done()
    assert [e["type"] for e in events] == ["slab_limited_start", "slab_limited_end", "slab_limited_start"]
    assert events[0]["slab_cut_h"] == 9.0 and events[0]["message"] == text
