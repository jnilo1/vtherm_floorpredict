"""FloorPredictHandler against fake VTherm runtime objects, inside a real hass."""
import json
import os

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vtherm_floorpredict.const import (
    CONF_MODEL_FILE,
    CONF_POWER_W,
    CONF_TARGET_VTHERM,
    DEFAULT_OPTIONS,
    DOMAIN,
)
from custom_components.vtherm_floorpredict.factory import FloorPredictHandlerFactory
from custom_components.vtherm_floorpredict.floorpredict.algo import FloorPredictAlgorithm
from custom_components.vtherm_floorpredict.floorpredict.model import LEGACY_PRIOR_PARAMS, PRIOR_PARAMS, PRIOR_POWER_W, PRIOR_VERSION
from custom_components.vtherm_floorpredict.handler import FloorPredictHandler

from .fakes.runtime import FakeScheduler, FakeThermostat


def _write_model(hass, name, params, extra=None):
    d = hass.config.path("vtherm_floorpredict")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"params": params, **(extra or {})}, f)
    return path


async def _build(hass, *, power=595, model_file="", scheduler=None, entry_options=None):
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS), title="FloorPredict defaults").add_to_hass(hass)
    if entry_options is not None:
        MockConfigEntry(
            domain=DOMAIN, unique_id=f"{DOMAIN}-uid_bureau",
            data={CONF_TARGET_VTHERM: "uid_bureau", CONF_POWER_W: power, CONF_MODEL_FILE: model_file, **entry_options},
        ).add_to_hass(hass)
    t = FakeThermostat(hass, scheduler=scheduler)
    handler = FloorPredictHandlerFactory().create(t)
    t._algo_handler = handler
    handler.init_algorithm()
    if scheduler is not None:
        handler.on_scheduler_ready(scheduler)
    await handler.async_added_to_hass()
    return t, handler


async def test_factory_name_and_init_without_power_gives_no_model(hass):
    assert FloorPredictHandlerFactory().name == "floorpredict"
    t, handler = await _build(hass, entry_options=None)  # only global defaults: power 0
    assert isinstance(t.prop_algorithm, FloorPredictAlgorithm)
    assert t.prop_algorithm.params is None and t.prop_algorithm.mode == "fallback"
    assert t.prop_algorithm.model_source == "none"


async def test_power_without_file_uses_scaled_defaults(hass):
    t, _ = await _build(hass, power=595, entry_options={})
    algo = t.prop_algorithm
    assert algo.model_source == f"prior:{PRIOR_VERSION}"
    assert algo.params.power_w == 595 and algo.params.C_s == pytest.approx(PRIOR_PARAMS["C_s"] * 595 / PRIOR_POWER_W)
    assert algo.mode == "predictive"


async def test_model_file_is_loaded_and_reloaded(hass):
    params = {**LEGACY_PRIOR_PARAMS, "C_s": 2000.0}
    _write_model(hass, "bureau.json", params, {"rmse_C": 0.05})
    t, handler = await _build(hass, power=595, entry_options={})
    algo = t.prop_algorithm
    assert algo.model_source == "file:bureau.json"
    assert algo.params.C_s == 2000.0 and algo.params.power_w == 595
    # reload after editing the file
    _write_model(hass, "bureau.json", {**LEGACY_PRIOR_PARAMS, "C_s": 3000.0})
    await handler.service_reload_floorpredict_model()
    assert t.prop_algorithm.params.C_s == 3000.0
    assert t.written == 1


async def test_explicit_model_file_name(hass):
    _write_model(hass, "autre.json", {**LEGACY_PRIOR_PARAMS, "C_s": 2500.0})
    t, _ = await _build(hass, power=595, model_file="autre.json", entry_options={})
    assert t.prop_algorithm.model_source == "file:autre.json"
    assert t.prop_algorithm.params.C_s == 2500.0


async def test_invalid_model_file_keeps_defaults(hass, caplog):
    d = hass.config.path("vtherm_floorpredict")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "bureau.json"), "w") as f:
        f.write("{not json")
    t, _ = await _build(hass, power=595, entry_options={})
    assert t.prop_algorithm.model_source == f"prior:{PRIOR_VERSION}"
    assert "unreadable" in caplog.text


async def test_control_heating_drives_scheduler_and_receipts(hass):
    sched = FakeScheduler()
    t, handler = await _build(hass, power=595, scheduler=sched, entry_options={})
    assert sched.min_activation_delay == 0
    t.current_temperature = 19.0
    await handler.control_heating(timestamp=object())
    assert sched.calls[-1] == ("heat", 1.0, True)  # first decision: changed -> forced cycle
    assert t.prop_algorithm.trace.last == 1.0  # receipt consumed
    # same decision at the next periodic pass: no forced restart
    await handler.control_heating(timestamp=None)
    assert sched.calls[-1] == ("heat", 1.0, False)
    # hard cut mid-cycle -> immediate forced restart at 0
    t.current_temperature = 19.9
    await handler.control_heating(timestamp=None)
    assert sched.calls[-1] == ("heat", 0.0, True)
    assert t.prop_algorithm.controller.state.last_reason == "hard_cut"


async def test_control_heating_off_mode_and_unknown_temperature(hass):
    sched = FakeScheduler()
    t, handler = await _build(hass, power=595, scheduler=sched, entry_options={})
    await handler.control_heating(timestamp=object())
    n = len(sched.calls)
    t.vtherm_hvac_mode = "off"
    t.is_device_active = True
    await handler.control_heating(timestamp=object())
    assert t.turn_off_calls == 1 and len(sched.calls) == n
    assert t._on_time_sec == 0 and t._off_time_sec == 900
    t.is_device_active = False
    await handler.control_heating(timestamp=object())
    assert sched.cancelled == 1
    t.vtherm_hvac_mode = "heat"
    t.current_temperature = None
    await handler.control_heating(timestamp=object())
    assert len(sched.calls) == n  # None on_percent: switch state untouched


async def test_state_persists_across_handler_instances(hass):
    sched = FakeScheduler()
    t, handler = await _build(hass, power=595, scheduler=sched, entry_options={})
    await handler.control_heating(timestamp=object())
    await handler._store.save_now(t.prop_algorithm)
    t2 = FakeThermostat(hass, scheduler=FakeScheduler())
    h2 = FloorPredictHandler(t2)
    h2.init_algorithm()
    await h2.async_added_to_hass()
    assert t2.prop_algorithm.controller.state.heating is True
    assert t2.prop_algorithm.on_percent == 1.0


async def test_services_and_attributes(hass):
    sched = FakeScheduler()
    t, handler = await _build(hass, power=595, scheduler=sched, entry_options={})
    await handler.control_heating(timestamp=object())
    assert t.prop_algorithm.decisions == 1
    await handler.service_reset_floorpredict_state()
    assert t.prop_algorithm.decisions == 1  # reset then forced recalculation
    assert t.written == 1
    t.update_custom_attributes()
    specific = t._attr_extra_state_attributes["specific_states"]
    assert specific["floorpredict_mode"] == "predictive" and specific["floorpredict_model"] == f"prior:{PRIOR_VERSION}"
    assert "regulation_diagnostics" in specific


async def test_recalc_timer_follows_hvac_mode(hass):
    sched = FakeScheduler()
    t, handler = await _build(hass, power=595, scheduler=sched, entry_options={})
    await handler.async_startup()
    assert handler._recalc_timer_remove is not None
    t.vtherm_hvac_mode = "off"
    await handler.on_state_changed(True)
    assert handler._recalc_timer_remove is None
    handler.remove()
    await hass.async_block_till_done()


async def test_minimal_delays_keep_vtherm_values_when_plugin_option_is_zero(hass):
    sched = FakeScheduler()
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS), title="FloorPredict defaults").add_to_hass(hass)
    t = FakeThermostat(hass, scheduler=sched, entry_infos={"minimal_activation_delay": 10, "minimal_deactivation_delay": 0})
    handler = FloorPredictHandler(t)
    handler.init_algorithm()
    assert t.minimal_activation_delay == 10 and sched.min_activation_delay == 10
    assert t.minimal_deactivation_delay == 0


async def test_power_falls_back_to_vtherm_device_power(hass):
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS), title="FloorPredict defaults").add_to_hass(hass)
    t = FakeThermostat(hass, entry_infos={"device_power": 890.0, "power_unit": "w"})
    FloorPredictHandler(t).init_algorithm()
    assert t.prop_algorithm.params.power_w == 890.0 and t.prop_algorithm.model_source == f"prior:{PRIOR_VERSION}"
    t2 = FakeThermostat(hass, entry_infos={"device_power": 0.89, "power_unit": "kW"})
    FloorPredictHandler(t2).init_algorithm()
    assert t2.prop_algorithm.params.power_w == pytest.approx(890.0)
    t3 = FakeThermostat(hass, entry_infos={"device_power": "n/a"})
    FloorPredictHandler(t3).init_algorithm()
    assert t3.prop_algorithm.params is None


async def test_measurement_time_is_read_from_vtherm(hass):
    from datetime import datetime, timedelta, timezone

    sched = FakeScheduler()
    t, handler = await _build(hass, power=595, scheduler=sched, entry_options={})
    algo = t.prop_algorithm
    measured = datetime.now(timezone.utc) - timedelta(minutes=20)
    t.last_temperature_measure = measured
    await handler.control_heating(timestamp=object())
    assert algo.last_measurement_ts == pytest.approx(measured.timestamp())
    assert algo.diagnostics()["measurement_age_min"] == pytest.approx(20.0, abs=0.2)
    # outside the declared contract (naive, or not a datetime): no date, the last one is kept
    for bad in (datetime(2026, 11, 4, 12, 0, 0), "garbage", None):
        t.last_temperature_measure = bad
        handler._note_measurement(algo)
        assert algo.last_measurement_ts == pytest.approx(measured.timestamp()), bad


async def test_both_calls_of_a_state_change_read_the_same_dates(hass):
    """On every state change VTherm calls the algorithm directly (recalculate), then
    through the handler. Only the handler's call used to refresh the date of the value: a write of
    the sensor not yet taken by VTherm (same value, new date) then changed the key of the repeated
    call between the two, and the second call decided again (it cut a resumed partial pulse that
    had just started; seen with the real VTherm under Home Assistant 2026.2, which delivers the
    state events one loop iteration later). The dates are now read at every calculation."""
    from datetime import datetime, timedelta, timezone

    room = "sensor.therm_chambre_temperature"
    t, handler = await _build(hass, power=595, scheduler=FakeScheduler(), entry_options={})
    t._temp_sensor_entity_id, t._last_seen_temp_sensor_entity_id = room, None
    algo = t.prop_algorithm
    now = datetime.now(timezone.utc)
    t1 = now - timedelta(minutes=20)
    hass.states.async_set(room, "18.85", {"unit_of_measurement": "°C"}, timestamp=t1.timestamp())
    t.current_temperature, t.last_temperature_measure = 18.85, t1
    await handler.control_heating(timestamp=object())
    assert algo.last_measurement_ts == pytest.approx(t1.timestamp(), abs=0.01)
    # the sensor reports the same value again; VTherm has not taken the event yet
    t2 = now - timedelta(seconds=1)
    hass.states.async_set(room, "18.85", {"unit_of_measurement": "°C"}, force_update=True, timestamp=t2.timestamp())
    # a state change (setpoint): VTherm's direct call, then the handler's, same instant and inputs
    t.target_temperature = 20.5
    n = algo.decisions
    algo.calculate(t.target_temperature, t.current_temperature, t.current_outdoor_temperature,
                   hvac_mode=t.vtherm_hvac_mode, power_shedding=False, force=True)
    assert algo.decisions == n + 1
    assert algo.last_measurement_ts == pytest.approx(t2.timestamp(), abs=0.01)    # read at the direct call
    await handler.control_heating(force=True)
    assert algo.decisions == n + 1                                                 # the same evaluation
