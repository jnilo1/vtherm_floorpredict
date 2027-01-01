"""With the real VTherm 10.6.2: removing the VTherm entry of a
FloorPredict thermostat removes its diagnostic sensor (global entry) or its dedicated FloorPredict entry;
a reload removes nothing; the saved state of the thermostat is kept."""
from __future__ import annotations

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vtherm_floorpredict.const import CONF_TARGET_VTHERM, DOMAIN
from custom_components.vtherm_floorpredict.device_link import get_diagnostic_entity_id
from custom_components.vtherm_floorpredict.state_store import uid_storage_key

from .harness import build_house


async def test_removal_of_a_thermostat_served_by_the_global_entry(hass, hass_storage, freezer):
    h = await build_house(hass, freezer)
    uid = h.vtherm.unique_id
    glob = hass.config_entries.async_entries(DOMAIN)[0]
    assert get_diagnostic_entity_id(hass, uid) is not None
    assert await hass.config_entries.async_reload(h.entry.entry_id)        # a reload removes nothing
    await hass.async_block_till_done()
    assert get_diagnostic_entity_id(hass, uid) is not None
    assert await hass.config_entries.async_remove(h.entry.entry_id)
    await hass.async_block_till_done()
    assert get_diagnostic_entity_id(hass, uid) is None
    assert hass.config_entries.async_get_entry(glob.entry_id) is not None
    assert uid_storage_key(uid) in hass_storage                              # saved state kept
    assert not [e for e in er.async_get(hass).entities.values() if e.platform == DOMAIN]


async def test_removal_of_a_thermostat_with_a_dedicated_entry(hass, freezer):
    h = await build_house(hass, freezer)
    uid = h.vtherm.unique_id
    ded = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-{uid}", data={CONF_TARGET_VTHERM: uid}, title="Chambre")
    ded.add_to_hass(hass)
    assert await hass.config_entries.async_setup(ded.entry_id)
    await hass.async_block_till_done()
    sensor = get_diagnostic_entity_id(hass, uid)
    assert er.async_get(hass).async_get(sensor).config_entry_id == ded.entry_id
    assert await hass.config_entries.async_remove(h.entry.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(ded.entry_id) is None
    assert get_diagnostic_entity_id(hass, uid) is None
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1                # the global entry stays
