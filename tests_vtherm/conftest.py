"""Contract tests of FloorPredict against the real Versatile Thermostat (no stub, no fake scheduler),
on the minimum pair of FloorPredict: published VTherm 10.6.6 and vtherm_api 0.14.1, in the
HA 2026.11.1 environment (``sh scripts/run_suites.sh``).

The copies are put in ``.vendor/`` (git-ignored) by ``scripts/fetch_test_deps.sh``, VTherm
checked file by file against the hashes of the published release. This directory is kept apart from ``tests/``
(whose stub ``versatile_thermostat`` would shadow the real one) and is not in the default
``testpaths``.
"""
import os
import sys
from unittest.mock import patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# FLOORPREDICT_VTHERM_DIR / FLOORPREDICT_VTHERM_API_DIR: run the contract against another VTherm (a directory
# holding custom_components/versatile_thermostat) or vtherm_api copy
VTHERM = os.environ.get("FLOORPREDICT_VTHERM_DIR") or os.path.join(ROOT, ".vendor", "vtherm-10.6.6-published")
VENDOR = os.environ.get("FLOORPREDICT_VTHERM_API_DIR") or os.path.join(ROOT, ".vendor", "vtherm-api-0.14.1")

if not os.path.isdir(os.path.join(VTHERM, "custom_components", "versatile_thermostat")):
    collect_ignore_glob = ["test_*.py"]
    print("tests_vtherm: VTherm 10.6.6 absent, run scripts/fetch_test_deps.sh first", file=sys.stderr)
else:
    # FloorPredict core as `floorpredict`, the integration as `custom_components.vtherm_floorpredict`, the real
    # VTherm as `custom_components.versatile_thermostat` (namespace package), vtherm_api
    sys.path.insert(0, os.path.join(ROOT, "custom_components", "vtherm_floorpredict"))
    sys.path.insert(0, ROOT)
    sys.path.insert(0, VTHERM)
    sys.path.insert(0, VENDOR)

pytest_plugins = ["pytest_homeassistant_custom_component"]


def pytest_runtest_setup():
    from pytest_socket import socket_allow_hosts

    # as the VTherm test suite does
    socket_allow_hosts(allowed=["localhost", "127.0.0.1", "::1"], allow_unix_socket=True)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def skip_notifications():
    """persistent_notification is not loaded in these tests (as in the VTherm suite)."""
    with patch("homeassistant.components.persistent_notification.async_create"), patch(
        "homeassistant.components.persistent_notification.async_dismiss"
    ):
        yield


@pytest.fixture(autouse=True)
def clean_floorpredict_model_dir():
    import shutil

    from pytest_homeassistant_custom_component.common import get_test_config_dir

    path = get_test_config_dir("vtherm_floorpredict")
    shutil.rmtree(path, ignore_errors=True)
    yield
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def reset_vtherm_api():
    """The VTherm API is a process-wide singleton: start each test from a fresh one."""
    yield
    try:
        from vtherm_api.vtherm_api import VThermAPI

        VThermAPI.reset_vtherm_api() if hasattr(VThermAPI, "reset_vtherm_api") else None
    except Exception:  # noqa: BLE001 - best effort
        pass


@pytest.fixture(autouse=True)
def floorpredict_clock_follows_freezer():
    """FloorPredict's default clock is ``time.time`` captured as a default argument at import, which
    freezegun cannot replace: read the (frozen) wall clock at each call instead. Test-only; in
    production the clock is the wall time either way."""
    import time

    from custom_components.vtherm_floorpredict.floorpredict import algo as algo_module

    original = algo_module.FloorPredictAlgorithm.__init__

    def init(self, *args, **kwargs):
        kwargs.setdefault("clock", lambda: time.time())
        original(self, *args, **kwargs)

    with patch.object(algo_module.FloorPredictAlgorithm, "__init__", init):
        yield


@pytest.fixture(autouse=True)
def restore_handler_timer():
    """``build_house(timer_delay_s=...)`` replaces the handler's ``async_call_later``."""
    import custom_components.vtherm_floorpredict.handler as handler_module

    original = handler_module.async_call_later
    yield
    handler_module.async_call_later = original


@pytest.fixture(autouse=True)
def stop_started_patches():
    """Patches started with patch(...).start() in a scenario never leak to the next test."""
    yield
    from unittest.mock import patch as _patch

    _patch.stopall()
