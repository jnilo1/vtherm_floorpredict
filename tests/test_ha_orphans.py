"""A removed VTherm thermostat leaves neither a dedicated FloorPredict
entry nor a diagnostic sensor behind; a reload, an unavailable state or a renamed entity are not
removals; the learning archives are kept."""
from unittest.mock import patch

from homeassistant.core import CoreState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vtherm_floorpredict import orphans
from custom_components.vtherm_floorpredict.const import CONF_TARGET_VTHERM, DEFAULT_OPTIONS, DOMAIN
from custom_components.vtherm_floorpredict.state_store import uid_storage_key

from .test_ha_deadlines import _sensor, _vtherm


async def _setup(hass, dedicated=("uid_a",)):
    glob = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS))
    glob.add_to_hass(hass)
    ded = {}
    for uid in dedicated:
        ded[uid] = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}-{uid}", data={CONF_TARGET_VTHERM: uid})
        ded[uid].add_to_hass(hass)
    assert await hass.config_entries.async_setup(glob.entry_id)
    await hass.async_block_till_done()
    return glob, ded


def _patches():
    return (patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=True),
            patch("custom_components.vtherm_floorpredict._reload_affected_vtherms"))


async def test_removal_of_a_dedicated_target(hass, hass_storage):
    vt_a, _vt_b = _vtherm(hass, "uid_a"), _vtherm(hass, "uid_b")
    hass_storage[uid_storage_key("uid_a")] = {"version": 1, "data": {"kept": True}}
    p1, p2 = _patches()
    with p1, p2:
        glob, ded = await _setup(hass)
        assert _sensor(hass, "uid_a")[1] is not None and _sensor(hass, "uid_b")[1] is not None
        assert await hass.config_entries.async_remove(vt_a.entry_id)
        await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(ded["uid_a"].entry_id) is None      # dedicated entry removed
    assert _sensor(hass, "uid_a")[0] is None                                      # and its sensor
    assert _sensor(hass, "uid_b")[1].config_entry_id == glob.entry_id              # the other target kept
    assert hass.config_entries.async_get_entry(glob.entry_id) is not None
    assert hass_storage[uid_storage_key("uid_a")]["data"] == {"kept": True}       # archives kept


async def test_removal_of_a_target_of_the_global_entry(hass):
    _vtherm(hass, "uid_a")
    vt_b = _vtherm(hass, "uid_b")
    _vtherm(hass, "uid_c")
    p1, p2 = _patches()
    with p1, p2:
        glob, ded = await _setup(hass)
        assert await hass.config_entries.async_remove(vt_b.entry_id)
        await hass.async_block_till_done()
    assert _sensor(hass, "uid_b")[0] is None
    assert _sensor(hass, "uid_a")[1].config_entry_id == ded["uid_a"].entry_id
    assert _sensor(hass, "uid_c")[1].config_entry_id == glob.entry_id
    assert hass.config_entries.async_get_entry(glob.entry_id) is not None
    assert hass.config_entries.async_get_entry(ded["uid_a"].entry_id) is not None


async def test_reload_unavailable_and_rename_are_not_removals(hass):
    vt_a = _vtherm(hass, "uid_a")
    _vtherm(hass, "uid_b")
    p1, p2 = _patches()
    with p1, p2:
        glob, ded = await _setup(hass)
        registry = er.async_get(hass)
        climate = registry.async_get_entity_id("climate", "versatile_thermostat", "uid_a")
        hass.states.async_set(climate, "unavailable")
        registry.async_update_entity(climate, new_entity_id="climate.renamed_a")
        await hass.async_block_till_done()
        await hass.config_entries.async_reload(vt_a.entry_id)
        await hass.async_block_till_done()
        assert await orphans.async_cleanup(hass) == []
    assert hass.config_entries.async_get_entry(ded["uid_a"].entry_id) is not None
    assert _sensor(hass, "uid_a")[1] is not None and _sensor(hass, "uid_b")[1] is not None


async def test_a_reference_already_orphan_at_restart(hass):
    """A dedicated entry and a sensor whose thermostat was removed while FloorPredict was not loaded."""
    _vtherm(hass, "uid_b")
    registry = er.async_get(hass)
    glob_id = "glob"
    stale = registry.async_get_or_create("sensor", DOMAIN, "floorpredict_diag_uid_gone", suggested_object_id="gone_diag")
    p1, p2 = _patches()
    hass.set_state(CoreState.starting)
    with p1, p2:
        glob, ded = await _setup(hass, dedicated=("uid_gone",))
        assert hass.config_entries.async_get_entry(ded["uid_gone"].entry_id) is not None   # not before started
        hass.set_state(CoreState.running)
        hass.bus.async_fire("homeassistant_started")
        await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(ded["uid_gone"].entry_id) is None
    assert registry.async_get(stale.entity_id) is None
    assert _sensor(hass, "uid_b")[1] is not None
    del glob_id


async def test_several_targets_removed(hass):
    vts = {uid: _vtherm(hass, uid) for uid in ("uid_a", "uid_b", "uid_c", "uid_d")}
    p1, p2 = _patches()
    with p1, p2:
        glob, ded = await _setup(hass, dedicated=("uid_a", "uid_c"))
        for uid in ("uid_a", "uid_b"):
            assert await hass.config_entries.async_remove(vts[uid].entry_id)
        await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(ded["uid_a"].entry_id) is None
    assert hass.config_entries.async_get_entry(ded["uid_c"].entry_id) is not None
    assert _sensor(hass, "uid_a")[0] is None and _sensor(hass, "uid_b")[0] is None
    assert _sensor(hass, "uid_c")[1] is not None and _sensor(hass, "uid_d")[1] is not None


async def test_nothing_while_home_assistant_stops(hass):
    vt_a = _vtherm(hass, "uid_a")
    p1, p2 = _patches()
    with p1, p2:
        glob, ded = await _setup(hass)
        hass.set_state(CoreState.stopping)
        assert await hass.config_entries.async_remove(vt_a.entry_id)
        await hass.async_block_till_done()
        assert hass.config_entries.async_get_entry(ded["uid_a"].entry_id) is not None
        hass.set_state(CoreState.running)


async def test_one_monitor_per_integration(hass):
    _vtherm(hass, "uid_a")
    p1, p2 = _patches()
    with p1, p2:
        await _setup(hass, dedicated=("uid_a",))
        n = len(hass.data[orphans.DATA_KEY]["unsub"])
        orphans.async_setup_monitor(hass)
        assert len(hass.data[orphans.DATA_KEY]["unsub"]) == n == 2
