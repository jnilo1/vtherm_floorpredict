"""Every access of FloorPredict to VTherm beyond ``InterfaceThermostatRuntime``, in one place.

Except the contact date, declared by vtherm_api, these are attributes of VTherm's own classes. They
are read defensively (a missing attribute degrades, never raises) and checked against the real
VTherm by ``tests_vtherm/test_vtherm_access.py`` (VTherm 10.6.6 and vtherm_api 0.14.1, the minimum versions). A new
VTherm version must pass that test before it is supported.

| Access | VTherm attribute | Why |
|---|---|---|
| ``algo_handler`` | ``BaseThermostat._algo_handler`` | services: is the FloorPredict handler attached? |
| ``set_off_cycle_times`` | ``_on_time_sec``, ``_off_time_sec`` | OFF: the over-switch attributes show 0 s on / one cycle off |
| ``specific_states`` | ``_attr_extra_state_attributes["specific_states"]`` | FloorPredict's attributes under VTherm's own |
| ``last_temperature_measure`` | ``last_temperature_measure``, declared by vtherm_api's ``InterfaceTemperatureTimestampRuntime`` | last contact of the indoor sensor (advanced by VTherm's last seen option) |
| ``temperature_reading`` | ``_temp_sensor_entity_id``, then that entity's state and ``last_updated`` | the indoor value and its date |
| ``last_seen_configured`` | ``_last_seen_temp_sensor_entity_id`` | is VTherm's contact date also the date of the value? |
| ``requested_presets`` | ``requested_preset`` (vtherm_api's ``InterfaceVariationRuntime``) or ``requested_state.preset``, and ``preset_mode`` | is frost protection asked for? (silent room sensor) |
| ``outdoor_reading`` | ``_ext_temp_sensor_entity_id``, then that entity's state and ``last_updated`` | outdoor history (silent room sensor) |
| ``climate_entity`` | ``hass.data["climate"]`` (an ``EntityComponent``) | the VTherm entity behind an entity_id |
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.core import HomeAssistant


def algo_handler(entity: Any) -> Any:
    """The proportional-algorithm handler VTherm attached to a thermostat entity, or None."""
    return getattr(entity, "_algo_handler", None)


def set_off_cycle_times(thermostat: Any, cycle_s: float) -> None:
    """In OFF, the over-switch cycle attributes read 0 s on and one cycle off."""
    setattr(thermostat, "_on_time_sec", 0)
    setattr(thermostat, "_off_time_sec", int(cycle_s))


def specific_states(thermostat: Any) -> dict | None:
    """VTherm's ``specific_states`` attribute dict, where FloorPredict adds its own keys; None when
    VTherm has not built it (yet)."""
    attrs = getattr(thermostat, "_attr_extra_state_attributes", None)
    if not isinstance(attrs, dict):
        return None
    specific = attrs.get("specific_states")
    return specific if isinstance(specific, dict) else None


def last_temperature_measure(thermostat: Any) -> float | None:
    """Unix time of VTherm's freshness date of the indoor temperature, or None when VTherm has
    none yet. It is a contact date, not the date of a measurement (initialisation, last seen and
    preset changes move it). The property is declared by vtherm_api
    (``InterfaceTemperatureTimestampRuntime``, timezone-aware datetime or None); a value outside
    that contract (not a datetime, or naive) is no date."""
    measured = getattr(thermostat, "last_temperature_measure", None)
    if not isinstance(measured, datetime) or measured.utcoffset() is None:
        return None
    return measured.timestamp()


def temperature_reading(hass: HomeAssistant | None, thermostat: Any) -> tuple[str, float | None, float | None]:
    """The room temperature sensor of the thermostat as Home Assistant holds it: ``("ok", value, ts)`` with ``ts``
    the Unix time of the last write of the
    entity (``last_updated``); ``("unreadable", None, None)`` when the entity is missing, not a
    number or not finite (VTherm rejects nan and infinities, keeping its previous value);
    ``("unsupported", None, None)`` when the entity cannot be known (no Home Assistant, no entity
    id: an incompatible VTherm).

    An MQTT sensor writes no new state for a message at an unchanged value: the date is that of
    the last *different* value, whatever VTherm's last seen option does to
    ``last_temperature_measure``. A ``force_update`` sensor writes every report: each one is a
    reading. ``last_updated`` and not ``last_changed``: VTherm dates its measurement the same way.
    The caller pairs the value with the one VTherm passes: a date belongs to a value."""
    return _entity_reading(hass, getattr(thermostat, "_temp_sensor_entity_id", None))


def outdoor_reading(hass: HomeAssistant | None, thermostat: Any) -> tuple[str, float | None, float | None]:
    """The outdoor sensor VTherm uses for this thermostat, read as :func:`temperature_reading`."""
    return _entity_reading(hass, outdoor_entity_id(thermostat))


def outdoor_entity_id(thermostat: Any) -> str | None:
    entity_id = getattr(thermostat, "_ext_temp_sensor_entity_id", None)
    return entity_id if isinstance(entity_id, str) else None


def requested_presets(thermostat: Any) -> set[str]:
    """The preset requested by the user, and the one in force. VTherm's safety replaces the one in
    force by its own technical preset, hence the first; the frost central mode only sets the second."""
    requested = getattr(thermostat, "requested_preset", None)
    if requested is None:
        requested = getattr(getattr(thermostat, "requested_state", None), "preset", None)
    return {str(p) for p in (requested, getattr(thermostat, "preset_mode", None)) if p is not None}


def _entity_reading(hass: HomeAssistant | None, entity_id: Any) -> tuple[str, float | None, float | None]:
    if hass is None or not isinstance(entity_id, str):
        return "unsupported", None, None
    state = hass.states.get(entity_id)
    if state is None:
        return "unreadable", None, None
    try:
        value = float(state.state)
    except (TypeError, ValueError):
        return "unreadable", None, None
    updated = state.last_updated
    if not math.isfinite(value) or not isinstance(updated, datetime):
        return "unreadable", None, None
    return "ok", value, updated.timestamp()


def last_seen_configured(thermostat: Any) -> bool | None:
    """Whether VTherm's last seen option is set for the room sensor (its contact date then moves
    at every message of the device, not only with the value); None when VTherm has no such
    attribute (unknown)."""
    if not hasattr(thermostat, "_last_seen_temp_sensor_entity_id"):
        return None
    return bool(getattr(thermostat, "_last_seen_temp_sensor_entity_id"))


def climate_entity(hass: HomeAssistant, entity_id: str) -> Any:
    """The climate entity object of ``entity_id`` (``EntityComponent.get_entity`` when the
    component has it, a scan otherwise), or None."""
    component = hass.data.get(CLIMATE_DOMAIN)
    if component is None:
        return None
    get = getattr(component, "get_entity", None)
    if get is not None:
        return get(entity_id)
    return next((e for e in list(component.entities) if e.entity_id == entity_id), None)
