"""Minimal stand-in so that vtherm_floorpredict's manifest dependency resolves in tests. Like the real
VTherm, its setup builds the API with VTherm's own subclass (FloorPredict never builds a bare one)."""
from vtherm_api.vtherm_api import VThermAPI


class StubVersatileThermostatAPI(VThermAPI):
    """Stands for VersatileThermostatAPI."""


async def async_setup(hass, config):
    StubVersatileThermostatAPI.get_vtherm_api(hass)
    return True
