"""Silent room sensor in frost by mild weather, on the real VTherm: the relay stays open, and the backup
heating really comes back on the relay in three cases: outdoor temperature under the threshold, outdoor reading lost,
restart without history."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from custom_components.versatile_thermostat.vtherm_preset import VThermPreset

from .harness import build_house, restart_vtherm

HOUR = 3600.0
CYCLE = 1800.0
OPTIONS = {"floorpredict_backup_mild_cut": True, "floorpredict_backup_outdoor_min_c": 5.0,
           "floorpredict_backup_outdoor_duration_h": 4, "floorpredict_backup_outdoor_max_age_h": 2}


@pytest.fixture(autouse=True)
def _no_notification():
    with patch("custom_components.vtherm_floorpredict.handler.persistent_notification.async_create"):
        yield


async def _run(h, hours, outdoor=8.0):
    """Time goes by, the room sensor silent; the outdoor one publishes every 30 min (None: silent)."""
    for k in range(int(hours * 2)):
        await h.advance(CYCLE, step=30.0)
        if outdoor is not None:
            h.set_outdoor(outdoor + 0.1 * (k % 2))
            await h.settle()


def _duty(h, a, b):
    return sum(max(0.0, min(e, b) - max(s, a)) for s, e in h.relay.on_intervals(b)) / (b - a)


async def _in_mild_cut(hass, freezer, options=OPTIONS):
    h = await build_house(hass, freezer, room=16.0, setpoint=7.0, floorpredict_options=options)
    # the user asks for frost protection (the presets of this house have no temperature entity here)
    h.vtherm.requested_state.set_preset(VThermPreset.FROST)
    await _run(h, 5.0)
    assert h.algo.sensor_dead
    return h


async def test_relay_open_in_mild_weather_then_cold(hass, freezer):
    h = await _in_mild_cut(hass, freezer)
    assert h.algo.backup_reason == "mild"
    t = h.now
    await _run(h, 3.0)
    assert _duty(h, t, h.now) == 0.0 and not h.vtherm.safety_manager.is_safety_detected
    h.set_outdoor(4.5)
    await h.settle()
    cold = h.now
    await h.advance(130.0, step=1.0)
    assert h.relay.is_on and h.algo.backup_reason == "cold"          # within one recalculation
    await _run(h, 2.0, outdoor=4.0)
    assert _duty(h, cold + CYCLE, h.now) == pytest.approx(0.1, abs=0.03)
    # comfort asked for during the silence keeps the backup power
    h.vtherm.requested_state.set_preset(VThermPreset.COMFORT)
    await _run(h, 1.0)
    assert h.algo.backup_reason == "not_frost" and h.algo.on_percent == pytest.approx(0.1)


async def test_outdoor_reading_lost_during_the_cut(hass, freezer):
    h = await _in_mild_cut(hass, freezer)
    assert h.algo.backup_reason == "mild" and not h.relay.is_on
    lost = h.now
    await _run(h, 2.5, outdoor=None)
    assert h.algo.backup_reason == "outdoor_unknown"
    ons = [s for s, _e in h.relay.on_intervals(h.now) if s > lost]
    assert ons and 2 * HOUR < ons[0] - lost <= 2 * HOUR + 180.0
    t = h.now
    await _run(h, 2.0, outdoor=None)
    assert _duty(h, t, h.now) == pytest.approx(0.1, abs=0.03)


@pytest.mark.parametrize("downtime_s", [60.0, 6 * HOUR], ids=["short", "history_lost"])
async def test_restart_during_the_cut(hass, freezer, downtime_s):
    h = await _in_mild_cut(hass, freezer)
    assert h.algo.backup_reason == "mild"

    def republish():
        h.set_room(16.0)
        h.set_outdoor(8.1)

    await restart_vtherm(h, republish=republish, downtime_s=downtime_s)
    h.vtherm.requested_state.set_preset(VThermPreset.FROST)
    restart = h.now
    await _run(h, 1.0)
    assert h.algo.sensor_dead
    if downtime_s < HOUR:
        assert h.algo.backup_reason == "mild" and _duty(h, restart + 180.0, h.now) == 0.0
        return
    assert h.algo.backup_reason == "history_short"
    t = h.now
    await _run(h, 2.0)
    assert _duty(h, t, h.now) == pytest.approx(0.1, abs=0.03)
    await _run(h, 2.0)
    assert h.algo.backup_reason == "mild" and h.algo.on_percent == 0.0


async def test_option_off_is_the_current_behaviour(hass, freezer):
    h = await _in_mild_cut(hass, freezer, options={})
    t = h.now
    await _run(h, 2.0)
    assert h.algo.backup_reason == "option_off" and _duty(h, t, h.now) == pytest.approx(0.1, abs=0.03)
