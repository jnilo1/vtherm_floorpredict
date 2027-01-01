"""Every name is taken from pytest_homeassistant.common (PEP 562 delegation, nothing redefined)."""
from pytest_homeassistant import common as _common


def __getattr__(name):
    return getattr(_common, name)
