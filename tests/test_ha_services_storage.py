"""Rights of the services, storage keys and model files, Home Assistant part.

1. the services check the caller's control permission on every target before any mutation;
   a call without user stays allowed; one denied target refuses the whole call;
2. the state is stored under a collision-free key derived from the unique_id; a pre-0.4.3
   name-keyed state is migrated once, only when unambiguous among the configured thermostats
   (disabled ones included), written, read back, then archived; the migration is idempotent;
3. (HA side) the attestation file is read only for a state saved without base identity;
4. (HA side) a model file of the wrong shape keeps the current model.
"""
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import Context
from homeassistant.exceptions import Unauthorized, UnknownUser
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vtherm_floorpredict import _register_services
from custom_components.vtherm_floorpredict.const import DEFAULT_OPTIONS, DOMAIN, VT_DOMAIN
from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm
from custom_components.vtherm_floorpredict.floorpredict.learning import LearningConfig, Multipliers
from custom_components.vtherm_floorpredict.floorpredict.model import PRIOR_VERSION, FloorModelParams
from custom_components.vtherm_floorpredict.handler import LEGACY_ATTESTATION_FILE, FloorPredictHandler
from custom_components.vtherm_floorpredict.state_store import (
    ARCHIVE_SUFFIX,
    FloorPredictStateStore,
    legacy_storage_key,
    uid_storage_key,
)

from .fakes.runtime import FakeThermostat

METHODS = {
    "reset_floorpredict_state": "service_reset_floorpredict_state",
    "reset_floorpredict_learning": "service_reset_floorpredict_learning",
    "reload_floorpredict_model": "service_reload_floorpredict_model",
}


# -- 1. rights on the services --------------------------------------------------------------------


def _entities(hass, ids):
    out = {}
    for eid in ids:
        handler = SimpleNamespace(**{m: AsyncMock() for m in METHODS.values()})
        out[eid] = SimpleNamespace(entity_id=eid, proportional_function="floorpredict", _algo_handler=handler)
    hass.data[CLIMATE_DOMAIN] = SimpleNamespace(get_entity=out.get, entities=list(out.values()))
    _register_services(hass)
    return out


def _user(allowed):
    return SimpleNamespace(is_admin=False, permissions=SimpleNamespace(check_entity=lambda eid, perm: eid in allowed))


async def _call(hass, service, ids, user_id):
    await hass.services.async_call(DOMAIN, service, {"entity_id": ids}, blocking=True,
                                   context=Context(user_id=user_id))


@pytest.mark.parametrize("service", sorted(METHODS))
async def test_denied_user_mutates_nothing(hass, monkeypatch, service):
    ents = _entities(hass, ["climate.a"])
    monkeypatch.setattr(hass.auth, "async_get_user", AsyncMock(return_value=_user(set())))
    with pytest.raises(Unauthorized):
        await _call(hass, service, ["climate.a"], "denied")
    getattr(ents["climate.a"]._algo_handler, METHODS[service]).assert_not_awaited()


async def test_one_denied_target_refuses_the_whole_call(hass, monkeypatch):
    ents = _entities(hass, ["climate.a", "climate.b"])
    # climate.a (allowed) is sorted first: it must not run before climate.b is refused
    monkeypatch.setattr(hass.auth, "async_get_user", AsyncMock(return_value=_user({"climate.a"})))
    with pytest.raises(Unauthorized):
        await _call(hass, "reset_floorpredict_state", ["climate.a", "climate.b"], "partial")
    for e in ents.values():
        e._algo_handler.service_reset_floorpredict_state.assert_not_awaited()


async def test_unknown_user_is_refused(hass, monkeypatch):
    ents = _entities(hass, ["climate.a"])
    monkeypatch.setattr(hass.auth, "async_get_user", AsyncMock(return_value=None))
    with pytest.raises(UnknownUser):
        await _call(hass, "reset_floorpredict_learning", ["climate.a"], "ghost")
    ents["climate.a"]._algo_handler.service_reset_floorpredict_learning.assert_not_awaited()


async def test_allowed_user_and_call_without_user_run_every_target(hass, monkeypatch):
    ents = _entities(hass, ["climate.a", "climate.b"])
    monkeypatch.setattr(hass.auth, "async_get_user", AsyncMock(return_value=_user({"climate.a", "climate.b"})))
    await _call(hass, "reload_floorpredict_model", ["climate.a", "climate.b"], "allowed")
    get_user = AsyncMock()
    monkeypatch.setattr(hass.auth, "async_get_user", get_user)
    await _call(hass, "reload_floorpredict_model", ["climate.a", "climate.b"], None)   # automation
    get_user.assert_not_awaited()
    for e in ents.values():
        assert e._algo_handler.service_reload_floorpredict_model.await_count == 2


async def test_real_read_only_user_is_refused(hass, hass_read_only_user):
    ents = _entities(hass, ["climate.a"])
    with pytest.raises(Unauthorized):
        await _call(hass, "reset_floorpredict_state", ["climate.a"], hass_read_only_user.id)
    ents["climate.a"]._algo_handler.service_reset_floorpredict_state.assert_not_awaited()


async def test_real_admin_user_is_allowed(hass, hass_admin_user):
    ents = _entities(hass, ["climate.a"])
    await _call(hass, "reset_floorpredict_state", ["climate.a"], hass_admin_user.id)
    ents["climate.a"]._algo_handler.service_reset_floorpredict_state.assert_awaited_once()


# -- 2. storage key and migration -------------------------------------------------------------------


def _vt_entry(hass, name, disabled=False):
    MockConfigEntry(domain=VT_DOMAIN, title=name, data={"name": name, "thermostat_type": "thermostat_over_switch"},
                    disabled_by=ConfigEntryDisabler.USER if disabled else None).add_to_hass(hass)


def _handler(hass, name="Bureau", uid="uid_bureau"):
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={**DEFAULT_OPTIONS, "floorpredict_power_w": 595}).add_to_hass(hass) \
        if not hass.config_entries.async_entries(DOMAIN) else None
    t = FakeThermostat(hass, name=name, unique_id=uid)
    h = FloorPredictHandler(t)
    h.init_algorithm()
    return t, h


def _saved_state(clock_ts, k_gain=1.3, power=595, with_base=True):
    a = FloorPredictAlgorithm("x", 15, FloorModelParams.default_for_power(power), clock=lambda: clock_ts, learning=LearningConfig())
    a.decisions = 42
    a.manager.state.validated = Multipliers(k_gain=k_gain)
    data = a.save_state()
    if not with_base:
        del data["learning"]["base"]
    return json.loads(json.dumps(data))


def _put(hass_storage, key, data):
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": data}


def test_keys_are_collision_free():
    assert uid_storage_key("a_b") != uid_storage_key("a-b") != uid_storage_key("A_B")
    assert "." not in legacy_storage_key("chauffage_chambre")[len("vtherm_floorpredict."):]
    assert uid_storage_key("01ARZ3NDEKTSV4RRFFQ69G5FAV").startswith("vtherm_floorpredict.uid.")


async def test_two_thermostats_with_the_same_name_get_distinct_keys(hass):
    _t1, h1 = _handler(hass, "Bureau", "uid-a")
    _t2, h2 = _handler(hass, "Bureau", "uid-b")
    assert h1._store.key != h2._store.key


async def test_rename_keeps_the_state(hass, hass_storage):
    t, h = _handler(hass, "Bureau", "uid-a")
    await h.async_added_to_hass()
    t.prop_algorithm.decisions = 7
    await h._store.save_now(t.prop_algorithm)
    t2, h2 = _handler(hass, "Chambre", "uid-a")
    await h2.async_added_to_hass()
    assert t2.prop_algorithm.decisions == 7


async def test_unambiguous_legacy_state_is_migrated_verified_and_archived(hass, hass_storage):
    _vt_entry(hass, "Bureau")
    _vt_entry(hass, "Chambre")
    t, h = _handler(hass)
    legacy = legacy_storage_key("bureau")
    data = _saved_state(t.prop_algorithm._clock())
    _put(hass_storage, legacy, data)
    await h.async_added_to_hass()
    assert h._store.migration == "migrated"
    assert t.prop_algorithm.decisions == 42
    new = hass_storage[uid_storage_key("uid_bureau")]["data"]
    assert new["migrated_from"] == {"key": legacy, "saved_at": data["saved_at"]}
    assert legacy not in hass_storage and hass_storage[legacy + ARCHIVE_SUFFIX]["data"] == data
    # the mark survives the following saves; a second load changes nothing
    await h._store.save_now(t.prop_algorithm)
    assert hass_storage[uid_storage_key("uid_bureau")]["data"]["migrated_from"]["key"] == legacy
    _t2, h2 = _handler(hass)
    await h2.async_added_to_hass()
    assert h2._store.migration is None


@pytest.mark.parametrize("others", [["bureau"], ["Bureau!"], [], ["disabled:Bureau"]])
async def test_ambiguous_legacy_state_is_not_migrated(hass, hass_storage, others):
    for name in (["Bureau"] if others else []) + others:
        _vt_entry(hass, name.split(":")[-1], disabled=name.startswith("disabled:"))
    t, h = _handler(hass)
    legacy = legacy_storage_key("bureau")
    _put(hass_storage, legacy, _saved_state(t.prop_algorithm._clock()))
    await h.async_added_to_hass()
    assert h._store.migration == "ambiguous"
    assert t.prop_algorithm.decisions == 0
    assert legacy in hass_storage and uid_storage_key("uid_bureau") not in hass_storage


async def test_interrupted_migration_is_completed(hass, hass_storage):
    _vt_entry(hass, "Bureau")
    t, h = _handler(hass)
    legacy = legacy_storage_key("bureau")
    data = _saved_state(t.prop_algorithm._clock())
    _put(hass_storage, legacy, data)
    _put(hass_storage, uid_storage_key("uid_bureau"), {**data, "migrated_from": {"key": legacy, "saved_at": data["saved_at"]}})
    await h.async_added_to_hass()
    assert h._store.migration == "completed"
    assert legacy not in hass_storage and legacy + ARCHIVE_SUFFIX in hass_storage


async def test_foreign_legacy_state_next_to_the_new_one_is_left_untouched(hass, hass_storage):
    _vt_entry(hass, "Bureau")
    t, h = _handler(hass)
    legacy = legacy_storage_key("bureau")
    data = _saved_state(t.prop_algorithm._clock())
    _put(hass_storage, uid_storage_key("uid_bureau"), data)
    _put(hass_storage, legacy, {**data, "saved_at": data["saved_at"] + 60})   # written by an older plugin later
    await h.async_added_to_hass()
    assert h._store.migration == "legacy_left"
    assert legacy in hass_storage and legacy + ARCHIVE_SUFFIX not in hass_storage


async def test_reinstallation_after_a_return_resumes_from_the_newer_legacy_state(hass, hass_storage, caplog):
    """after 0.4.3 -> return to 0.4.2 (which writes the old key
    again, with newer data) -> reinstallation, the procedure archives the 0.4.3 key first; the
    new controlled migration then resumes from the newer data and keeps the first archive."""
    _vt_entry(hass, "Bureau")
    t, h = _handler(hass)
    legacy, uid = legacy_storage_key("bureau"), uid_storage_key("uid_bureau")
    first = _saved_state(t.prop_algorithm._clock())
    _put(hass_storage, legacy, first)
    await h.async_added_to_hass()                       # first migration
    assert h._store.migration == "migrated"
    later = {**_saved_state(t.prop_algorithm._clock() + 3600), "decisions": 99}
    _put(hass_storage, legacy, later)                   # 0.4.2 ran again after the return
    _t1, h1 = _handler(hass)
    await h1.async_added_to_hass()                      # without the procedure: warned, not merged
    assert h1._store.migration == "legacy_left" and _t1.prop_algorithm.decisions == 42
    hass_storage[uid + ".archive-test"] = hass_storage.pop(uid)   # procedure: archive the 0.4.3 key
    t2, h2 = _handler(hass)
    await h2.async_added_to_hass()
    assert h2._store.migration == "migrated" and t2.prop_algorithm.decisions == 99
    assert hass_storage[legacy + ARCHIVE_SUFFIX]["data"] == first          # first archive kept
    assert hass_storage[legacy + ARCHIVE_SUFFIX + ".2"]["data"] == later
    assert h2._store.archive_key == legacy + ARCHIVE_SUFFIX + ".2"
    # the log names the archive actually created
    lines = [r.getMessage() for r in caplog.records if "saved state migrated" in r.getMessage()]
    assert lines[0].endswith(f"(archive {legacy}{ARCHIVE_SUFFIX})")
    assert lines[-1].endswith(f"(archive {legacy}{ARCHIVE_SUFFIX}.2)")


async def test_store_without_legacy_key_behaves_as_before(hass, hass_storage):
    store = FloorPredictStateStore(hass, "vtherm_floorpredict.plain")
    assert await store.async_load() is None


# -- 3. attestation (HA side) --------------------------------------------------------------------------


def _write_attestation(hass, entries):
    d = hass.config.path("vtherm_floorpredict")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, LEGACY_ATTESTATION_FILE), "w", encoding="utf-8") as f:
        json.dump(entries, f)


async def test_attested_legacy_state_keeps_its_multipliers(hass, hass_storage):
    _vt_entry(hass, "Bureau")
    t, h = _handler(hass)
    base = FloorModelParams.default_for_power(595).base_id()
    _write_attestation(hass, {"uid_bureau": {"prior_version": PRIOR_VERSION, "base_id": base, "evidence": "test"}})
    _put(hass_storage, legacy_storage_key("bureau"), _saved_state(t.prop_algorithm._clock(), with_base=False))
    await h.async_added_to_hass()
    m = t.prop_algorithm.manager
    assert m.state.validated.k_gain == pytest.approx(1.3)
    assert m.events[-1]["kind"] == "base_attested"


async def test_attestation_for_another_thermostat_does_not_apply(hass, hass_storage):
    _vt_entry(hass, "Bureau")
    t, h = _handler(hass)
    base = FloorModelParams.default_for_power(595).base_id()
    _write_attestation(hass, {"uid_other": {"prior_version": PRIOR_VERSION, "base_id": base}})
    _put(hass_storage, legacy_storage_key("bureau"), _saved_state(t.prop_algorithm._clock(), with_base=False))
    await h.async_added_to_hass()
    m = t.prop_algorithm.manager
    assert m.state.validated.is_prior() and m.events[-1]["kind"] == "base_changed"


# -- 4. model file of the wrong shape (HA side) --------------------------------------------------------


@pytest.mark.parametrize("content", ["[]", '"text"', "3", '{"params": []}'])
async def test_wrong_shape_model_file_keeps_the_current_model(hass, content):
    """no AttributeError, the prior stays."""
    d = hass.config.path("vtherm_floorpredict")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "bureau.json"), "w", encoding="utf-8") as f:
        f.write(content)
    t, h = _handler(hass)
    await h.async_added_to_hass()
    assert t.prop_algorithm.model_source == f"prior:{PRIOR_VERSION}"
    assert await h._async_load_model() is False
