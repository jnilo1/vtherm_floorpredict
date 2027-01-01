"""The FloorPredict factory stays registered across the real unload, setup and reload paths of VTherm.
VTherm 10.6.2 to 10.6.4 dropped their API and plugin registry with their last entry and FloorPredict
rebuilt and watched it; VTherm keeps them since 10.6.5 and FloorPredict 0.5.0 (VTherm >= 10.6.6) only
registers its factory. These tests hold the behaviour, whoever provides it."""
from __future__ import annotations

from unittest.mock import patch

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState
from vtherm_api.const import VTHERM_API_NAME
from vtherm_api.vtherm_api import VThermAPI

from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm
from custom_components.vtherm_floorpredict.handler import FloorPredictHandler

from .harness import CLIMATE, VT_DOMAIN, build_house



def _vtherm(hass):
    return next((e for e in hass.data[CLIMATE_DOMAIN].entities if e.entity_id == CLIMATE), None)


def _api(hass):
    return (hass.data.get(VT_DOMAIN) or {}).get(VTHERM_API_NAME)


def _central(hass, house):
    return next(e for e in hass.config_entries.async_entries(VT_DOMAIN) if e.entry_id != house.entry.entry_id)


async def _regulating(hass, house) -> None:
    """The thermostat has its FloorPredict handler and FloorPredict decides again."""
    await hass.async_block_till_done()
    assert house.entry.state is ConfigEntryState.LOADED
    v = _vtherm(hass)
    assert v is not None and isinstance(v._algo_handler, FloorPredictHandler), getattr(v, "_algo_handler", None)
    assert isinstance(v.prop_algorithm, FloorPredictAlgorithm)
    house.vtherm = v
    await v.async_set_temperature(temperature=19.5)
    await hass.async_block_till_done()
    assert v.prop_algorithm.on_percent is not None
    api = _api(hass)
    assert api is not None and type(api) is not VThermAPI and api.get_prop_algorithm("floorpredict") is not None


async def _mono(hass, house):
    """The central configuration unloaded: the thermostat is the last VTherm entry."""
    assert await hass.config_entries.async_unload(_central(hass, house).entry_id)
    await hass.async_block_till_done()


async def test_reload_of_the_last_entry_keeps_the_handler(hass, freezer):
    h = await build_house(hass, freezer)
    await _mono(hass, h)
    for _ in range(3):                                   # repeated reloads
        assert await hass.config_entries.async_reload(h.entry.entry_id)
        await _regulating(hass, h)


async def test_unload_then_setup_of_every_entry(hass, freezer):
    """Both entries unloaded (VTherm keeps its API: FloorPredict's factory is registered), then set up
    again one after the other."""
    h = await build_house(hass, freezer)
    central = _central(hass, h)
    assert await hass.config_entries.async_unload(h.entry.entry_id)
    assert await hass.config_entries.async_unload(central.entry_id)
    await hass.async_block_till_done()
    assert _api(hass) is not None and _api(hass).get_prop_algorithm("floorpredict") is not None
    assert await hass.config_entries.async_setup(central.entry_id)
    assert await hass.config_entries.async_setup(h.entry.entry_id)
    await _regulating(hass, h)


async def test_several_entries_and_the_factory_already_present(hass, freezer):
    """Central configuration loaded: the API survives; the registered factory is the same object."""
    h = await build_house(hass, freezer)
    api, factory = _api(hass), _api(hass).get_prop_algorithm("floorpredict")
    assert await hass.config_entries.async_reload(h.entry.entry_id)
    await _regulating(hass, h)
    assert _api(hass) is api and api.get_prop_algorithm("floorpredict") is factory


async def test_reload_of_the_central_configuration(hass, freezer):
    h = await build_house(hass, freezer)
    assert await hass.config_entries.async_reload(_central(hass, h).entry_id)
    await _regulating(hass, h)


async def test_global_reload_service(hass, freezer):
    """VTherm's reload service: every entry reloaded concurrently (asyncio.gather)."""
    h = await build_house(hass, freezer)
    for _ in range(2):
        await hass.services.async_call(VT_DOMAIN, "reload", blocking=True)
        await _regulating(hass, h)


async def test_floorpredict_entry_disabled_then_removed(hass, freezer):
    """Disabling then removing FloorPredict's entry reloads the thermostat (existing behaviour);
    nothing loops."""
    h = await build_house(hass, freezer)
    fp = hass.config_entries.async_entries("vtherm_floorpredict")[0]
    with patch.object(hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload) as reload:
        await hass.config_entries.async_set_disabled_by(fp.entry_id, ConfigEntryDisabler.USER)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_remove(fp.entry_id)
        await hass.async_block_till_done()
        await h.advance(60.0, step=10.0)
    reloaded = [c.args[0] for c in reload.call_args_list]
    # HA's own reload of FloorPredict's entry at the disable, then one reload of the thermostat at the
    # disable and one at the removal (existing behaviour); no loop
    assert reloaded.count(h.entry.entry_id) == 2 and set(reloaded) <= {h.entry.entry_id, fp.entry_id}, reloaded
    assert isinstance(_vtherm(hass)._algo_handler, FloorPredictHandler)
    assert h.entry.state is ConfigEntryState.LOADED


async def test_home_assistant_stop_rebuilds_nothing(hass, freezer):
    """At the stop, the entries unload: FloorPredict neither builds an API nor reloads anything."""
    h = await build_house(hass, freezer)
    before = _api(hass)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    hass.set_state(CoreState.stopping)
    with patch.object(hass.config_entries, "async_reload") as reload:
        assert await hass.config_entries.async_unload(h.entry.entry_id)
        assert await hass.config_entries.async_unload(_central(hass, h).entry_id)
        await hass.async_block_till_done()
    assert _api(hass) in (None, before) and reload.call_count == 0
    hass.set_state(CoreState.running)
