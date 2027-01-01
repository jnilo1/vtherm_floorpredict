"""Two dates of the indoor sensor, HA-free part.

- ``last_contact_ts``: the last message of the sensor (VTherm's ``last_temperature_measure``,
  advanced at every message by its last seen option): the dead-sensor policy and the restart hold;
- ``last_measurement_ts``: the date of the value: observations, freshness (90 min), resume,
  ``measurement_age_min``.
Without the last seen option the handler gives two equal dates: behaviour of 0.4.6.
The HA part (reading the temperature entity) is in tests/test_ha_plateau_dating.py, the plateau
on the real VTherm in tests_vtherm/test_plateau.py.
"""
import pytest

from floorpredict.observer import STALE_SENSOR_S

from .test_deadlines import _heating_run


def _plateau(r, hours: float, contact_every_s: float | None):
    """The value stays dated at its last change; the contact advances every ``contact_every_s``."""
    a = r.algo
    a.dead_sensor_after_s, a.dead_sensor_power = 3 * 3600.0, 0.1
    value_ts = a.last_measurement_ts
    a.last_contact_ts = value_ts
    out = []
    end = value_ts + hours * 3600.0
    while r.clock.t < end:
        r.clock.t += 600.0
        if contact_every_s and (r.clock.t - value_ts) % contact_every_s < 600.0:
            a.last_contact_ts = r.clock.t
        u = a.calculate(19.0, 18.85, 8.0, hvac_mode="heat")
        out.append((r.clock.t - value_ts, u, a.diagnostics()))
    return value_ts, out


def test_contact_keeps_a_plateau_alive():
    r = _heating_run()
    value_ts, states = _plateau(r, 6.0, contact_every_s=1800.0)
    assert not any(d["sensor_dead"] for _age, _u, d in states)
    assert all(u != pytest.approx(0.1) for _age, u, _d in states)
    # the value ages: stale beyond 90 min, as before
    assert all(d["sensor_stale"] is (age > STALE_SENSOR_S) for age, _u, d in states)
    last = states[-1][2]
    assert last["measurement_age_min"] == pytest.approx(360.0, abs=0.1)
    assert last["contact_age_min"] <= 30.0
    assert r.algo.last_measurement_ts == value_ts


def test_without_contact_the_plateau_is_a_dead_sensor_as_in_046():
    r = _heating_run()
    value_ts, states = _plateau(r, 4.0, contact_every_s=None)
    dead = [age for age, _u, d in states if d["sensor_dead"]]
    assert dead and 3 * 3600.0 < dead[0] <= 3 * 3600.0 + 600.0
    assert states[-1][1] == pytest.approx(0.1)


def test_contact_never_older_than_the_value():
    """A handler that gives only the value date (or a stale contact) cannot make the sensor
    look dead earlier than its value says."""
    r = _heating_run()
    a = r.algo
    a.last_contact_ts = a.last_measurement_ts - 3600.0
    assert a.contact_ts == a.last_measurement_ts
    a.last_contact_ts = None
    assert a.contact_ts == a.last_measurement_ts
    a.last_measurement_ts = None
    assert a.contact_ts is None and a.diagnostics()["contact_age_min"] is None


def test_degraded_mode_ends_at_the_first_contact():
    """A sensor dead for real (no message at all) comes back with a message at the same value:
    the contact ends the policy; the value date is unchanged."""
    r = _heating_run()
    value_ts, states = _plateau(r, 4.0, contact_every_s=None)
    assert states[-1][2]["sensor_dead"]
    a = r.algo
    r.clock.t += 60.0
    a.last_contact_ts = r.clock.t
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat", force=True)
    d = a.diagnostics()
    assert not d["sensor_dead"] and d["degraded_ended_iso"] is not None
    assert a.last_measurement_ts == value_ts and d["sensor_stale"]


# -- provenance ---------------------------------------------------

def test_unknown_value_date_means_no_observation_and_stale():
    r = _heating_run()
    a = r.algo
    n = len(a.manager.learner.buffer.obs)
    a.last_contact_ts = r.clock.t
    a.set_value_date(None, "unknown")
    r.clock.t += 600.0
    a.last_contact_ts = r.clock.t
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat", force=True)
    d = a.diagnostics()
    assert len(a.manager.learner.buffer.obs) == n                  # never dated "now"
    assert d["sensor_stale"] and d["measurement_age_min"] is None and d["value_date_source"] == "unknown"
    assert not d["sensor_dead"]


def test_republished_value_at_start_keeps_the_date_of_the_last_observation():
    r = _heating_run()
    a = r.algo
    saved = a.save_state()
    last_ts, last_value = a._last_obs_ts, a._last_measured_value
    assert last_ts is not None and last_value is not None
    b = _heating_run().algo
    b.load_state(saved)
    b.set_value_date(last_ts + 3600.0, "entity", last_value)          # republished at start
    assert b.last_measurement_ts == last_ts
    b.set_value_date(last_ts + 3600.0, "entity", last_value)          # same entity write again
    assert b.last_measurement_ts == last_ts
    b.set_value_date(last_ts + 5400.0, "entity", last_value + 0.02)   # a new reading
    assert b.last_measurement_ts == last_ts + 5400.0
    # a different value as the first reading after the start is a reading taken meanwhile
    c = _heating_run().algo
    c.load_state(saved)
    c.set_value_date(last_ts + 3600.0, "entity", last_value + 0.1)
    assert c.last_measurement_ts == last_ts + 3600.0


def test_degraded_end_by_contact_or_by_measurement():
    for new_value, kind in ((False, "contact"), (True, "measurement")):
        r = _heating_run()
        value_ts, states = _plateau(r, 4.0, contact_every_s=None)
        a = r.algo
        assert states[-1][2]["sensor_dead"]
        r.clock.t += 60.0
        a.last_contact_ts = r.clock.t
        if new_value:
            a.set_value_date(r.clock.t, "entity", 18.9)
        a.calculate(19.0, 18.9 if new_value else 18.85, 8.0, hvac_mode="heat", force=True)
        assert a.degraded_end_kind == kind
        text = [e for e in a.manager.events if e["kind"] == "degraded_end"][-1]["text"]
        assert ("contact de l'appareil rétabli" in text) is (kind == "contact")


# -- "unknown" stays unknown without a contact ------------------------

def test_unknown_without_any_contact_never_observes_and_is_stale():
    """Date declared unknown, no contact known, several calls:
    no observation dated now, stale; the dead-sensor policy (on the contact) is not involved. A real
    dated value then brings back one observation at its date."""
    r = _heating_run()
    a = r.algo
    n = len(a.manager.learner.buffer.obs)
    a.last_contact_ts = None
    a.set_value_date(None, "unknown")
    for _ in range(4):
        r.clock.t += 600.0
        a.calculate(19.0, 18.85, 8.0, hvac_mode="heat", force=True)
        d = a.diagnostics()
        assert len(a.manager.learner.buffer.obs) == n
        assert d["sensor_stale"] and d["measurement_age_min"] is None and d["value_date_source"] == "unknown"
        assert not d["sensor_dead"]
    r.clock.t += 60.0
    a.set_value_date(r.clock.t - 5.0, "entity", 18.9)
    a.calculate(19.0, 18.9, 8.0, hvac_mode="heat", force=True)
    obs = a.manager.learner.buffer.obs
    assert len(obs) == n + 1 and obs[-1][0] == r.clock.t - 5.0
    assert not a.diagnostics()["sensor_stale"]


def test_historical_path_without_declared_provenance_dates_now():
    """No provenance declared (HA-free use, legacy sensors) and no date at all: the historical path,
    distinct from "unknown"."""
    r = _heating_run()
    a = r.algo
    a.last_contact_ts = None
    a.last_measurement_ts = None
    a.value_date_source = None
    n = len(a.manager.learner.buffer.obs)
    r.clock.t += 600.0
    a.calculate(19.0, 18.85, 8.0, hvac_mode="heat", force=True)
    assert len(a.manager.learner.buffer.obs) == n + 1 and a.manager.learner.buffer.obs[-1][0] == r.clock.t
