"""Bounded JSON files, time zone of a naive
measurement time, VTherm accesses grouped and defensive."""
import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from custom_components.vtherm_floorpredict import vtherm_access
from custom_components.vtherm_floorpredict.floorpredict.model import LEGACY_PRIOR_PARAMS, PRIOR_VERSION
from custom_components.vtherm_floorpredict.handler import MAX_JSON_FILE_BYTES, _read_attestation

from .test_ha_handler import _build, _write_model


async def test_an_oversized_model_file_is_refused_and_the_current_model_kept(hass, caplog):
    _write_model(hass, "bureau.json", {**LEGACY_PRIOR_PARAMS, "C_s": 2000.0})
    t, handler = await _build(hass, power=595, entry_options={})
    assert t.prop_algorithm.model_source == "file:bureau.json" and t.prop_algorithm.params.C_s == 2000.0
    path = hass.config.path("vtherm_floorpredict", "bureau.json")
    with open(path, "w") as f:
        json.dump({**LEGACY_PRIOR_PARAMS, "C_s": 3000.0, "padding": "x" * MAX_JSON_FILE_BYTES}, f)
    await handler.service_reload_floorpredict_model()
    assert t.prop_algorithm.params.C_s == 2000.0                       # current model kept
    assert "refused before parsing" in caplog.text


async def test_a_model_file_that_is_not_an_object_is_refused(hass, caplog):
    d = hass.config.path("vtherm_floorpredict")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "bureau.json"), "w") as f:
        json.dump([1, 2, 3], f)
    t, _ = await _build(hass, power=595, entry_options={})
    assert t.prop_algorithm.model_source == f"prior:{PRIOR_VERSION}"
    assert "not a JSON object" in caplog.text


def test_an_oversized_attestation_file_is_refused(tmp_path, caplog):
    p = tmp_path / "legacy-base-v11.json"
    p.write_text(json.dumps({"uid": {"base": "x"}, "padding": "x" * MAX_JSON_FILE_BYTES}))
    assert _read_attestation(str(p), "uid") is None and "refused before parsing" in caplog.text
    p.write_text(json.dumps({"uid": {"base": "x"}}))
    assert _read_attestation(str(p), "uid") == {"base": "x"}


def test_the_contact_date_follows_the_declared_contract():
    """vtherm_api declares ``last_temperature_measure`` as a timezone-aware datetime or None
    (``InterfaceTemperatureTimestampRuntime``): anything else is no date."""
    aware = datetime(2026, 11, 12, 8, 0, 0, tzinfo=timezone.utc)
    assert vtherm_access.last_temperature_measure(SimpleNamespace(last_temperature_measure=aware)) == aware.timestamp()
    for bad in (None, datetime(2026, 11, 12, 8, 0, 0), "2026-11-12"):
        assert vtherm_access.last_temperature_measure(SimpleNamespace(last_temperature_measure=bad)) is None, bad
    assert vtherm_access.last_temperature_measure(SimpleNamespace()) is None


def test_vtherm_accesses_are_defensive():
    assert vtherm_access.specific_states(SimpleNamespace()) is None
    assert vtherm_access.specific_states(SimpleNamespace(_attr_extra_state_attributes={})) is None
    d = {"specific_states": {}}
    assert vtherm_access.specific_states(SimpleNamespace(_attr_extra_state_attributes=d)) is d["specific_states"]
    assert vtherm_access.algo_handler(SimpleNamespace()) is None
    t = SimpleNamespace()
    vtherm_access.set_off_cycle_times(t, 1800.0)
    assert (t._on_time_sec, t._off_time_sec) == (0, 1800)


async def test_update_attributes_without_specific_states_does_not_raise(hass):
    t, handler = await _build(hass, power=595, entry_options={})
    t._attr_extra_state_attributes = {}
    handler.update_attributes()


async def test_climate_entity_lookup(hass):
    assert vtherm_access.climate_entity(hass, "climate.none") is None
    entity = SimpleNamespace(entity_id="climate.a")
    hass.data["climate"] = SimpleNamespace(get_entity=lambda eid: entity if eid == "climate.a" else None)
    assert vtherm_access.climate_entity(hass, "climate.a") is entity
    hass.data["climate"] = SimpleNamespace(entities=[entity])            # without get_entity
    assert vtherm_access.climate_entity(hass, "climate.a") is entity
    del hass.data["climate"]
