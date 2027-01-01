"""Removal of the FloorPredict objects left without target.

Removing a VTherm entry does not call FloorPredict's ``async_remove_entry`` (that one handles the
removal of a FloorPredict entry). Without a follow-up, a dedicated FloorPredict entry and the diagnostic
sensor of the removed thermostat stayed behind.

A target is **removed for good** when no VTherm config entry stands for it any more (VTherm uses
its entry id as the climate unique_id; a few installations also carry it as the entry's unique
id) **and** no climate entity of VTherm carries it in the entity registry. A reload, an
unavailable state or a renamed entity_id keep both: they are never taken for a removal.

Then, one at a time, never while Home Assistant stops:

- a dedicated FloorPredict entry of that target (enabled or disabled) is removed, with its sensor;
- a diagnostic sensor of that target under the global entry is removed alone, the other
  targets' sensors are kept;
- the learning archives and state files of the target are kept (the existing policy: nothing
  historical is deleted implicitly).

Triggers: the removal of a VTherm entry (``SIGNAL_CONFIG_ENTRY_CHANGED`` / REMOVED), the removal
of a climate entity from the registry, and one pass when Home Assistant has started (a reference
already orphan at restart). One monitor per integration.
"""
from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry, ConfigEntryChange
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from vtherm_api.log_collector import get_vtherm_logger

from .const import CONF_TARGET_VTHERM, DIAGNOSTIC_SENSOR_UNIQUE_ID_PREFIX, DOMAIN, VT_DOMAIN
from .device_link import get_climate_entity_id, get_target_vt_entry

_LOGGER = get_vtherm_logger(__name__)
DATA_KEY = f"{DOMAIN}_orphans"
SENSOR_PREFIX = f"{DIAGNOSTIC_SENSOR_UNIQUE_ID_PREFIX}_"


def _state(hass: HomeAssistant) -> dict[str, Any]:
    return hass.data.setdefault(DATA_KEY, {"unsub": [], "lock": None, "scheduled": False})


def _stopping(hass: HomeAssistant) -> bool:
    return hass.state in (CoreState.stopping, CoreState.final_write, CoreState.not_running, CoreState.stopped)


def target_removed(hass: HomeAssistant, target_unique_id: str) -> bool:
    """No VTherm entry and no VTherm climate entity stand for this target any more."""
    if get_climate_entity_id(hass, target_unique_id) is not None:
        return False
    if get_target_vt_entry(hass, target_unique_id) is not None:
        return False
    entry = hass.config_entries.async_get_entry(target_unique_id)
    return entry is None or entry.domain != VT_DOMAIN


def _orphan_sensors(hass: HomeAssistant) -> list[tuple[str, str, str | None]]:
    """(sensor entity_id, target, owner config entry id) of the diagnostic sensors whose target
    is removed."""
    out = []
    for reg in list(er.async_get(hass).entities.values()):
        if reg.platform != DOMAIN or reg.domain != SENSOR_DOMAIN or not reg.unique_id.startswith(SENSOR_PREFIX):
            continue
        target = reg.unique_id[len(SENSOR_PREFIX):]
        if target and target_removed(hass, target):
            out.append((reg.entity_id, target, reg.config_entry_id))
    return out


async def async_cleanup(hass: HomeAssistant) -> list[str]:
    """Remove what is left without target. Returns a description of each removal."""
    st = _state(hass)
    st["scheduled"] = False
    if _stopping(hass):
        return []
    done: list[str] = []
    async with st["lock"]:
        for entry in list(hass.config_entries.async_entries(DOMAIN)):
            target = entry.data.get(CONF_TARGET_VTHERM)
            if not target or not target_removed(hass, target):
                continue
            _LOGGER.warning("FloorPredict: thermostat %s removed from VTherm: its dedicated FloorPredict entry '%s' is "
                            "removed (learning archives kept)", target, entry.title)
            await hass.config_entries.async_remove(entry.entry_id)
            done.append(f"entry {entry.entry_id} ({target})")
        live = hass.data.get(DOMAIN, {}).get("diag_sensors", {})
        registry = er.async_get(hass)
        for entity_id, target, _owner in _orphan_sensors(hass):
            owner = live.pop(target, None)
            if owner is not None:
                await owner[1].async_remove()
            if registry.async_get(entity_id) is not None:
                registry.async_remove(entity_id)
            _LOGGER.warning("FloorPredict: thermostat %s removed from VTherm: its diagnostic sensor %s is removed",
                            target, entity_id)
            done.append(f"sensor {entity_id} ({target})")
    return done


@callback
def _schedule(hass: HomeAssistant) -> None:
    st = _state(hass)
    if st["scheduled"] or _stopping(hass) or st["lock"] is None:
        return
    st["scheduled"] = True
    hass.async_create_task(async_cleanup(hass), f"{DOMAIN} orphan cleanup", eager_start=False)


def async_setup_monitor(hass: HomeAssistant) -> None:
    st = _state(hass)
    if st["unsub"]:
        return
    st["lock"] = asyncio.Lock()

    @callback
    def _on_entry_changed(change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if change is ConfigEntryChange.REMOVED and entry.domain == VT_DOMAIN:
            _schedule(hass)

    @callback
    def _on_registry(event: Event) -> None:
        data = event.data
        if data.get("action") == "remove" and str(data.get("entity_id", "")).startswith(f"{CLIMATE_DOMAIN}."):
            _schedule(hass)

    @callback
    def _on_started(_event: Event | None = None) -> None:
        if _event is not None:
            st["started_unsub"] = None
        _schedule(hass)

    @callback
    def _on_stop(_event: Event) -> None:
        st["stop_unsub"] = None
        async_remove_monitor(hass)

    st["unsub"].append(async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, _on_entry_changed))
    st["unsub"].append(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _on_registry))
    st["stop_unsub"] = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop)
    if hass.state is CoreState.running:
        _on_started()
    else:
        st["started_unsub"] = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)


@callback
def async_remove_monitor(hass: HomeAssistant) -> None:
    st = hass.data.get(DATA_KEY)
    if not st:
        return
    for unsub in st["unsub"]:
        unsub()
    st["unsub"].clear()
    for key in ("stop_unsub", "started_unsub"):
        if st.get(key) is not None:
            st[key]()
            st[key] = None
