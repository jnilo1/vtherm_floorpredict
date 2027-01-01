# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
"""The vtherm_floorpredict integration: FloorPredict predictive-cut regulator for Versatile Thermostat."""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import service as service_helper
from vtherm_api.log_collector import get_vtherm_logger

from .compatibility import async_check_vtherm_version
from .const import (
    CONF_PROP_FUNCTION,
    CONF_TARGET_VTHERM,
    DOMAIN,
    PROP_FUNCTION_FLOORPREDICT,
    SERVICE_RELOAD_FLOORPREDICT_MODEL,
    SERVICE_RESET_FLOORPREDICT_LEARNING,
    SERVICE_RESET_FLOORPREDICT_STATE,
    VT_DOMAIN,
)
from . import vtherm_access
from .orphans import async_setup_monitor as async_setup_orphan_monitor
from .registration import ensure_registered

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR]
_LOGGER = get_vtherm_logger(__name__)


def _register_factory(hass: HomeAssistant) -> None:
    """Register the FloorPredict factory in the API VTherm uses (idempotent; never builds an API, see
    registration.py)."""
    if not ensure_registered(hass):
        _LOGGER.warning("Unable to register FloorPredict factory: VTherm API unavailable")


def _register_services(hass: HomeAssistant) -> None:
    async def _call_on_vtherms(call, method_name: str) -> None:
        entity_ids = await service_helper.async_extract_entity_ids(call)
        component = hass.data.get(CLIMATE_DOMAIN)
        # resolve every target first; no mutation before all rights are checked
        targets: list[tuple[str, Any]] = []
        for entity_id in sorted(entity_ids if component else ()):
            entity = vtherm_access.climate_entity(hass, entity_id)
            if entity is None or getattr(entity, "proportional_function", None) != PROP_FUNCTION_FLOORPREDICT:
                continue
            targets.append((entity_id, entity))
        if not targets:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_floorpredict_target")
        user_id = getattr(call.context, "user_id", None)
        if user_id:
            # as Home Assistant does for entity services; a call without a user (automation,
            # script, system) stays allowed
            user = await hass.auth.async_get_user(user_id)
            if user is None:
                raise UnknownUser(context=call.context, permission=POLICY_CONTROL, user_id=user_id)
            for entity_id, _entity in targets:
                if not user.permissions.check_entity(entity_id, POLICY_CONTROL):
                    raise Unauthorized(context=call.context, entity_id=entity_id, permission=POLICY_CONTROL)
        for entity_id, entity in targets:
            handler = getattr(vtherm_access.algo_handler(entity), method_name, None)
            if handler is None:
                _LOGGER.warning("Service %s not available on %s", method_name, entity_id)
                continue
            await handler()

    async def _handle_reset(call) -> None:
        await _call_on_vtherms(call, "service_reset_floorpredict_state")

    async def _handle_reload(call) -> None:
        await _call_on_vtherms(call, "service_reload_floorpredict_model")

    async def _handle_reset_learning(call) -> None:
        await _call_on_vtherms(call, "service_reset_floorpredict_learning")

    hass.services.async_register(DOMAIN, SERVICE_RESET_FLOORPREDICT_STATE, _handle_reset, schema=cv.make_entity_service_schema({}))
    hass.services.async_register(DOMAIN, SERVICE_RELOAD_FLOORPREDICT_MODEL, _handle_reload, schema=cv.make_entity_service_schema({}))
    hass.services.async_register(DOMAIN, SERVICE_RESET_FLOORPREDICT_LEARNING, _handle_reset_learning, schema=cv.make_entity_service_schema({}))


def _dedicated_target_unique_ids(hass: HomeAssistant) -> set[str]:
    return {
        e.data[CONF_TARGET_VTHERM]
        for e in hass.config_entries.async_entries(DOMAIN, include_disabled=False)
        if e.data.get(CONF_TARGET_VTHERM)
    }


async def _reload_vtherm_for_target(hass: HomeAssistant, target_unique_id: str) -> None:
    registry = er.async_get(hass)
    climate_entity_id = registry.async_get_entity_id(CLIMATE_DOMAIN, VT_DOMAIN, target_unique_id)
    if not climate_entity_id:
        return
    climate_entry = registry.async_get(climate_entity_id)
    if climate_entry is None or climate_entry.config_entry_id is None:
        return
    await hass.config_entries.async_reload(climate_entry.config_entry_id)


async def _reload_vtherms_using_defaults(hass: HomeAssistant) -> None:
    """Reload the floorpredict VTherm entries without a dedicated FloorPredict entry. Discovered from the
    VTherm config entries (``proportional_function: floorpredict``, enabled), not from the entities in
    memory: a thermostat that came up without handler is included. One after the other."""
    dedicated = _dedicated_target_unique_ids(hass)
    registry = er.async_get(hass)
    for entry in hass.config_entries.async_entries(VT_DOMAIN, include_disabled=False):
        merged = {**entry.data, **entry.options}
        if merged.get(CONF_PROP_FUNCTION) != PROP_FUNCTION_FLOORPREDICT or entry.state is not ConfigEntryState.LOADED:
            continue
        uids = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
                if e.domain == CLIMATE_DOMAIN}
        if uids & dedicated:
            continue
        await hass.config_entries.async_reload(entry.entry_id)


async def _reload_affected_vtherms(hass: HomeAssistant, entry: ConfigEntry) -> None:
    target = entry.data.get(CONF_TARGET_VTHERM)
    if target:
        await _reload_vtherm_for_target(hass, target)
    else:
        await _reload_vtherms_using_defaults(hass)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    del config
    if not await async_check_vtherm_version(hass):
        return False
    async_setup_orphan_monitor(hass)   # removes what a removed VTherm thermostat leaves behind
    _register_factory(hass)
    _register_services(hass)
    return True


async def _async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # idempotent; the factory registered at async_setup is normally still there
    _register_factory(hass)

    async def _reload_if_disabled() -> None:
        if entry.disabled_by:
            await _reload_affected_vtherms(hass, entry)

    entry.async_on_unload(_reload_if_disabled)
    entry.async_on_unload(entry.add_update_listener(_async_update_options))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if hass.state == CoreState.running:
        # also the installation while Home Assistant runs: a floorpredict thermostat set up before
        # FloorPredict came up without handler, the reload gives it one
        await _reload_affected_vtherms(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await _reload_affected_vtherms(hass, entry)
