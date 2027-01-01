"""Stand-ins for the VTherm runtime thermostat and its cycle scheduler."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Receipt:
    applied_on_percent: float
    hvac_mode: str = "heat"
    requested_on_percent: float = 0.0
    is_repeat: bool = False


class FakeScheduler:
    def __init__(self) -> None:
        self.min_activation_delay = 0
        self.min_deactivation_delay = 0
        self.is_cycle_running = False
        self.calls: list[tuple[str, float, bool]] = []
        self.cancelled = 0
        self._receipt_cbs: list = []
        self._start_cbs: list = []

    def register_command_receipt_callback(self, cb):
        self._receipt_cbs.append(cb)

        def _remove():
            self._receipt_cbs.remove(cb)

        return _remove

    def register_cycle_start_callback(self, cb):
        self._start_cbs.append(cb)

    def register_cycle_end_callback(self, cb):
        pass

    async def start_cycle(self, hvac_mode, on_percent, force=False, **_):
        self.calls.append((str(hvac_mode), on_percent, force))
        self.is_cycle_running = True
        for cb in list(self._receipt_cbs):
            await cb(Receipt(applied_on_percent=on_percent, hvac_mode=str(hvac_mode), requested_on_percent=on_percent))
        for cb in list(self._start_cbs):
            await cb(on_percent * 900, (1 - on_percent) * 900, on_percent, hvac_mode)

    async def cancel_cycle(self):
        self.cancelled += 1
        self.is_cycle_running = False


class FakeThermostat:
    """Only what FloorPredictHandler touches."""

    def __init__(self, hass, name="Bureau", unique_id="uid_bureau", cycle_min=15, entry_infos=None, scheduler=None):
        self.hass = hass
        self.name = name
        self.unique_id = unique_id
        self.entity_id = "climate.chauffage_bureau"
        self.cycle_min = cycle_min
        self.entry_infos = entry_infos or {}
        self.cycle_scheduler = scheduler
        self.prop_algorithm = None
        self.minimal_activation_delay = 0
        self.minimal_deactivation_delay = 0
        self.current_temperature = 19.0
        # VTherm's room sensor and last seen option: no entity known here, option off, so
        # VTherm's measurement date stands for the value (as before 0.4.7)
        self._temp_sensor_entity_id = None
        self._last_seen_temp_sensor_entity_id = None
        self.current_outdoor_temperature = 5.0
        self.target_temperature = 19.5
        self.last_temperature_slope = 0.0
        self.vtherm_hvac_mode = "heat"
        self.is_overpowering_detected = False
        self.is_device_active = False
        self.turn_off_calls = 0
        self.control_heating_calls = 0
        self.written = 0
        self._attr_extra_state_attributes = {"specific_states": {}}
        self.proportional_function = "floorpredict"

    def __str__(self):
        return f"VTherm-{self.name}"

    @property
    def on_percent(self):
        return self.prop_algorithm.on_percent if self.prop_algorithm else None

    async def async_underlying_entity_turn_off(self):
        self.turn_off_calls += 1
        self.is_device_active = False

    async def async_control_heating(self, timestamp=None, force=False):
        self.control_heating_calls += 1
        await self._algo_handler.control_heating(timestamp, force)

    def update_custom_attributes(self):
        self._algo_handler.update_attributes()

    def async_write_ha_state(self):
        self.written += 1
