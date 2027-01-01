"""No version below 1.0.0 was published: the versions quoted here are private ones. The plugin was
called FloorPI up to 0.5.0 (domain ``vtherm_floorpi``, algorithm ``floorpi``).

Both can be installed side by side: a room moves by switching the algorithm of its thermostat
from ``floorpi`` to ``floorpredict``. At its first load under FloorPredict the thermostat takes
over the state FloorPI saved for it (learned multipliers included) as a copy; the file of FloorPI
is never changed, so that the room put back under ``floorpi`` finds it as it left it.
"""
from __future__ import annotations

import copy
import json

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vtherm_floorpredict.const import DEFAULT_OPTIONS, DOMAIN
from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm
from custom_components.vtherm_floorpredict.floorpredict.learning import LearningConfig, Multipliers
from custom_components.vtherm_floorpredict.floorpredict.model import PRIOR_VERSION, FloorModelParams
from custom_components.vtherm_floorpredict.handler import FloorPredictHandler
from custom_components.vtherm_floorpredict.state_store import former_storage_key, legacy_storage_key, uid_storage_key

from .fakes.runtime import FakeThermostat

UID = "uid-a"
FORMER = "vtherm_floorpi.uid.7569642d61"   # what FloorPI 0.4.3 to 0.5.0 wrote for the unique_id "uid-a"


def _handler(hass, name="Bureau", uid=UID):
    if not hass.config_entries.async_entries(DOMAIN):
        MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={**DEFAULT_OPTIONS, "floorpredict_power_w": 595}).add_to_hass(hass)
    t = FakeThermostat(hass, name=name, unique_id=uid)
    h = FloorPredictHandler(t)
    t._algo_handler = h
    h.init_algorithm()
    return t, h


def _saved_state(clock_ts, k_gain=1.3, decisions=42):
    a = FloorPredictAlgorithm("x", 15, FloorModelParams.default_for_power(595), clock=lambda: clock_ts, learning=LearningConfig())
    a.decisions = decisions
    a.manager.state.validated = Multipliers(k_gain=k_gain)
    return json.loads(json.dumps(a.save_state()))


def _put(hass_storage, key, data):
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": data}


def test_former_key_is_the_one_floorpi_wrote():
    assert former_storage_key(UID) == FORMER
    assert former_storage_key(UID) != uid_storage_key(UID)
    assert uid_storage_key(UID) == "vtherm_floorpredict.uid.7569642d61"


async def test_state_of_floorpi_is_taken_over_and_left_untouched(hass, hass_storage):
    t, h = _handler(hass)
    data = _saved_state(t.prop_algorithm._clock())
    _put(hass_storage, FORMER, data)
    before = copy.deepcopy(hass_storage[FORMER])
    await h.async_added_to_hass()
    assert h._store.migration == "imported"
    assert t.prop_algorithm.decisions == 42
    assert t.prop_algorithm.manager.state.validated.k_gain == 1.3
    new = hass_storage[uid_storage_key(UID)]["data"]
    assert new == {**data, "imported_from": {"key": FORMER, "saved_at": data["saved_at"]}}
    assert hass_storage[FORMER] == before                       # FloorPI's file: not changed, not removed
    assert not [k for k in hass_storage if k.startswith(FORMER) and k != FORMER]   # and no archive of it
    # the mark survives the following saves
    await h._store.save_now(t.prop_algorithm)
    assert hass_storage[uid_storage_key(UID)]["data"]["imported_from"]["key"] == FORMER
    assert hass_storage[FORMER] == before


async def test_state_is_imported_once(hass, hass_storage):
    t, h = _handler(hass)
    _put(hass_storage, FORMER, _saved_state(t.prop_algorithm._clock()))
    await h.async_added_to_hass()
    t.prop_algorithm.decisions = 50
    await h._store.save_now(t.prop_algorithm)
    # FloorPI ran the room again meanwhile (room put back under it, then under FloorPredict again)
    _put(hass_storage, FORMER, _saved_state(t.prop_algorithm._clock(), k_gain=0.7, decisions=99))
    t2, h2 = _handler(hass)
    await h2.async_added_to_hass()
    assert h2._store.migration is None
    assert t2.prop_algorithm.decisions == 50
    assert t2.prop_algorithm.manager.state.validated.k_gain == 1.3
    assert hass_storage[FORMER]["data"]["decisions"] == 99


async def test_own_state_wins_over_the_state_of_floorpi(hass, hass_storage):
    t, h = _handler(hass)
    _put(hass_storage, uid_storage_key(UID), _saved_state(t.prop_algorithm._clock(), k_gain=1.1, decisions=7))
    _put(hass_storage, FORMER, _saved_state(t.prop_algorithm._clock(), k_gain=1.3, decisions=42))
    await h.async_added_to_hass()
    assert h._store.migration is None
    assert t.prop_algorithm.decisions == 7
    assert t.prop_algorithm.manager.state.validated.k_gain == 1.1
    assert "imported_from" not in hass_storage[uid_storage_key(UID)]["data"]


async def test_a_learning_reset_is_not_undone_by_a_new_import(hass, hass_storage):
    t, h = _handler(hass)
    _put(hass_storage, FORMER, _saved_state(t.prop_algorithm._clock()))
    await h.async_added_to_hass()
    assert t.prop_algorithm.manager.state.validated.k_gain == 1.3
    await h.service_reset_floorpredict_learning()
    assert t.prop_algorithm.manager.state.validated.k_gain == 1.0
    t2, h2 = _handler(hass)
    await h2.async_added_to_hass()
    assert h2._store.migration is None
    assert t2.prop_algorithm.manager.state.validated.k_gain == 1.0


async def test_the_migration_mark_of_floorpi_is_not_carried_over(hass, hass_storage):
    """FloorPI's own mark (state moved from a name key to a unique_id key in 0.4.3) describes its
    file: copied, it would be taken for a migration of this plugin at the next load."""
    t, h = _handler(hass)
    data = _saved_state(t.prop_algorithm._clock())
    _put(hass_storage, FORMER, {**data, "migrated_from": {"key": "vtherm_floorpi.bureau", "saved_at": 1.0}})
    await h.async_added_to_hass()
    new = hass_storage[uid_storage_key(UID)]["data"]
    assert "migrated_from" not in new and new["imported_from"]["key"] == FORMER
    assert t.prop_algorithm.decisions == 42
    await h._store.save_now(t.prop_algorithm)
    assert "migrated_from" not in hass_storage[uid_storage_key(UID)]["data"]


async def test_learning_named_after_another_prior_label_is_kept(hass, hass_storage):
    """FloorPI named the same prior differently: with the same base (parameters and power), the
    state taken over keeps its multipliers and its label is rewritten."""
    t, h = _handler(hass)
    data = _saved_state(t.prop_algorithm._clock())
    data["learning"]["state"]["prior_version"] = "label-given-by-floorpi"
    _put(hass_storage, FORMER, data)
    await h.async_added_to_hass()
    assert t.prop_algorithm.manager.state.validated.k_gain == 1.3
    assert not any(e["kind"] == "prior_changed" for e in t.prop_algorithm.manager.events)
    await h._store.save_now(t.prop_algorithm)
    assert hass_storage[uid_storage_key(UID)]["data"]["learning"]["state"]["prior_version"] == PRIOR_VERSION
    assert hass_storage[FORMER]["data"]["learning"]["state"]["prior_version"] == "label-given-by-floorpi"


async def test_another_thermostat_does_not_take_the_state(hass, hass_storage):
    t, h = _handler(hass, uid="uid-b")
    _put(hass_storage, FORMER, _saved_state(t.prop_algorithm._clock()))
    await h.async_added_to_hass()
    assert h._store.migration is None
    assert t.prop_algorithm.decisions == 0
    assert uid_storage_key("uid-b") not in hass_storage


async def test_name_keys_of_floorpi_are_ignored(hass, hass_storage):
    """A state FloorPI 0.4.2 or earlier saved under the thermostat's name is not taken over: only
    the key derived from the unique_id says for certain which thermostat it belongs to."""
    t, h = _handler(hass)
    _put(hass_storage, "vtherm_floorpi.bureau", _saved_state(t.prop_algorithm._clock()))
    await h.async_added_to_hass()
    assert h._store.migration is None
    assert t.prop_algorithm.decisions == 0
    assert legacy_storage_key("bureau") == "vtherm_floorpredict.bureau"
