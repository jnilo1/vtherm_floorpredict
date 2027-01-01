# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
"""Config flow for vtherm_floorpredict: one global defaults entry plus optional per-thermostat entries."""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .const import (
    CONF_BACKUP_MILD_CUT,
    CONF_BACKUP_OUTDOOR_DURATION_H,
    CONF_BACKUP_OUTDOOR_MAX_AGE_H,
    CONF_BACKUP_OUTDOOR_MIN_C,
    CONF_HARD_CUT_DELTA_C,
    CONF_MARGIN_C,
    CONF_MIN_OFF_MIN,
    CONF_MINIMAL_ACTIVATION_DELAY,
    CONF_MINIMAL_DEACTIVATION_DELAY,
    CONF_MODEL_FILE,
    CONF_PARTIAL_PULSE,
    CONF_POWER_W,
    CONF_RELIGHT_DELTA_C,
    CONF_ROOM_AREA_M2,
    CONF_TARGET_VTHERM,
    DEFAULT_OPTIONS,
    DOMAIN,
)


def _num(min_: float, max_: float, step: float, unit: str | None = None) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(min=min_, max=max_, step=step, mode=selector.NumberSelectorMode.BOX, unit_of_measurement=unit)
    )


def _area_field(area: float) -> dict:
    """Optional floor area of the room, shown empty when it is not known."""
    marker = vol.Optional(CONF_ROOM_AREA_M2, description={"suggested_value": area} if area else None)
    return {marker: _num(0, 500, 0.01, "m²")}


def _with_area(user_input: dict[str, Any]) -> dict[str, Any]:
    """A field left empty is absent from the input: stored as 0 (unknown), so that emptying it in
    the options also cancels the area given when the entry was created."""
    return {**user_input, CONF_ROOM_AREA_M2: user_input.get(CONF_ROOM_AREA_M2) or 0}


def build_options_schema(defaults: dict[str, Any], *, per_room: bool) -> vol.Schema:
    """``per_room``: form of one thermostat; the area of a room makes no sense in the common
    settings, where it would apply to every room."""
    d = {**DEFAULT_OPTIONS, **{k: v for k, v in defaults.items() if k in DEFAULT_OPTIONS}}
    return vol.Schema(
        {
            vol.Optional(CONF_POWER_W, default=d[CONF_POWER_W]): _num(0, 20000, 1, "W"),
            **(_area_field(d[CONF_ROOM_AREA_M2]) if per_room else {}),
            vol.Optional(CONF_MODEL_FILE, default=d[CONF_MODEL_FILE]): selector.TextSelector(),
            vol.Optional(CONF_MARGIN_C, default=d[CONF_MARGIN_C]): _num(-0.5, 0.5, 0.01, "°C"),
            vol.Optional(CONF_RELIGHT_DELTA_C, default=d[CONF_RELIGHT_DELTA_C]): _num(0.0, 1.0, 0.01, "°C"),
            vol.Optional(CONF_MIN_OFF_MIN, default=d[CONF_MIN_OFF_MIN]): _num(0, 240, 1, "min"),
            vol.Optional(CONF_HARD_CUT_DELTA_C, default=d[CONF_HARD_CUT_DELTA_C]): _num(0.05, 2.0, 0.01, "°C"),
            vol.Optional(CONF_PARTIAL_PULSE, default=d[CONF_PARTIAL_PULSE]): bool,
            vol.Optional(CONF_BACKUP_MILD_CUT, default=d[CONF_BACKUP_MILD_CUT]): bool,
            vol.Optional(CONF_BACKUP_OUTDOOR_MIN_C, default=d[CONF_BACKUP_OUTDOOR_MIN_C]): _num(0, 15, 0.5, "°C"),
            vol.Optional(CONF_BACKUP_OUTDOOR_DURATION_H, default=d[CONF_BACKUP_OUTDOOR_DURATION_H]): _num(1, 168, 1, "h"),
            vol.Optional(CONF_BACKUP_OUTDOOR_MAX_AGE_H, default=d[CONF_BACKUP_OUTDOOR_MAX_AGE_H]): _num(0.5, 12, 0.5, "h"),
            vol.Optional(CONF_MINIMAL_ACTIVATION_DELAY, default=d[CONF_MINIMAL_ACTIVATION_DELAY]): _num(0, 3600, 1, "s"),
            vol.Optional(CONF_MINIMAL_DEACTIVATION_DELAY, default=d[CONF_MINIMAL_DEACTIVATION_DELAY]): _num(0, 3600, 1, "s"),
        }
    )


def build_target_schema() -> vol.Schema:
    return vol.Schema(
        {vol.Required(CONF_TARGET_VTHERM): selector.EntitySelector(selector.EntitySelectorConfig(domain=CLIMATE_DOMAIN))}
    )


class FloorPredictConfigFlow(ConfigFlow, domain=DOMAIN):
    """First run creates the global defaults entry; later runs add per-thermostat entries."""

    VERSION = 1

    def __init__(self) -> None:
        self._pending: dict[str, Any] = {}
        self._pending_title: str | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        if self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DOMAIN) is None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="FloorPredict defaults", data=dict(DEFAULT_OPTIONS))
        return await self.async_step_thermostat(user_input)

    async def async_step_thermostat(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            entity_id = user_input.get(CONF_TARGET_VTHERM)
            reg_entry = er.async_get(self.hass).async_get(entity_id)
            if reg_entry is None or reg_entry.unique_id is None or reg_entry.platform != "versatile_thermostat":
                return self.async_show_form(
                    step_id="thermostat", data_schema=build_target_schema(), errors={CONF_TARGET_VTHERM: "invalid_entity"}
                )
            await self.async_set_unique_id(f"{DOMAIN}-{reg_entry.unique_id}")
            self._abort_if_unique_id_configured()
            self._pending = {CONF_TARGET_VTHERM: reg_entry.unique_id}
            state = self.hass.states.get(entity_id)
            self._pending_title = state.name if state is not None else entity_id
            return await self.async_step_thermostat_settings()
        return self.async_show_form(step_id="thermostat", data_schema=build_target_schema())

    async def async_step_thermostat_settings(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            data = {**self._pending, **_with_area(user_input)}
            return self.async_create_entry(title=self._pending_title or "FloorPredict", data=data)
        global_entry = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DOMAIN)
        defaults = {**(global_entry.data if global_entry else {}), **(global_entry.options if global_entry else {})}
        return self.async_show_form(step_id="thermostat_settings", data_schema=build_options_schema(defaults, per_room=True))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return FloorPredictOptionsFlow()


class FloorPredictOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        per_room = CONF_TARGET_VTHERM in self.config_entry.data
        if user_input is not None:
            return self.async_create_entry(title="", data=_with_area(user_input) if per_room else user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(step_id="init", data_schema=build_options_schema(current, per_room=per_room))
