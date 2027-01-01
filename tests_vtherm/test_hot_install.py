"""Hot installation with the real VTherm: FloorPredict is set up while Home Assistant runs and a VTherm
thermostat already asks for ``proportional_function: floorpredict`` (no restart in between). The
thermostat came up without handler (VTherm: "Unknown proportional function"); FloorPredict's setup
gives it one by reloading it (``async_setup_entry``). Formerly,
this test passed with and without them.
"""
from __future__ import annotations

import pytest
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN, HVACMode
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vtherm_floorpredict.const import CONF_TARGET_VTHERM, DEFAULT_OPTIONS, DOMAIN
from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm
from custom_components.vtherm_floorpredict.handler import FloorPredictHandler

from .harness import (CENTRAL, CLIMATE, FLOORPREDICT_DEFAULTS, MAX_POWER, VTHERM_ENTRY, VTHERM_OPTIONS, VT_DOMAIN, House,
                      _add_relay)


def _vtherm(hass):
    component = hass.data.get(CLIMATE_DOMAIN)
    return next((e for e in component.entities if e.entity_id == CLIMATE), None) if component else None


@pytest.mark.parametrize("kind", ["global_entry", "dedicated_entry"])
async def test_floorpredict_set_up_while_home_assistant_runs(hass, freezer, kind):
    freezer.move_to("2026-11-12T08:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Paris")
    hass.set_state(CoreState.starting)
    hass.states.async_set(MAX_POWER, "12000.0", {"unit_of_measurement": "VA"})
    h = House(hass, freezer, None, None, None)
    h.set_house_power(900.0)
    h.set_room(18.85)
    h.set_outdoor(8.0)
    await _add_relay(hass)
    central = MockConfigEntry(domain=VT_DOMAIN, title="Central configuration", data=CENTRAL)
    central.add_to_hass(hass)
    assert await hass.config_entries.async_setup(central.entry_id)
    entry = MockConfigEntry(domain=VT_DOMAIN, title="Chauffage Chambre", data=VTHERM_ENTRY, options=VTHERM_OPTIONS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    # FloorPredict is not there: the thermostat exists, without handler
    assert DOMAIN not in hass.config.components
    assert entry.state is ConfigEntryState.LOADED
    v = _vtherm(hass)
    assert v is not None and getattr(v, "_algo_handler", None) is None
    uid = er.async_get(hass).async_get(CLIMATE).unique_id

    # the installation: FloorPredict's entry is set up while Home Assistant runs
    data = {**DEFAULT_OPTIONS, **FLOORPREDICT_DEFAULTS}
    if kind == "global_entry":
        fp = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="FloorPredict defaults", data=data)
    else:
        fp = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-{uid}", title="Chambre",
                             data={**data, CONF_TARGET_VTHERM: uid})
    fp.add_to_hass(hass)
    assert await hass.config_entries.async_setup(fp.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    v = _vtherm(hass)
    assert v is not None and isinstance(v._algo_handler, FloorPredictHandler), getattr(v, "_algo_handler", None)
    assert isinstance(v.prop_algorithm, FloorPredictAlgorithm)
    await v.async_set_hvac_mode(HVACMode.HEAT)
    await v.async_set_temperature(temperature=19.5)
    await hass.async_block_till_done()
    assert v.prop_algorithm.on_percent is not None and v.prop_algorithm.on_percent > 0.0
