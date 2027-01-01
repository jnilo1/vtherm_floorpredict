"""Registration of the FloorPredict factory in VTherm's API, at the level of the module (the real
VTherm paths are in tests_vtherm/test_factory.py and tests_vtherm/test_hot_install.py)."""
from vtherm_api.const import VTHERM_API_NAME

from custom_components.versatile_thermostat import StubVersatileThermostatAPI
from custom_components.vtherm_floorpredict import registration

VT = "versatile_thermostat"


def _api(hass):
    return (hass.data.get(VT) or {}).get(VTHERM_API_NAME)


async def test_never_builds_an_api(hass):
    assert registration.ensure_registered(hass) is False      # VTherm has no API: nothing is built
    assert _api(hass) is None


async def test_registers_once_in_vtherm_s_api(hass):
    StubVersatileThermostatAPI.get_vtherm_api(hass)
    assert registration.ensure_registered(hass)
    api = _api(hass)
    factory = api.get_prop_algorithm("floorpredict")
    assert factory is not None
    assert registration.ensure_registered(hass) and api.get_prop_algorithm("floorpredict") is factory  # idempotent
    assert _api(hass) is api and type(api) is StubVersatileThermostatAPI
