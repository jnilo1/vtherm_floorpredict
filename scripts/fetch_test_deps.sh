#!/bin/sh
# Test copies of the minimum pair FloorPredict is tested against, into .vendor/ (git-ignored):
# published Versatile Thermostat 10.6.6 and vtherm_api 0.14.1. Run from the repository root.
# VTherm: release archive, every file checked against scripts/versatile_thermostat_10.6.6.sha256.
# vtherm_api: PyPI wheel, sha256 fixed.
set -e
HERE="$PWD/scripts"
VT="$PWD/.vendor/vtherm-10.6.6-published/custom_components/versatile_thermostat"
API="$PWD/.vendor/vtherm-api-0.14.1"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
if ! (cd "$VT" 2>/dev/null && sha256sum -c --quiet "$HERE/versatile_thermostat_10.6.6.sha256" >/dev/null 2>&1); then
  curl -sSfL -o "$TMP/vt.zip" https://github.com/jmcollin78/versatile_thermostat/releases/download/10.6.6/versatile_thermostat.zip
  rm -rf "$VT"; mkdir -p "$VT"; unzip -q "$TMP/vt.zip" -d "$VT"
  (cd "$VT" && sha256sum -c --quiet "$HERE/versatile_thermostat_10.6.6.sha256")
fi
echo "VTherm 10.6.6: files identical to the published release"
if ! grep -q '__version__ = "0.14.1"' "$API/vtherm_api/__init__.py" 2>/dev/null; then
  curl -sSfL -o "$TMP/api.whl" https://files.pythonhosted.org/packages/e5/41/cb9a6283825fb4e8c90c92de78a0c2178028f369259f864e9b98dc12df8d/vtherm_api-0.14.1-py3-none-any.whl
  echo "e035ab2baff074e69f507a715c5bde7887ee3cbff1b623b60b190f123c1bf9e8  $TMP/api.whl" | sha256sum -c --quiet
  rm -rf "$API"; mkdir -p "$API"; unzip -q "$TMP/api.whl" -d "$API"
fi
echo "vtherm_api 0.14.1 present"
