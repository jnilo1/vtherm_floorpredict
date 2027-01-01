import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# HA-free package importable as `floorpredict`
sys.path.insert(0, os.path.join(ROOT, "custom_components", "vtherm_floorpredict"))
# integration importable as `custom_components.vtherm_floorpredict`
sys.path.insert(0, ROOT)
# stub `versatile_thermostat` integration (manifest dependency); custom_components
# is a namespace package so both directories merge
sys.path.insert(0, os.path.join(ROOT, "tests", "stubs"))
# vtherm_api 0.14.1, the minimum of FloorPredict (scripts/fetch_test_deps.sh puts it there).
# FLOORPREDICT_VTHERM_API_DIR: another copy.
_VENDOR = os.environ.get("FLOORPREDICT_VTHERM_API_DIR") or os.path.join(ROOT, ".vendor", "vtherm-api-0.14.1")
if os.path.isdir(_VENDOR):
    sys.path.insert(0, _VENDOR)

try:
    import homeassistant  # noqa: F401

    pytest_plugins = ["pytest_homeassistant_custom_component"]
    HA_AVAILABLE = True
except ImportError:  # HA-free venv: HA tests are skipped
    HA_AVAILABLE = False


@pytest.fixture(autouse=True)
def french_texts():
    """The texts of the journal follow the language of Home Assistant: the core tests read them in
    French (both languages are compared in test_texts.py). The HA handler sets it by itself."""
    from floorpredict.texts import set_language

    set_language("fr")
    yield
    set_language(None)


def pytest_ignore_collect(collection_path, config):
    if not HA_AVAILABLE and collection_path.name.startswith("test_ha_"):
        return True
    return None


if HA_AVAILABLE:

    @pytest.fixture(autouse=True)
    def auto_enable_custom_integrations(enable_custom_integrations):
        yield

    @pytest.fixture(autouse=True)
    def clean_floorpredict_model_dir():
        """The HA test config directory is shared by every test and run: model and attestation
        files written by one test must not reach the next one."""
        import shutil

        from pytest_homeassistant_custom_component.common import get_test_config_dir

        path = get_test_config_dir("vtherm_floorpredict")
        shutil.rmtree(path, ignore_errors=True)
        yield
        shutil.rmtree(path, ignore_errors=True)

    @pytest.fixture(autouse=True)
    def remove_floorpredict_handlers(request):
        """Every FloorPredict handler a test builds is removed at its end, as VTherm does when it
        removes the entity (remove() cancels the deferred call and the relay follow-up). The test
        helper of HA 2026.9 fails a test on a lingering timer; the 2026.2 one did not check."""
        if "hass" not in request.fixturenames:
            yield
            return
        from custom_components.vtherm_floorpredict.handler import FloorPredictHandler

        created = []
        init = FloorPredictHandler.__init__

        def tracking_init(self, *args, **kwargs):
            init(self, *args, **kwargs)
            created.append(self)

        FloorPredictHandler.__init__ = tracking_init
        try:
            yield
        finally:
            FloorPredictHandler.__init__ = init
            for handler in created:
                if not handler._removed:
                    try:
                        handler.remove()
                    except Exception:  # noqa: BLE001 - teardown of a test fake
                        pass
