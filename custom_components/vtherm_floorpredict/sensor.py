# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
"""Diagnostic sensor platform for vtherm_floorpredict (one sensor per FloorPredict VTherm)."""
from __future__ import annotations

import logging

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device import async_entity_id_to_device
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_state_change_event

from .const import (
    CONF_PROP_FUNCTION,
    CONF_TARGET_VTHERM,
    DIAGNOSTIC_SENSOR_UNIQUE_ID_PREFIX,
    DOMAIN,
    PROP_FUNCTION_FLOORPREDICT,
    SIGNAL_FLOORPREDICT_TARGET_UPDATED,
    VT_DOMAIN,
    diag_update_signal,
)
from . import vtherm_access
from .device_link import (
    cleanup_config_entry_devices,
    get_climate_entity_id,
    get_diagnostic_entity_id,
    target_uses_floorpredict,
)
from .floorpredict.algo import FloorPredictAlgorithm

_LOGGER = logging.getLogger(__name__)


def _is_global_entry(entry: ConfigEntry) -> bool:
    return entry.unique_id == DOMAIN or entry.data.get(CONF_TARGET_VTHERM) is None


def _dedicated_targets(hass: HomeAssistant) -> set[str]:
    """Targets of the *enabled* dedicated entries: a disabled dedicated entry no longer
    configures its thermostat, which then inherits the global defaults (same selection as
    ``handler._resolve_effective_config`` and ``__init__``)."""
    return {
        e.data[CONF_TARGET_VTHERM]
        for e in hass.config_entries.async_entries(DOMAIN, include_disabled=False)
        if e.data.get(CONF_TARGET_VTHERM)
    }


def _live_sensors(hass: HomeAssistant) -> dict:
    """target unique_id -> (owner config entry id, live sensor entity), shared by the entries."""
    return hass.data.setdefault(DOMAIN, {}).setdefault("diag_sensors", {})


async def _release_from_other_entry(hass: HomeAssistant, target_unique_id: str, entry: ConfigEntry) -> None:
    """The sensor of this target is about to be created by ``entry``: a live sensor of another
    entry (the global one while the dedicated entry was disabled) is removed first, so that the
    unique_id is never held twice."""
    owner = _live_sensors(hass).get(target_unique_id)
    if owner is not None and owner[0] != entry.entry_id:
        _live_sensors(hass).pop(target_unique_id, None)
        await owner[1].async_remove()


def _claim_registry_entry(hass: HomeAssistant, target_unique_id: str, entry: ConfigEntry) -> None:
    """A registry entry left disabled by a disabled config entry is re-enabled for the entry
    that now serves the target (its config entry id is moved by the platform when the entity
    is added). A sensor disabled by the user stays disabled."""
    entity_id = get_diagnostic_entity_id(hass, target_unique_id)
    if entity_id is None:
        return
    reg = er.async_get(hass)
    reg_entry = reg.async_get(entity_id)
    if reg_entry is None or reg_entry.config_entry_id == entry.entry_id:
        return
    if reg_entry.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY:
        reg.async_update_entity(entity_id, disabled_by=None)


def _default_targets(hass: HomeAssistant) -> list[str]:
    """FloorPredict thermostats that inherit the global entry."""
    dedicated = _dedicated_targets(hass)
    out: list[str] = []
    for reg_entry in er.async_get(hass).entities.values():
        if reg_entry.domain != CLIMATE_DOMAIN or reg_entry.platform != VT_DOMAIN:
            continue
        if reg_entry.unique_id in dedicated or reg_entry.config_entry_id is None:
            continue
        vt_entry = hass.config_entries.async_get_entry(reg_entry.config_entry_id)
        if vt_entry is None or vt_entry.domain != VT_DOMAIN:
            continue
        if vt_entry.data.get(CONF_PROP_FUNCTION) != PROP_FUNCTION_FLOORPREDICT:
            continue
        out.append(reg_entry.unique_id)
    return out


def _remove_stale(hass: HomeAssistant, target_unique_id: str) -> None:
    entity_id = get_diagnostic_entity_id(hass, target_unique_id)
    if entity_id is not None:
        er.async_get(hass).async_remove(entity_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    live = _live_sensors(hass)

    def _owned(uid: str) -> bool:
        return uid in live and live[uid][0] == entry.entry_id

    async def _add_targets(target_unique_ids: list[str]) -> None:
        new: list[FloorPredictDiagnosticSensor] = []
        for uid in target_unique_ids:
            if not target_uses_floorpredict(hass, uid):
                _remove_stale(hass, uid)
                if _owned(uid):
                    live.pop(uid, None)
                continue
            if _owned(uid) and get_diagnostic_entity_id(hass, uid) is not None:
                continue
            climate_entity_id = get_climate_entity_id(hass, uid)
            if not climate_entity_id:
                continue
            await _release_from_other_entry(hass, uid, entry)
            _claim_registry_entry(hass, uid, entry)
            sensor = FloorPredictDiagnosticSensor(hass, climate_entity_id, uid)
            live[uid] = (entry.entry_id, sensor)
            new.append(sensor)
        if new:
            async_add_entities(new)

    async def _drop_targets(target_unique_ids: list[str]) -> None:
        """Targets this entry no longer serves (a dedicated entry was enabled again)."""
        for uid in target_unique_ids:
            if _owned(uid):
                _entry_id, sensor = live.pop(uid)
                await sensor.async_remove()

    @callback
    def _schedule(coro) -> None:
        entry.async_create_background_task(hass, coro, f"{DOMAIN} diagnostic sensors")

    if _is_global_entry(entry):
        targets = _default_targets(hass)

        @callback
        def _on_target_updated(uid: str | None = None) -> None:
            defaults = _default_targets(hass)
            candidates = [uid] if uid is not None else defaults
            _schedule(_add_targets([c for c in candidates if c in defaults]))
            # a target served by an enabled dedicated entry again is not the global's any more
            gone = [u for u in ([uid] if uid is not None else list(live)) if u not in defaults and _owned(u)]
            if gone:
                _schedule(_drop_targets(gone))

    else:
        target = entry.data.get(CONF_TARGET_VTHERM)
        targets = [target] if target else []

        @callback
        def _on_target_updated(uid: str | None = None) -> None:
            if target and uid == target:
                _schedule(_add_targets([target]))

    @callback
    def _forget() -> None:
        for uid in [u for u in list(live) if _owned(u)]:
            live.pop(uid, None)

    entry.async_on_unload(_forget)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_FLOORPREDICT_TARGET_UPDATED, _on_target_updated))
    cleanup_config_entry_devices(hass, entry.entry_id, targets)
    await _add_targets(targets)


class FloorPredictDiagnosticSensor(SensorEntity):
    """State = controller mode; attributes = full diagnostics payload (recorded)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:heating-coil"

    def __init__(self, hass: HomeAssistant, climate_entity_id: str, unique_id_base: str) -> None:
        self.hass = hass
        self._climate_entity_id = climate_entity_id
        self._unique_id_base = unique_id_base
        self._attr_unique_id = f"{DIAGNOSTIC_SENSOR_UNIQUE_ID_PREFIX}_{unique_id_base}"
        self._attr_name = "FloorPredict Diagnostics"
        self._attr_native_value = "unknown"
        self._attr_extra_state_attributes = {}
        self._unsub = None
        self._unsub_diag = None
        self.device_entry = async_entity_id_to_device(hass, climate_entity_id)

    async def async_added_to_hass(self) -> None:
        self._unsub = async_track_state_change_event(self.hass, [self._climate_entity_id], self._on_climate_changed)
        self._unsub_diag = async_dispatcher_connect(self.hass, diag_update_signal(self._unique_id_base), self._on_forced_update)
        self._refresh()

    async def async_will_remove_from_hass(self) -> None:
        for unsub in (self._unsub, self._unsub_diag):
            if unsub:
                unsub()
        self._unsub = self._unsub_diag = None
        live = _live_sensors(self.hass)
        owner = live.get(self._unique_id_base)
        if owner is not None and owner[1] is self:
            live.pop(self._unique_id_base, None)

    @callback
    def _on_climate_changed(self, event) -> None:
        del event
        if self._refresh():
            self.async_write_ha_state()

    @callback
    def _on_forced_update(self) -> None:
        if self._refresh():
            self.async_write_ha_state()

    @callback
    def _refresh(self) -> bool:
        if not self.hass.states.get(self._climate_entity_id):
            return False
        vtherm = vtherm_access.climate_entity(self.hass, self._climate_entity_id)
        if vtherm is None:
            return False
        algo = getattr(vtherm, "prop_algorithm", None)
        if not isinstance(algo, FloorPredictAlgorithm):
            if not target_uses_floorpredict(self.hass, self._unique_id_base):
                _remove_stale(self.hass, self._unique_id_base)
                return False
            value, attributes = "inactive", {}
        else:
            value = algo.mode if algo.params is not None else "no_model"
            attributes = algo.diagnostics()
        changed = self._attr_native_value != value or self._attr_extra_state_attributes != attributes
        self._attr_native_value = value
        self._attr_extra_state_attributes = attributes
        return changed
