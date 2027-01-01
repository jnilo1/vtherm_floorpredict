"""Compatibility alias, test harness only: HA 2026.11 replaces the community package
pytest-homeassistant-custom-component (abandoned, broken on 2026.11) by the core package
pytest-homeassistant, which loads itself as a pytest plugin. This alias lets the existing test
files run unchanged (same bytes, same SHA-256) on HA 2026.11.1. It defines no fixture or hook:
the conftest's `pytest_plugins = ["pytest_homeassistant_custom_component"]` loads this empty
module, and the fixtures come from pytest-homeassistant itself.

Use: PYTHONPATH=tests/compat, with pytest-homeassistant==2026.11.1
installed and pytest-homeassistant-custom-component NOT installed.
"""
