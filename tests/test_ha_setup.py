"""Integration setup, factory registration and config flow."""
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from vtherm_api.vtherm_api import VThermAPI

from custom_components.vtherm_floorpredict import _register_factory
from custom_components.vtherm_floorpredict.const import CONF_POWER_W, DEFAULT_OPTIONS, DOMAIN

# import every module once so that syntax/import errors surface here
import custom_components.vtherm_floorpredict.config_flow  # noqa: F401
import custom_components.vtherm_floorpredict.device_link  # noqa: F401
import custom_components.vtherm_floorpredict.sensor  # noqa: F401


async def test_register_factory_is_idempotent(hass):
    from custom_components.versatile_thermostat import StubVersatileThermostatAPI

    StubVersatileThermostatAPI.get_vtherm_api(hass)      # VTherm's own API, as VTherm's setup builds it
    _register_factory(hass)
    api = VThermAPI.get_vtherm_api(hass)
    factory = api.get_prop_algorithm("floorpredict")
    assert factory is not None
    _register_factory(hass)
    assert api.get_prop_algorithm("floorpredict") is factory
    assert "floorpredict" in api.list_prop_algorithms()
    VThermAPI.reset_vtherm_api()


async def test_async_setup_registers_services(hass):
    with patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=True):
        assert await async_setup_component(hass, DOMAIN, {})
    assert hass.services.has_service(DOMAIN, "reset_floorpredict_state")
    assert hass.services.has_service(DOMAIN, "reload_floorpredict_model")
    assert VThermAPI.get_vtherm_api(hass).get_prop_algorithm("floorpredict") is not None
    VThermAPI.reset_vtherm_api()


async def test_setup_refused_when_vtherm_too_old(hass):
    with patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=False):
        assert not await async_setup_component(hass, DOMAIN, {})


async def test_config_flow_creates_defaults_then_options(hass):
    with patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=True):
        assert await async_setup_component(hass, DOMAIN, {})
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        assert result["type"] == "create_entry"
        assert result["title"] == "FloorPredict defaults"
        assert result["data"] == DEFAULT_OPTIONS
        await hass.async_block_till_done()
        entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DOMAIN)
        assert entry is not None

        # second run: thermostat selection form
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        assert result["type"] == "form" and result["step_id"] == "thermostat"

        # options flow on the global entry
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] == "form" and result["step_id"] == "init"
        result = await hass.config_entries.options.async_configure(result["flow_id"], user_input={CONF_POWER_W: 595})
        assert result["type"] == "create_entry"
        await hass.async_block_till_done()
        assert entry.options[CONF_POWER_W] == 595
    VThermAPI.reset_vtherm_api()


async def test_sensor_platform_loads_with_no_targets(hass):
    with patch("custom_components.vtherm_floorpredict.async_check_vtherm_version", return_value=True):
        entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=dict(DEFAULT_OPTIONS), title="FloorPredict defaults")
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is config_entries.ConfigEntryState.LOADED
        assert await hass.config_entries.async_unload(entry.entry_id)
    VThermAPI.reset_vtherm_api()


async def test_setup_is_refused_below_the_minimum_vtherm_version(hass):
    """Minimums of 0.5.0: VTherm 10.6.6 (with vtherm_api 0.14.1 in the manifest and Home Assistant
    2026.11 in hacs.json). An older VTherm is refused with a notification, never half set up."""
    import json
    from pathlib import Path
    from types import SimpleNamespace

    from awesomeversion import AwesomeVersion

    from custom_components.vtherm_floorpredict import compatibility

    assert compatibility.MIN_VTHERM_VERSION == "10.6.6"
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "custom_components" / "vtherm_floorpredict" / "manifest.json").read_text())
    assert manifest["requirements"] == ["vtherm_api>=0.14.1"]
    assert json.loads((root / "hacs.json").read_text())["homeassistant"] == "2026.11.0"
    for version, accepted in (("10.6.5", False), ("10.6.6", True), ("11.0.0", True)):
        integration = SimpleNamespace(version=AwesomeVersion(version))
        with patch.object(compatibility, "async_get_integration", return_value=integration), \
                patch.object(compatibility.persistent_notification, "async_create") as create, \
                patch.object(compatibility.persistent_notification, "async_dismiss"):
            assert await compatibility.async_check_vtherm_version(hass) is accepted, version
            assert create.call_count == (0 if accepted else 1)
