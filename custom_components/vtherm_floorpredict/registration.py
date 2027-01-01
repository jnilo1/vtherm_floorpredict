"""Registration of the FloorPredict factory in the API VTherm uses.

VTherm keeps its API (and the plugin registry) while plugins are registered, since 10.6.5: the
factory registered at FloorPredict's setup stays across the unload and reload of VTherm's entries.
A thermostat set up before FloorPredict (installation while Home Assistant runs) is reloaded by
``async_setup_entry``. Both are checked on the real VTherm by ``tests_vtherm/test_factory.py``
and ``tests_vtherm/test_hot_install.py``.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from vtherm_api.const import VTHERM_API_NAME

from .const import PROP_FUNCTION_FLOORPREDICT, VT_DOMAIN


def ensure_registered(hass: HomeAssistant) -> bool:
    """The FloorPredict factory is in the API VTherm uses (idempotent). False when VTherm has no API:
    FloorPredict never builds one (a bare ``VThermAPI`` is an incomplete object VTherm would use)."""
    from .factory import FloorPredictHandlerFactory  # pylint: disable=import-outside-toplevel

    data = hass.data.get(VT_DOMAIN)
    api = data.get(VTHERM_API_NAME) if isinstance(data, dict) else None
    if api is None:
        return False
    if api.get_prop_algorithm(PROP_FUNCTION_FLOORPREDICT) is None:
        api.register_prop_algorithm(FloorPredictHandlerFactory())
    return True
