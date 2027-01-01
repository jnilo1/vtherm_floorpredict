#!/bin/sh
# Full suites of FloorPredict on the minimum pair: Home Assistant 2026.11.1, published Versatile
# Thermostat 10.6.6, vtherm_api 0.14.1. Run from the repository root, after scripts/fetch_test_deps.sh.
# Environment (once), with uv:
#   uv venv --python 3.14 .venv-ha
#   uv pip install --python .venv-ha/bin/python "pytest-homeassistant==2026.11.1" numpy scipy \
#     habluetooth==7.1.2 bleak==3.0.2   (the versions HA 2026.11.1 pins; newer ones break the fixtures)
#   (pytest-homeassistant-custom-component must NOT be installed: broken on 2026.11)
# tests/compat lets the test files import pytest_homeassistant_custom_component.common.
# -p no:respx: required by pytest-homeassistant (HA installs its httpx alias before respx is imported).
# FLOORPREDICT_PYTHON: another interpreter than .venv-ha/bin/python.
set -e
COMPAT="$PWD/tests/compat"
PY="${FLOORPREDICT_PYTHON:-.venv-ha/bin/python}"
API="${FLOORPREDICT_VTHERM_API_DIR:-$PWD/.vendor/vtherm-api-0.14.1}"
VT="${FLOORPREDICT_VTHERM_DIR:-$PWD/.vendor/vtherm-10.6.6-published}"
# 1. HA suite (handler, setup, config flow; stub VTherm) with vtherm_api 0.14.1
PYTHONPATH="$COMPAT" FLOORPREDICT_VTHERM_API_DIR="$API" $PY -m pytest -p no:respx -p no:timeout -q -rxXs
# 2. Contract against the published VTherm 10.6.6 archive and vtherm_api 0.14.1
PYTHONPATH="$COMPAT" FLOORPREDICT_VTHERM_DIR="$VT" FLOORPREDICT_VTHERM_API_DIR="$API" \
  timeout 400 $PY -m pytest -p no:respx -p no:timeout -o faulthandler_timeout=30 -q tests_vtherm --tb=short -rxXs
