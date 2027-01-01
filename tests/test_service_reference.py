"""Service reference:
a persisted service reference is validated at load and used defensively; one that cannot be
compared is dropped with a diagnostic reason, rebuilt by the normal rules, and never lets a
candidate be accepted."""
import math

import pytest

from floorpredict.service import ServiceMonitor, ServiceWindow, check_reference

from .test_learning_validation import _provisional_with_good_forecasts, _service, _setup_v2


def _ref(**window_changes):
    w = ServiceWindow(seconds=48 * 3600.0, inband_s=47 * 3600.0, overshoot_max=0.05, n_obs=96, setpoint=19.5,
                      started_ts=0.0, episodes=4).to_dict()
    w.update(window_changes)
    return {"window": w, "multipliers": {"k_gain": 1.0, "k_time": 1.0, "k_rest": 1.0}, "since_ts": 0.0}


def _window_without_seconds():
    ref = _ref()
    del ref["window"]["seconds"]
    return ref


INVALID = {
    "seconds absent": _window_without_seconds(),
    "seconds zero": _ref(seconds=0.0),
    "seconds negative": _ref(seconds=-10.0),
    "seconds nan": _ref(seconds=math.nan),
    "seconds inf": _ref(seconds=math.inf),
    "inband above seconds": _ref(inband_s=49 * 3600.0),
    "inband nan": _ref(inband_s=math.nan),
    "overshoot inf": _ref(overshoot_max=math.inf),
    "overshoot text": _ref(overshoot_max="0.05"),
    "setpoint absurd": _ref(setpoint=-5.0),
    "episodes negative": _ref(episodes=-1),
    "window list": {"window": [1, 2], "multipliers": {"k_gain": 1.0, "k_time": 1.0, "k_rest": 1.0}},
    "no window": {"multipliers": {"k_gain": 1.0, "k_time": 1.0, "k_rest": 1.0}},
    "no multipliers": {"window": _ref()["window"]},
    "multiplier missing": {"window": _ref()["window"], "multipliers": {"k_gain": 1.0, "k_time": 1.0}},
    "multiplier out of bounds": {"window": _ref()["window"], "multipliers": {"k_gain": 5.0, "k_time": 1.0, "k_rest": 1.0}},
    "multiplier nan": {"window": _ref()["window"], "multipliers": {"k_gain": math.nan, "k_time": 1.0, "k_rest": 1.0}},
    "since nan": {**_ref(), "since_ts": math.nan},
    "window start text": _ref(started_ts="bad-date"),        
    "window start nan": _ref(started_ts=math.nan),
    "window start inf": _ref(started_ts=math.inf),
    "window start bool": _ref(started_ts=True),
}


def test_a_valid_reference_is_kept():
    assert check_reference(_ref()) is None
    mon = ServiceMonitor()
    mon.load({"reference": _ref(), "last_consolidated_ts": 5.0})
    assert mon.reference is not None and mon.reference_invalid is None and mon.last_consolidated_ts == 5.0


@pytest.mark.parametrize("case", sorted(INVALID))
def test_an_invalid_reference_is_dropped_at_load_with_its_reason(case):
    assert check_reference(INVALID[case]) is not None
    mon = ServiceMonitor()
    mon.load({"reference": INVALID[case], "last_consolidated_ts": 5.0})
    assert mon.reference is None and mon.reference_invalid
    assert mon.last_consolidated_ts is None                   # a new reference may be built at once
    assert mon.diagnostics()["reference_invalid"] == mon.reference_invalid
    assert mon.pop_reference_drop() == mon.reference_invalid and mon.pop_reference_drop() is None


def test_an_incomplete_reference_no_longer_raises():
    """The case seen: a reference without duration made _degraded() and
    maybe_consolidate() raise TypeError. Injected at run time (not through load)."""
    mon = ServiceMonitor()
    mon.current = ServiceWindow(seconds=30 * 3600.0, inband_s=29 * 3600.0, overshoot_max=0.04, setpoint=19.5, episodes=3)
    mon.reference = _window_without_seconds()
    assert mon.candidate_verdict()[0] == "pending"            # not accepted, no exception
    assert mon.reference is None and "durée" in mon.reference_invalid
    mon.reference = _window_without_seconds()
    mon.maybe_consolidate({"k_gain": 1.0, "k_time": 1.0, "k_rest": 1.0}, 1.0)     # no exception
    mon.reference = _window_without_seconds()
    assert mon.validated_verdict() == (False, "fenêtre glissante insuffisante à cette consigne")


def test_rebuilt_by_the_normal_rules():
    mon = ServiceMonitor()
    mon.load({"reference": _ref(seconds=0.0)})
    mult = {"k_gain": 1.0, "k_time": 1.0, "k_rest": 1.0}
    mon.current = ServiceWindow(seconds=10 * 3600.0, inband_s=9 * 3600.0, overshoot_max=0.04, setpoint=19.5, episodes=3)
    assert not mon.maybe_consolidate(mult, 100.0) and mon.reference is None      # 24 h needed
    mon.current = ServiceWindow(seconds=25 * 3600.0, inband_s=24 * 3600.0, overshoot_max=0.04, setpoint=19.5, episodes=1)
    assert not mon.maybe_consolidate(mult, 200.0) and mon.reference is None      # two episodes needed
    mon.current.episodes = 2
    assert mon.maybe_consolidate(mult, 300.0)
    assert check_reference(mon.reference) is None and mon.reference_invalid is None


def test_an_invalid_reference_never_accepts_a_candidate():
    """The essential point: forecasts improved, enough hours and episodes, but the
    reference cannot be compared: the candidate stays pending (never validated), then expires."""
    a, now = _setup_v2()
    m, cfg = a.manager, a.manager.cfg
    _provisional_with_good_forecasts(m, now[0], cfg)
    _service(m, ref=(98.0, 0.10), current=(97.0, 0.12, 30.0, 3))
    m.service.reference["window"]["seconds"] = 0.0              # corrupted
    assert m._check_validation(now[0] + 3600) is None
    assert m.state.provisional is not None and m.state.status != "validated"
    assert "non comparable" in m.state.reason or "non démontré" in m.state.reason
    assert any(e["kind"] == "reference_invalid" for e in m.events)
    # no repeated error at each tick, no validation without proof, expiry as usual
    for k in range(1, 20):
        assert m._check_validation(now[0] + 3600 + 600 * k) is None
    assert sum(e["kind"] == "reference_invalid" for e in m.events) == 1
    assert m._check_validation(now[0] + cfg.validation_expire_s + 10) == "expired"
    assert m.state.validated.is_prior()


def test_a_corrupted_reference_in_the_saved_state_is_dropped_at_restart():
    from floorpredict.algo import FloorPredictAlgorithm
    from floorpredict.controller import ControllerConfig
    from floorpredict.learning import LearningConfig

    from .test_learning_validation import PRIOR

    a, now = _setup_v2()
    _service(a.manager, ref=(98.0, 0.10))
    saved = a.save_state()
    saved["learning"]["service"]["reference"]["window"].pop("seconds")
    b = FloorPredictAlgorithm("room", 30, PRIOR, ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0] + 60,
                         learning=LearningConfig())
    b.load_state(saved)
    assert b.manager.service.reference is None and b.manager.service.reference_invalid
    assert any(e["kind"] == "reference_invalid" for e in b.manager.events)
    b.calculate(19.5, 19.4, 5, hvac_mode="heat")              # ticks run, no exception


@pytest.mark.parametrize("start", ["bad-date", math.nan, math.inf])
def test_an_invalid_window_start_at_run_time_is_dropped_not_raised(start):
    """window.started_ts = "bad-date" passed the validator and raised
    ValueError at the comparison. Injected at run time, then at load."""
    ref = _ref()
    ref["window"]["started_ts"] = start
    mon = ServiceMonitor()
    mon.current = ServiceWindow(seconds=30 * 3600.0, inband_s=30 * 3600.0, overshoot_max=0.04, setpoint=19.5, episodes=3)
    mon.reference = ref
    assert mon.candidate_verdict()[0] == "pending"           # never accepted, no exception
    assert mon.reference is None and "début" in mon.reference_invalid
    mon.reference = dict(ref)
    assert mon.maybe_consolidate({"k_gain": 1.0, "k_time": 1.0, "k_rest": 1.0}, 1.0)   # rebuilt
    assert check_reference(mon.reference) is None


def test_a_current_window_with_an_invalid_start_does_not_break_the_load():
    mon = ServiceMonitor()
    current = ServiceWindow(seconds=3600.0, inband_s=3600.0, setpoint=19.5, episodes=1).to_dict()
    current["started_ts"] = "bad-date"
    mon.load({"current": current, "reference": _ref()})
    assert mon.current.seconds == 3600.0 and mon.current.started_ts is None
    assert mon.reference is not None                         # the valid reference is kept
