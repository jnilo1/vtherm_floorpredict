"""Rise of the air that the floor does not explain (fire, sun): recognised, left out of the
learning, without any effect on the heating."""
import json
import math
from dataclasses import replace

import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.external_heat import FREE_RISE_S, MARGIN_C, MAX_S, RISE_WINDOW_S, ExternalHeatWatch
from floorpredict.learning import LearningConfig
from floorpredict.model import IDX_AIR, DiscreteModel, FloorModelParams

HOUR = 3600.0
T0 = 1_800_000_000.0
SP = 19.5
PRIOR = FloorModelParams.default_for_power(820.0)


# -- the two rules ------------------------------------------------------------------------------


def after_cut(cut=19.3, peak=19.5):
    w = ExternalHeatWatch()
    w.idle(T0, cut, peak)
    return w


def test_rise_after_a_cut_is_judged_against_the_forecast():
    w = after_cut()  # forecast rise 0.2: normal up to 19.3 + 4 x 0.2 + 1.0
    assert w.observe(T0 + HOUR, 21.05) is None
    assert w.observe(T0 + 2 * HOUR, 21.2) == "started"
    assert w.start_ts == T0 and w.level_c == pytest.approx(19.5)


def test_later_the_air_is_judged_against_its_lowest_reading():
    w = after_cut()
    t = T0 + FREE_RISE_S
    assert [w.observe(t + k * 600, v) for k, v in enumerate((19.6, 19.5, 19.4, 19.6, 19.85), 1)] == [None] * 5
    assert w.observe(t + 3600, 19.4 + MARGIN_C + 0.05) == "started"
    assert w.start_ts == t + 1800 and w.level_c == 19.4  # back to the lowest reading


def test_a_slow_rise_is_an_ordinary_one():
    """Room left in frost: milder weather brings it up by several degrees over days."""
    w = after_cut()
    assert all(w.observe(T0 + FREE_RISE_S + h * HOUR, 10.0 + 0.1 * h) is None for h in range(1, 80))


def test_lowest_reading_is_forgotten_after_the_window():
    w = after_cut()
    t = T0 + FREE_RISE_S + HOUR
    w.observe(t, 19.0)
    w.observe(t + HOUR, 19.3)
    assert w.observe(t + RISE_WINDOW_S + 60, 19.7) is None
    assert w.observe(t + RISE_WINDOW_S + 120, 19.85) == "started" and w.level_c == 19.3


def test_a_rise_that_never_comes_back_is_closed():
    w = after_cut()
    t = T0 + FREE_RISE_S + HOUR
    w.observe(t, 10.0)
    assert w.observe(t + HOUR, 11.0) == "started"
    assert w.observe(t + MAX_S, 11.0) == "continued"
    assert w.observe(t + MAX_S + HOUR, 11.0) == "ended"
    assert w.observe(t + MAX_S + 2 * HOUR, 11.1) is None


def test_airing_after_a_fire_does_not_open_a_second_rise():
    w = after_cut()
    assert w.observe(T0 + HOUR, 21.5) == "started"
    assert w.observe(T0 + 2 * HOUR, 17.0) == "ended"
    assert w.observe(T0 + 8.1 * HOUR, 18.0) is None


def test_end_when_the_air_is_back_then_a_new_rise_can_be_seen():
    w = after_cut()
    t = T0 + FREE_RISE_S
    w.observe(t + 600, 19.4)
    assert w.observe(t + 1200, 22.0) == "started"
    assert w.observe(t + 1800, 23.0) == "continued" and w.max_c == 23.0
    assert w.observe(t + 2400, 19.65) == "continued"
    assert w.observe(t + 3000, 19.55) == "ended" and not w.active
    assert w.observe(t + 3600, 19.5) is None
    assert w.observe(t + 4200, 20.2) == "started" and w.start_ts == t + 3600


def test_nothing_is_judged_while_the_floor_heats_or_without_a_forecast():
    w = ExternalHeatWatch()
    assert w.observe(T0, 30.0) is None
    w.idle(T0)  # off for another reason than a predictive cut
    assert w.observe(T0 + HOUR, 30.0) is None
    w = after_cut()
    w.observe(T0 + HOUR, 25.0)
    assert w.heating() is True and not w.active
    assert w.observe(T0 + 2 * HOUR, 30.0) is None and w.heating() is False


def test_saved_state_round_trip_and_damaged_states():
    w = after_cut()
    w.observe(T0 + FREE_RISE_S + HOUR, 19.2)
    w.observe(T0 + FREE_RISE_S + 2 * HOUR, 19.4)
    r = ExternalHeatWatch()
    r.load(json.loads(json.dumps(w.to_dict())))
    assert r.lows == w.lows and len(r.lows) == 2
    w.observe(T0 + FREE_RISE_S + 3 * HOUR, 25.0)
    d = json.loads(json.dumps(w.to_dict()))
    r = ExternalHeatWatch()
    r.load(d)
    assert r.to_dict() == w.to_dict() and r.active
    for bad in (None, [], {}, {**d, "off_ts": None}, {**d, "level_c": None}, {**d, "max_c": "x"}, {**d, "cut_c": math.nan},
                {**d, "lows": [[1.0]]}, {**d, "lows": None}, {**d, "start_ts": True}):
        r.load(bad)
        assert r.off_ts is None and not r.active


# -- in the algorithm ---------------------------------------------------------------------------


class Receipt:
    hvac_mode = "heat"

    def __init__(self, u):
        self.applied_on_percent = u


class Room:
    """Simulated room under the real algorithm, one call and one reading every 5 minutes."""

    def __init__(self, plant=PRIOR, t_ext=5.0):
        self.t, self.t_ext, self.params, self.plant = T0, t_ext, plant, DiscreteModel(plant)
        self.x, self.u, self.k, self.k0, self.log = [21.0, 19.2, 16.5], 0.0, 0, 0, []
        self.algo = self.make()

    def make(self):
        return FloorPredictAlgorithm("sim", 30, PRIOR, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0),
                                     clock=lambda: self.t, learning=LearningConfig())

    @property
    def manager(self):
        return self.algo.manager

    def run(self, hours, watts=0.0, receipts=True, swing=0.0):
        for _ in range(round(hours * 12)):
            te = self.t_ext + swing * math.sin(2 * math.pi * self.k / 288)
            a = self.algo
            a.last_measurement_ts = self.t
            n = a.decisions
            u = a.calculate(SP, round(self.x[IDX_AIR] * 20) / 20, te, hvac_mode="heat")
            if a.decisions != n:
                self.u, self.k0 = u, self.k
                if receipts:
                    a.on_command_receipt(Receipt(u))
            on = 1.0 if (self.k - self.k0) % 6 / 6 < self.u - 1e-9 else 0.0
            self.log.append((u, a.controller.state.last_reason))
            self.x = self.plant.step(self.x, on, te, 300.0)
            self.x[IDX_AIR] += watts * 300.0 / (self.params.C_a * 1e3)
            self.t += 300.0
            self.k += 1

    def until_cut(self):
        self.run(1)
        while not (self.manager.external.off_ts and self.manager.external.cut_c is not None):
            self.run(1 / 12)

    def kinds(self):
        return [e["kind"] for e in self.manager.events if e["kind"].startswith("external_heat")]

    def exclusions(self):
        return [e for e in self.manager.learner.buffer.excl if e[2] == "external_heat"]


def test_fire_is_left_out_of_the_learning_and_of_the_service():
    r = Room()
    r.until_cut()
    cut = r.manager.external.off_ts
    r.run(1)
    r.run(3, watts=2500.0)
    assert r.manager.external.active and r.algo.diagnostics()["learning"]["external_heat"] is True
    hours = r.manager.service.current.hours
    r.run(3)
    assert r.manager.service.current.hours == hours  # the fire is no service of the floor
    while r.manager.external.active:
        r.run(0.5)
    assert r.kinds() == ["external_heat", "external_heat_end"]
    (a, b, _kind), = r.exclusions()
    assert a == cut and b <= r.t
    assert r.manager.learner.buffer.excluded(cut + HOUR, cut + 2 * HOUR)


def test_the_heating_decisions_do_not_change(monkeypatch):
    def room():
        r = Room()
        r.until_cut()
        r.run(1)
        r.run(3, watts=2500.0)
        r.run(36)
        return r

    watched = room()
    monkeypatch.setattr("floorpredict.adaptive.ModelManager._watch_external_heat", lambda *a: None)
    plain = room()
    assert watched.kinds() and not plain.kinds()
    assert watched.log == plain.log


@pytest.mark.parametrize("change", [
    {}, {"power_w": 2.0}, {"C_s": 3.0}, {"C_s": 0.3}, {"C_a": 0.5}, {"G_sa": 0.5},
    {"C_s": 0.5, "C_a": 0.5, "C_w": 0.5, "power_w": 2.0},
])
@pytest.mark.parametrize("t_ext", [3.0, 12.0])
def test_a_floor_far_from_the_starting_model_is_not_taken_for_a_fire(change, t_ext):
    """These rooms need the learning most: nothing of them may be left out."""
    r = Room(replace(PRIOR, **{k: getattr(PRIOR, k) * v for k, v in change.items()}), t_ext)
    r.run(8 * 24, swing=5.0)
    assert r.kinds() == [] and r.exclusions() == []


def test_unknown_power_is_not_judged():
    r = Room()
    r.until_cut()
    r.run(0.5)
    r.manager.learner.buffer.segs[-1][3] = False
    r.run(1, watts=6000.0)
    assert r.kinds() == []


def test_floor_heated_behind_the_command_is_not_judged():
    """Safety of VTherm: the receipts tell it."""
    r = Room()
    r.until_cut()
    r.algo.on_command_receipt(Receipt(1.0))
    r.run(0.4, watts=12000.0)
    assert r.kinds() == [] and not r.manager.external.active


def test_relay_seen_closed_stops_the_watch():
    r = Room()
    r.until_cut()
    r.algo.note_relay_mismatch(r.t - 600.0, r.t, "relay closed")
    assert r.manager.external.off_ts is None
    assert r.manager.learner.buffer.excl[-1][2] == "relay_mismatch"


def test_a_reading_dated_before_the_cut_keeps_the_watch():
    r = Room()
    r.until_cut()
    w = r.manager.external
    r.manager._watch_external_heat(w.off_ts - 1.0, 19.4, None)
    assert w.off_ts is not None and w.cut_c is not None


def test_learning_reset_or_long_stop_forgets_the_rise():
    r = Room()
    r.until_cut()
    r.run(1)
    r.run(3, watts=2500.0)
    saved = json.loads(json.dumps(r.algo.save_state()))
    r.manager.reset_learning(r.t)
    assert not r.manager.external.active
    r.t += 30 * HOUR
    r.algo = r.make()
    r.algo.load_state(saved)
    assert r.manager.external.off_ts is None


def test_restart_during_a_fire_goes_on_with_it():
    r = Room()
    r.until_cut()
    r.run(1)
    r.run(3, watts=2500.0)
    saved = json.loads(json.dumps(r.algo.save_state()))
    r.t += 600.0
    r.algo = r.make()
    r.algo.load_state(saved)
    assert r.manager.external.active
    r.run(1)
    assert r.manager.external.active
    while r.manager.external.active:
        r.run(0.5)
    assert r.kinds()[-1] == "external_heat_end"


def test_state_saved_before_this_watch_is_accepted():
    r = Room()
    r.until_cut()
    saved = json.loads(json.dumps(r.algo.save_state()))
    del saved["learning"]["external_heat"]
    b = r.make()
    b.load_state(saved)
    assert b.manager.external.off_ts is None and b.manager.learner.buffer.obs == r.manager.learner.buffer.obs
