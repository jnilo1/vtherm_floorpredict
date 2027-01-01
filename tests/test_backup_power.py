"""Backup power of a silent room sensor: VTherm's fixed
power, or 0 % with the option, in frost, after enough valid mild outdoor readings. Any doubt gives
the configured power back."""
import pytest

from floorpredict.backup import RESTORED_VALUE_HOLD_S, BackupConfig, BackupPolicy

from .test_deadlines import T0, _heating_run

H = 3600.0
ON = BackupConfig(mild_cut=True)


def _feed(p, values, start=T0, step=900.0):
    ts = start
    for v in values:
        p.observe(v, ts, ts)
        ts += step
    return ts - step


def _mild(p, hours=25.0, start=T0):
    return _feed(p, [9.0 + 0.1 * (k % 2) for k in range(int(hours * 4) + 1)], start)


def test_off_by_default_whatever_the_weather():
    p = BackupPolicy()
    now = _mild(p)
    assert p.reason(now, True) == "option_off"


def test_cut_needs_frost_and_a_full_mild_history():
    p = BackupPolicy(ON)
    now = _mild(p, 23.75)
    assert p.reason(now, True) == "history_short"
    now = _mild(p, 0.5, now + 900.0)
    assert p.reason(now, True) == "mild" and p.reason(now, False) == "not_frost"


@pytest.mark.parametrize("value, reason", [(5.0, "mild"), (4.9, "cold")])
def test_first_reading_under_the_threshold_ends_the_cut(value, reason):
    p = BackupPolicy(ON)
    now = _mild(p) + 900.0
    p.observe(value, now, now)
    assert p.reason(now, True) == reason
    if reason == "cold":                                       # and the 24 h start again
        now = _mild(p, 23.0, now + 900.0)
        assert p.reason(now, True) == "history_short"


def test_outdoor_reading_lost_during_the_cut():
    p = BackupPolicy(ON)
    now = _mild(p)
    assert p.reason(now + 3 * H, True) == "mild"
    assert p.reason(now + 3 * H + 1.0, True) == "outdoor_unknown"
    p.observe(9.0, now + 3 * H + 60.0, now + 3 * H + 60.0)      # back: the gap restarts the history
    assert p.reason(now + 3 * H + 60.0, True) == "history_short"


def test_no_outdoor_sensor_and_invalid_readings():
    p = BackupPolicy(ON)
    assert p.reason(T0, True) == "outdoor_unknown"
    for value, ts in ((None, T0), (9.0, None), (float("nan"), T0), (9.0, T0 + 2 * H)):
        p.observe(value, ts, T0)
    assert p.last_ts is None and p.reason(T0, True) == "outdoor_unknown"


def test_history_across_a_restart():
    p = BackupPolicy(ON)
    now = _mild(p)
    saved = p.to_dict()
    # short restart: the history goes on with the next real reading
    q = BackupPolicy(ON)
    q.load(saved, now + 300.0)
    q.observe(9.3, now + 900.0, now + 900.0)
    assert q.reason(now + 900.0, True) == "mild"
    # long stop: the first reading shows the gap
    q = BackupPolicy(ON)
    q.load(saved, now + 5 * H)
    assert q.reason(now + 5 * H, True) == "outdoor_unknown"
    q.observe(9.3, now + 5 * H, now + 5 * H)
    assert q.reason(now + 5 * H, True) == "history_short"
    # nothing usable saved, or another threshold
    for data in (None, {}, {"value": "x", "ts": now}, {**saved, "ts": now + 9 * H}):
        q = BackupPolicy(ON)
        q.load(data, now)
        assert q.reason(now, True) == "outdoor_unknown"
    q = BackupPolicy(BackupConfig(mild_cut=True, outdoor_min_c=8.0))
    q.load(saved, now)
    assert q.reason(now, True) != "mild"


def test_the_cached_value_republished_at_start_is_not_a_reading():
    p = BackupPolicy(ON)
    now = _mild(p)
    start = now + 2.5 * H
    for early in (False, True):                                 # read after the load, or before it
        q = BackupPolicy(ON)
        if early:
            q.observe(p.last_value, start, start)
        q.load(p.to_dict(), start)
        q.observe(p.last_value, start, start + 5.0)
        assert q.last_ts == now and q.reason(now + 3 * H + 1.0, True) == "outdoor_unknown"
        # the same value written again later is a reading
        later = start + RESTORED_VALUE_HOLD_S + 1.0
        q.observe(p.last_value, later, later)
        assert q.last_ts == later


def test_algorithm_commands_and_restores_the_backup_power():
    r = _heating_run()
    a = r.algo
    a.backup = BackupPolicy(ON)
    a.dead_sensor_power, a.frost_requested = 0.1, True
    now = _mild(a.backup)
    r.clock.t = now
    assert a.calculate(7.0, 18.0, 9.0, hvac_mode="heat") == 0.0
    assert a.diagnostics()["backup_reason"] == "mild" and a.sensor_dead
    # the state saved during the cut gives the same command after a restart
    b = _heating_run().algo
    b._clock, b.backup = r.clock, BackupPolicy(ON)
    b.last_measurement_ts = a.last_measurement_ts
    b.dead_sensor_power, b.frost_requested = 0.1, True
    b.load_state(a.save_state())
    assert b.calculate(7.0, 18.0, 9.0, hvac_mode="heat") == 0.0
    # comfort requested during the silence: at once
    a.frost_requested = False
    assert a.calculate(19.0, 18.0, 9.0, hvac_mode="heat") == pytest.approx(0.1)
    a.frost_requested = True
    assert a.calculate(7.0, 18.0, 9.0, hvac_mode="heat") == 0.0
    # cold: back to the configured power; OFF and shedding keep their priority
    r.clock.t += 900.0
    a.backup.observe(4.0, r.clock.t, r.clock.t)
    assert a.calculate(7.0, 18.0, 4.0, hvac_mode="heat") == pytest.approx(0.1)
    assert a.calculate(7.0, 18.0, 4.0, hvac_mode="heat", power_shedding=True) == 0.0
    assert a.calculate(7.0, 18.0, 4.0, hvac_mode="off") == 0.0
