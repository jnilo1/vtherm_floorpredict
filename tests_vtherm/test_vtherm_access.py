"""Every access of FloorPredict to VTherm beyond the vtherm_api interface (vtherm_access.py), checked
against the real VTherm. A VTherm version is supported only if it
passes this file."""
from __future__ import annotations

from homeassistant.components.climate import HVACMode
from vtherm_api import InterfaceTemperatureTimestampRuntime

from custom_components.versatile_thermostat.vtherm_preset import VThermPreset
from custom_components.vtherm_floorpredict import vtherm_access
from custom_components.vtherm_floorpredict.handler import FloorPredictHandler

from .harness import CLIMATE, OUTDOOR, ROOM, build_house


async def test_the_private_accesses_exist_on_the_real_vtherm(hass, freezer):
    h = await build_house(hass, freezer)
    v = h.vtherm
    assert vtherm_access.climate_entity(hass, CLIMATE) is v
    assert isinstance(vtherm_access.algo_handler(v), FloorPredictHandler)
    specific = vtherm_access.specific_states(v)
    assert isinstance(specific, dict) and "floorpredict_mode" in specific and "regulation_diagnostics" in specific
    ts = vtherm_access.last_temperature_measure(v)
    assert ts is not None and abs(ts - h.now) < 3600.0
    # the contact date is the property vtherm_api declares, and this VTherm satisfies the protocol
    assert isinstance(v, InterfaceTemperatureTimestampRuntime)
    assert ts == v.last_temperature_measure.timestamp() and v.last_temperature_measure.utcoffset() is not None
    # the room sensor entity of the thermostat, and the date of its value
    assert v._temp_sensor_entity_id == ROOM
    status, value, value_ts = vtherm_access.temperature_reading(hass, v)
    assert status == "ok" and value == v.current_temperature
    assert value_ts == hass.states.get(ROOM).last_updated.timestamp() and value_ts <= ts + 1e-6
    # the last seen option is an attribute of every thermostat, off in the production configuration
    assert vtherm_access.last_seen_configured(v) is False
    # silent room sensor: the outdoor sensor and the preset asked for
    assert vtherm_access.outdoor_entity_id(v) == OUTDOOR
    status, value, value_ts = vtherm_access.outdoor_reading(hass, v)
    assert status == "ok" and value == v.current_outdoor_temperature
    assert value_ts == hass.states.get(OUTDOOR).last_updated.timestamp()
    assert "frost" not in vtherm_access.requested_presets(v)
    v.requested_state.set_preset(VThermPreset.FROST)
    assert "frost" in vtherm_access.requested_presets(v)
    v.requested_state.set_preset(VThermPreset.NONE)
    # OFF: the over-switch cycle attributes read 0 s on, one cycle off
    await v.async_set_hvac_mode(HVACMode.OFF)
    await hass.async_block_till_done()
    assert v._on_time_sec == 0 and v._off_time_sec == int(v.cycle_min * 60)
    attrs = hass.states.get(CLIMATE).attributes
    assert attrs["specific_states"]["floorpredict_mode"] == specific["floorpredict_mode"]
