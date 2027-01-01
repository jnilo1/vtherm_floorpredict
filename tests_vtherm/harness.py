"""House of the contract tests: the configuration of a real room on the real VTherm 10.6.2.

Read-only copy of the production config entries: the central configuration
(``safety_delay_min`` 180, ``safety_min_on_percent`` 0.5, ``safety_default_on_percent`` 0.1,
``minimal_activation_delay`` 10 s, power feature), the "Chauffage Chambre" over-switch entry
(``cycle_min`` 30, 880 W, ``proportional_function`` floorpredict, central main/advanced/power/presets
settings) and the "FloorPredict defaults" entry. Entities: an underlying switch, the room and outdoor
temperature sensors, the house power sensor and the subscribed-power number.

Time: ``freezer`` moves the wall clock (``time.time``, ``dt_util.utcnow``) and the monotonic
clock of the loop together; :func:`advance` then fires the timers that came due, in steps.
Frozen time has no processing delay: a cycle started by a decision would end at the very instant
of the next periodic call, and Home Assistant runs the scheduler's cycle end first. In production
the cycle starts a few ms after the call that decided it(partial cycle started
at +3599.7 s, cut decided at +5399.6 s), so the next decision precedes the cycle end.
``latency_s`` (5 ms by default) reproduces that delay before each cycle start requested by the
algorithm; 0 shows the race (see the hazard test).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN, HVACMode
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed_exact

from custom_components.vtherm_floorpredict.const import DEFAULT_OPTIONS, DOMAIN as FLOORPREDICT_DOMAIN

VT_DOMAIN = "versatile_thermostat"
ROOM = "sensor.therm_chambre_temperature"
OUTDOOR = "sensor.thermometre_exterieur_temperature"
POWER = "sensor.teleinfo_papp"
MAX_POWER = "input_number.puissance_souscrite"
RELAY = "switch.relay_floor"
CLIMATE = "climate.chauffage_chambre"

CENTRAL = {
    "auto_start_stop_level": "auto_start_stop_none", "external_temperature_sensor_entity_id": OUTDOOR,
    "lock_automations": False, "lock_users": False, "max_power_sensor_entity_id": MAX_POWER,
    "minimal_activation_delay": 10, "minimal_deactivation_delay": 0, "name": "Central configuration",
    "power_sensor_entity_id": POWER, "power_temp": 7.0, "power_unit": "auto",
    "safety_default_on_percent": 0.1, "safety_delay_min": 180, "safety_min_on_percent": 0.5,
    "step_temperature": 0.1, "temp_max": 23.0, "temp_min": 7.0, "thermostat_type": "thermostat_central_config",
    "tpi_coef_ext": 0.01, "tpi_coef_int": 0.6, "tpi_threshold_high": 0.0, "tpi_threshold_low": 0.0,
    "use_advanced_central_config": False, "use_auto_start_stop_feature": False, "use_central_boiler_feature": False,
    "use_central_mode": False, "use_heating_failure_detection_feature": False, "use_lock_central_config": False,
    "use_main_central_config": False, "use_motion_central_config": False, "use_motion_feature": False,
    "use_power_central_config": False, "use_power_feature": True, "use_presence_central_config": False,
    "use_presence_feature": False, "use_presets_central_config": False, "use_tpi_central_config": False,
    "use_window_central_config": False, "use_window_feature": False,
}

VTHERM_ENTRY = {
    "ac_mode": False, "auto_start_stop_level": "auto_start_stop_none", "auto_tpi_aggressiveness": 1.0,
    "auto_tpi_avg_initial_weight": 1, "auto_tpi_calculation_method": "average", "auto_tpi_continuous_kext": False,
    "auto_tpi_enable_advanced_settings": False, "auto_tpi_heating_rate": 0.552, "auto_tpi_learning_type": "discovery",
    "auto_tpi_mode": True, "cycle_min": 30.0, "device_power": 880.0, "heater_cooling_time": 45,
    "heater_heating_time": 30, "inverse_switch_command": False, "minimal_activation_delay": 10,
    "minimal_deactivation_delay": 0, "name": "Chauffage Chambre", "power_unit": "w",
    "proportional_function": "floorpredict", "step_temperature": 0.1, "temp_max": 35, "temp_min": 7,
    "temperature_sensor_entity_id": ROOM, "thermostat_type": "thermostat_over_switch", "tpi_coef_ext": 0.01,
    "tpi_coef_int": 0.6, "tpi_threshold_high": 0.0, "tpi_threshold_low": 0.0, "underlying_entity_ids": [RELAY],
    "use_advanced_central_config": True, "use_auto_start_stop_feature": False, "use_central_boiler_feature": False,
    "use_central_mode": True, "use_heating_failure_detection_feature": False, "use_lock_central_config": True,
    "use_main_central_config": True, "use_motion_central_config": False, "use_motion_feature": False,
    "use_power_central_config": True, "use_power_feature": True, "use_presence_central_config": False,
    "use_presence_feature": False, "use_presets_central_config": True, "use_tpi_central_config": False,
    "use_window_central_config": False, "use_window_feature": False, "used_by_controls_central_boiler": False,
}
VTHERM_OPTIONS = {
    "auto_tpi_aggressiveness": 0.7, "auto_tpi_heating_rate": 860.0, "auto_tpi_learning_type": "discovery",
    "auto_tpi_mode": True, "heater_cooling_time": 45, "heater_heating_time": 20,
    "heating_failure_detection_delay": 60, "use_heating_failure_detection_feature": False,
}
FLOORPREDICT_DEFAULTS = {
    "floorpredict_hard_cut_delta_c": 0.3, "floorpredict_margin_c": 0.0, "floorpredict_min_off_min": 60, "floorpredict_model_file": "",
    "floorpredict_partial_pulse": True, "floorpredict_power_w": 0, "floorpredict_relight_delta_c": 0.1,
    "minimal_activation_delay": 0, "minimal_deactivation_delay": 0,
}


class Relay(SwitchEntity):
    """Underlying switch that records every state change with the wall time."""

    _attr_should_poll = False

    def __init__(self, entity_id: str, confirm_delay_s: float = 0.0) -> None:
        self.entity_id = entity_id
        self._attr_name = entity_id
        self._attr_unique_id = entity_id
        self._attr_is_on = False
        self.changes: list[tuple[float, bool]] = []
        # a Zigbee relay reports its new state some time after the command
        self.confirm_delay_s = confirm_delay_s
        self.commands: list[tuple[float, bool]] = []

    def _set(self, on: bool) -> None:
        if on != self._attr_is_on:
            self.changes.append((dt_util.utcnow().timestamp(), on))
        self._attr_is_on = on
        self.async_write_ha_state()

    def _command(self, on: bool) -> None:
        self.commands.append((dt_util.utcnow().timestamp(), on))
        if not self.confirm_delay_s:
            self._set(on)
            return
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_call_later

        @callback
        def _confirm(_now) -> None:
            self._set(on)

        async_call_later(self.hass, self.confirm_delay_s, _confirm)

    async def async_turn_on(self, **kwargs) -> None:
        self._command(True)

    async def async_turn_off(self, **kwargs) -> None:
        self._command(False)

    def on_intervals(self, until: float) -> list[tuple[float, float]]:
        out, start = [], None
        for ts, on in self.changes:
            if on and start is None:
                start = ts
            elif not on and start is not None:
                out.append((start, ts))
                start = None
        if start is not None:
            out.append((start, until))
        return out


@dataclass
class House:
    hass: object
    freezer: object
    relay: Relay
    vtherm: object
    entry: MockConfigEntry
    decisions: list = field(default_factory=list)   # (ts, reason, on_percent, setpoint)

    @property
    def algo(self):
        return self.vtherm.prop_algorithm

    @property
    def handler(self):
        return self.vtherm._algo_handler  # pylint: disable=protected-access

    @property
    def now(self) -> float:
        return dt_util.utcnow().timestamp()

    def decisions_since(self, ts: float) -> list:
        return [d for d in self.decisions if d[0] >= ts]

    def set_room(self, value: float) -> None:
        self.hass.states.async_set(ROOM, f"{value:.2f}", {"unit_of_measurement": "°C", "device_class": "temperature"},
                                   force_update=True)

    def set_outdoor(self, value: float) -> None:
        self.hass.states.async_set(OUTDOOR, f"{value:.1f}", {"unit_of_measurement": "°C", "device_class": "temperature"},
                                   force_update=True)

    def set_house_power(self, watts: float) -> None:
        # the production teleinfo sensor and subscribed power are in VA
        self.hass.states.async_set(POWER, f"{watts:.0f}", {"unit_of_measurement": "VA"}, force_update=True)

    async def settle(self) -> None:
        await self.hass.async_block_till_done()

    async def advance(self, seconds: float, step: float = 1.0) -> None:
        """Move both clocks by ``seconds``, firing the timers that come due, ``step`` by ``step``."""
        left = seconds
        while left > 1e-9:
            d = min(step, left)
            self.freezer.tick(timedelta(seconds=d))
            # exact: async_fire_time_changed adds 0.5 s (random offset of the HA interval
            # timers) and would fire timers up to 0.5 s early
            async_fire_time_changed_exact(self.hass)
            await self.hass.async_block_till_done()
            left -= d


def _instrument(house: House, latency_s: float) -> None:
    """Decision log, and the processing delay before a cycle start requested by the algorithm
    (the automatic restart at a cycle end is not delayed)."""
    controller = house.algo.controller
    update = controller.update

    def logged_update(ts, t_air, t_ext, setpoint, *args, **kwargs):
        d = update(ts, t_air, t_ext, setpoint, *args, **kwargs)
        house.decisions.append((ts, d.reason, d.on_percent, setpoint))
        return d

    controller.update = logged_update
    scheduler = house.vtherm.cycle_scheduler
    start_cycle = scheduler.start_cycle

    async def delayed_start(hvac_mode, on_percent, force=False, _from_cycle_end=False, **kwargs):
        if latency_s and not _from_cycle_end:
            house.freezer.tick(timedelta(seconds=latency_s))
        return await start_cycle(hvac_mode, on_percent, force, _from_cycle_end, **kwargs)

    scheduler.start_cycle = delayed_start


async def restart_vtherm(house: House, republish=None, latency_s: float = 0.005, downtime_s: float = 0.0) -> None:
    """Restart of the thermostat as at a Home Assistant restart: the VTherm entry is unloaded
    (FloorPredict saves its state), ``republish()`` lets the sensors publish again (an MQTT sensor gets
    its cached value back at start, with a new ``last_updated``), the entry is set up again
    (VTherm starts, FloorPredict loads its state). ``downtime_s``: time spent with the entry unloaded
    (Home Assistant down), no timer fired. The notifications of Home Assistant are not kept
    across a real restart; here they are mocked by the scenario."""
    hass = house.hass
    assert await hass.config_entries.async_unload(house.entry.entry_id)
    await hass.async_block_till_done()
    if downtime_s:
        house.freezer.tick(timedelta(seconds=downtime_s))
    if republish is not None:
        republish()
        await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(house.entry.entry_id)
    await hass.async_block_till_done()
    house.vtherm = next(e for e in hass.data[CLIMATE_DOMAIN].entities if e.entity_id == CLIMATE)
    _instrument(house, latency_s)


async def _add_relay(hass, confirm_delay_s: float = 0.0) -> Relay:
    # The switch integration itself, as MQTT loads it in production: it registers switch.turn_on and
    # turn_off. VTherm up to 12 loaded it through its own switch platform, removed in VTherm 13.
    assert await async_setup_component(hass, SWITCH_DOMAIN, {})
    relay = Relay(RELAY, confirm_delay_s)
    await hass.data[SWITCH_DOMAIN].async_add_entities([relay])
    await hass.async_block_till_done()
    return relay


async def build_house(hass, freezer, *, start="2026-11-12T08:00:00+01:00", room=18.85, outdoor=8.0,
                      setpoint=19.0, house_power=900.0, floorpredict_options=None, phase_s=0.0,
                      latency_s=0.005, timer_delay_s=0.0, relay_confirm_s=0.0, vtherm_data=None) -> House:
    """FloorPredict, the central configuration and the room set up as in production, heating at
    ``setpoint`` (the user set the room's own target, not a preset). ``phase_s``: delay between
    the switch to heat (start of the 120 s recalculation of FloorPredict and of the cycle-long
    interval of VTherm) and the setpoint change that starts the pulse, so that the deadlines of
    the pulse do not coincide with the periodic calls."""
    freezer.move_to(start)
    await hass.config.async_set_time_zone("Europe/Paris")
    if timer_delay_s:
        # a late Home Assistant loop: every one-shot timer of the FloorPredict handler (deferred
        # decision, end of a partial cycle, end of a minimum duration) fires this much later
        # (restored after the test by the conftest fixture)
        import custom_components.vtherm_floorpredict.handler as handler_module

        call_later = handler_module.async_call_later
        handler_module.async_call_later = lambda h, delay, action: call_later(h, delay + timer_delay_s, action)
    # production order: every entry is set up while Home Assistant starts, then the "started"
    # event lets VTherm link its entities and start the central power manager
    hass.set_state(CoreState.starting)
    hass.states.async_set(MAX_POWER, "12000.0", {"unit_of_measurement": "VA"})
    House(hass, freezer, None, None, None).set_house_power(house_power)
    h = House(hass, freezer, None, None, None)
    h.set_room(room)
    h.set_outdoor(outdoor)
    relay = await _add_relay(hass, relay_confirm_s)

    fp = MockConfigEntry(domain=FLOORPREDICT_DOMAIN, unique_id=FLOORPREDICT_DOMAIN, title="FloorPredict defaults",
                         data={**DEFAULT_OPTIONS, **FLOORPREDICT_DEFAULTS, **(floorpredict_options or {})})
    fp.add_to_hass(hass)
    assert await hass.config_entries.async_setup(fp.entry_id)
    await hass.async_block_till_done()

    central = MockConfigEntry(domain=VT_DOMAIN, title="Central configuration", data=CENTRAL)
    central.add_to_hass(hass)
    assert await hass.config_entries.async_setup(central.entry_id)
    await hass.async_block_till_done()

    # vtherm_data: settings added to the room entry (e.g. the last seen sensor option)
    entry = MockConfigEntry(domain=VT_DOMAIN, title="Chauffage Chambre", data={**VTHERM_ENTRY, **(vtherm_data or {})},
                            options=VTHERM_OPTIONS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    vtherm = next(e for e in hass.data[CLIMATE_DOMAIN].entities if e.entity_id == CLIMATE)
    house = House(hass, freezer, relay, vtherm, entry)
    _instrument(house, latency_s)
    await vtherm.async_set_hvac_mode(HVACMode.HEAT)
    await hass.async_block_till_done()
    if phase_s:
        await house.advance(phase_s, step=min(phase_s, 1.0))
    await vtherm.async_set_temperature(temperature=setpoint)
    await hass.async_block_till_done()
    return house
