# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
"""Check the Versatile Thermostat version before registering FloorPredict."""
from awesomeversion import AwesomeVersion, AwesomeVersionException
from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.loader import LoaderError, async_get_integration
from vtherm_api.log_collector import get_vtherm_logger

from .const import DOMAIN

# Minimum versions, the pair the test suites run against. Home Assistant >= 2026.11 (hacs.json), vtherm_api >= 0.14.1
# (manifest.json).
MIN_VTHERM_VERSION = "10.6.6"
NOTIFICATION_ID = f"{DOMAIN}_vtherm_version"
_LOGGER = get_vtherm_logger(__name__)


async def async_check_vtherm_version(hass: HomeAssistant) -> bool:
    """Notify and refuse setup unless VT meets the minimum supported version."""
    installed = "?"
    compatible = False
    try:
        integration = await async_get_integration(hass, "versatile_thermostat")
        version = integration.version
        if version is not None:
            installed = str(version) or "?"
            compatible = version.valid and version >= AwesomeVersion(MIN_VTHERM_VERSION)
    except (LoaderError, AwesomeVersionException):
        compatible = False
    if compatible:
        persistent_notification.async_dismiss(hass, NOTIFICATION_ID)
        return True
    _LOGGER.error(
        "FloorPredict requires Versatile Thermostat >= %s; installed: %s. Setup refused",
        MIN_VTHERM_VERSION, installed,
    )
    persistent_notification.async_create(
        hass,
        f"FloorPredict requires Versatile Thermostat {MIN_VTHERM_VERSION} or later. "
        f"Installed version: {installed}. Update Versatile Thermostat, then restart Home Assistant.",
        title="FloorPredict cannot start",
        notification_id=NOTIFICATION_ID,
    )
    return False
