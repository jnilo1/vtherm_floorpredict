"""Confirmed divergence and freshness.

The fallback needs at least two new, distinct observations above the threshold covering
``divergence_hold_s``, without an observation in between restoring the coherence; an interval
longer than the sensor freshness limit (90 min) or an inactive period interrupts the proof. The
recovery needs the same kind of evidence; the reset of the observer at the fallback is none.
"""
import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.learning import LearningConfig, Multipliers
from floorpredict.model import IDX_AIR, FloorModelParams
from floorpredict.observer import STALE_SENSOR_S

P = FloorModelParams.default_for_power(880.0)
CFG = ControllerConfig(cycle_s=1800.0, min_on_s=1800.0)
T = 4_000_000.0
SP = 19.0


def _controller():
    c = PredictiveCutController(P, CFG)
    c.observer.reset(SP, T)
    c.update(T, SP, 8.0, SP, segs=[])
    return c


def _observe_offset(c, ts, offset):
    """An observation ``offset`` away from the model air at ``ts`` (innovation = offset)."""
    c.observer.propagate(ts, [(c.observer.state.last_ts, ts, 0.0, True)], 0.0, 8.0)
    air = c.observer.x[IDX_AIR]
    return c.observe(ts, air + offset, 8.0, [], 0.0)


def _decide(c, ts):
    return c.update(ts, c.observer.x[IDX_AIR], 8.0, SP, segs=[(c.observer.state.last_ts, ts, 0.0, True)])


def test_isolated_innovation_then_silence_is_not_a_divergence():
    # the case seen: one innovation of -0.6 degC, then 90 min without reading
    c = _controller()
    assert _observe_offset(c, T + 600, -0.6) == pytest.approx(-0.6)
    for k in range(1, 7):
        d = _decide(c, T + k * 1800)
        assert d.mode == "predictive", k
    diag = c.diagnostics(T + 6 * 1800)
    assert diag["divergence"]["observations"] == 1 and not diag["divergence"]["confirmed"]


def test_deviation_corrected_at_the_next_reading():
    c = _controller()
    _observe_offset(c, T + 600, -0.6)
    _observe_offset(c, T + 2400, 0.0)
    _observe_offset(c, T + 600 + 3600, -0.6)     # a new run, one observation
    assert _decide(c, T + 3 * 1800).mode == "predictive"
    assert c.observer.state.diverged_obs == 1


def test_confirmed_divergence_switches_to_fallback():
    c = _controller()
    _observe_offset(c, T + 600, -0.6)
    _observe_offset(c, T + 2400, -0.7)
    assert _decide(c, T + 3000).mode == "predictive"            # span 30 min < 1 h
    _observe_offset(c, T + 600 + 3600, -0.6)                     # span 60 min, 3 observations
    d = _decide(c, T + 4500)
    assert d.mode == "fallback" and c.state.fallback_reason == "divergence_confirmed"
    assert c.diagnostics(T + 4500)["fallback_reason"] == "divergence_confirmed"


def test_duplicate_readings_are_not_new_evidence():
    c = _controller()
    _observe_offset(c, T + 600, -0.6)
    # the same reading published again (same timestamp) is refused, and an older one too
    assert c.observe(T + 600, SP - 0.6, 8.0, [], 0.0) is None
    assert c.observe(T + 300, SP - 0.6, 8.0, [], 0.0) is None
    assert c.observer.state.diverged_obs == 1
    assert _decide(c, T + 5400).mode == "predictive"


def test_late_reading_counts_at_its_own_time():
    c = _controller()
    _observe_offset(c, T + 600, -0.6)
    _decide(c, T + 1800)
    _decide(c, T + 3600)
    _decide(c, T + 5400)
    # a reading taken at T + 4300 arrives after the decision of T + 5400 (rewind): it is a
    # distinct observation; the run spans 4300 - 600 >= 1 h -> confirmed at the next decision
    air_model = c.observer.x[IDX_AIR]
    c.observe(T + 4300, air_model - 0.7, 8.0, [(T + 600, T + 5400, 0.0, True)], 0.0)
    assert c.observer.state.diverged_obs == 2
    assert _decide(c, T + 7200).mode == "fallback"


@pytest.mark.parametrize("cadence_min,confirmed", [(30, True), (60, True), (90, True), (95, False)])
def test_sensor_cadence(cadence_min, confirmed):
    c = _controller()
    ts = T + 600
    for _ in range(4):
        _observe_offset(c, ts, -0.6)
        ts += cadence_min * 60
    d = _decide(c, ts)
    # beyond the freshness limit (90 min) each reading starts a new run: never a proof
    assert (d.mode == "fallback") is confirmed
    assert STALE_SENSOR_S == 90 * 60


def test_recovery_needs_new_coherent_readings():
    c = _controller()
    _observe_offset(c, T + 600, -0.6)
    _observe_offset(c, T + 600 + 3600, -0.6)
    assert _decide(c, T + 4500).mode == "fallback"
    # the observer was reset at the fallback: no evidence of recovery; decisions without any
    # new reading for 3 h keep the fallback
    for k in range(1, 7):
        assert _decide(c, T + 4500 + k * 1800).mode == "fallback"
    base = T + 4500 + 6 * 1800
    _observe_offset(c, base + 60, 0.05)
    assert _decide(c, base + 1800).mode == "fallback"           # one coherent reading
    _observe_offset(c, base + 60 + 3600, -0.1)
    d = _decide(c, base + 5400)
    assert d.mode == "predictive" and c.state.fallback_reason is None


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def _algo():
    clock = Clock(T)
    a = FloorPredictAlgorithm("Chambre", 30, P, CFG, clock=clock, learning=LearningConfig())
    return a, clock


def _call(a, clock, at, t_air=None, offset=None, mode="heat", shedding=False, reading=True):
    clock.t = T + at
    if reading:
        a.last_measurement_ts = clock.t
    if offset is not None:
        obs = a.controller.observer
        if obs is not None and obs.state is not None:
            obs.propagate(clock.t, a.trace.segments(obs.state.last_ts, clock.t) or [(obs.state.last_ts, clock.t, 0.0, True)], 0.0, 8.0)
            t_air = obs.x[IDX_AIR] + offset
    return a.calculate(SP, t_air, 8.0, hvac_mode=mode, power_shedding=shedding)


@pytest.mark.parametrize("stop", ["off", "shedding"])
def test_inactive_period_interrupts_the_proof(stop):
    a, clock = _algo()
    _call(a, clock, 0, t_air=SP + 0.05)
    a.on_command_receipt(type("R", (), {"applied_on_percent": 0.0, "hvac_mode": "heat", "cycle_duration_sec": 1800.0})())
    _call(a, clock, 600, offset=-0.6)
    assert a.controller.observer.state.diverged_obs == 1
    # stop for 40 min, then back with a reading still far from the model
    if stop == "off":
        _call(a, clock, 1200, t_air=SP - 0.6, mode="off", reading=False)
        a.notify_off()
    else:
        _call(a, clock, 1200, t_air=SP - 0.6, shedding=True, reading=False)
    assert a.controller.observer.state.diverged_obs == 0
    _call(a, clock, 600 + 3700, offset=-0.6)
    assert a.mode == "predictive"
    # the run restarted at the return: confirmed only one hold later
    assert a.controller.observer.state.diverged_obs == 1
    # the return reading was assimilated at its own time with the power actually known (0)
    assert a.controller.observer.state.last_obs_ts == T + 600 + 3700


def test_provisional_candidate_survives_an_isolated_innovation_and_not_a_confirmed_one():
    a, clock = _algo()
    _call(a, clock, 0, t_air=SP + 0.05)
    m = a.manager
    # an offset above the model (no heater activity: no overshoot alert), so that only the
    # fallback can return the candidate
    m.state.provisional = Multipliers(k_gain=1.1)
    m.state.status = "provisional"
    m._make_ref(a.controller.observer.clone_state())
    _call(a, clock, 600, offset=+0.6)
    for k in (1, 2, 3):      # 80 min of silence after the isolated innovation
        _call(a, clock, k * 1800, t_air=a.controller.observer.x[IDX_AIR], reading=False)
    assert a.mode == "predictive" and m.state.provisional is not None
    _call(a, clock, 6000, offset=+0.6)      # second reading, 90 min after the first
    _call(a, clock, 4 * 1800, t_air=a.controller.observer.x[IDX_AIR], reading=False)
    assert a.mode == "fallback"
    assert m.state.provisional is None and m.alerts["fallback"] == 1


def test_diagnostics_distinguish_stale_sensor_and_divergence():
    a, clock = _algo()
    _call(a, clock, 0, t_air=SP)
    clock.t = T + STALE_SENSOR_S + 60
    diag = a.diagnostics()
    assert diag["sensor_stale"] is True
    assert diag["mode"] == "predictive" and diag["fallback_reason"] is None
    assert diag["divergence"]["confirmed"] is False


# -- a restart interrupts the proof -------------------------------------

def _restarted(a, clock, at):
    """Save, then load into a new algorithm at ``T + at`` (Home Assistant restarted)."""
    saved = a.save_state()
    clock.t = T + at
    b = FloorPredictAlgorithm("Chambre", 30, P, CFG, clock=clock, learning=LearningConfig())
    assert b.load_state(saved)
    return b


@pytest.mark.parametrize("down_s", [1200.0, 3 * 3600.0])
def test_restart_interrupts_the_divergence_run(down_s):
    # the case seen: one innovation of -0.6 degC at +10 min, restart, one more
    # innovation an hour later must not confirm a divergence across the unknown period
    a, clock = _algo()
    _call(a, clock, 0, t_air=SP + 0.05)
    _call(a, clock, 600, offset=-0.6)
    assert a.controller.observer.state.diverged_obs == 1
    b = _restarted(a, clock, 600 + down_s)
    st = b.controller.observer.state
    assert st.diverged_obs == 0 and st.diverged_since is None
    # the estimated temperatures are kept
    assert st.x == a.controller.observer.state.x
    first = 600 + down_s + 600
    _call(b, clock, first, offset=-0.6)
    assert b.mode == "predictive" and b.controller.observer.state.diverged_obs == 1
    # two readings after the restart covering the hold: the divergence is confirmed
    _call(b, clock, first + 3600, offset=-0.6)
    assert b.mode == "fallback" and b.controller.state.fallback_reason == "divergence_confirmed"


@pytest.mark.parametrize("down_s", [1200.0, 3 * 3600.0])
def test_restart_interrupts_the_recovery_run(down_s):
    a, clock = _algo()
    _call(a, clock, 0, t_air=SP + 0.05)
    _call(a, clock, 600, offset=-0.6)
    _call(a, clock, 600 + 3600, offset=-0.6)
    assert a.mode == "fallback"
    _call(a, clock, 5400, offset=0.05)           # one coherent reading before the stop
    assert a.controller.observer.state.coherent_obs == 1
    b = _restarted(a, clock, 5400 + down_s)
    assert b.mode == "fallback"                   # the mode is kept, not reset
    assert b.controller.observer.state.coherent_obs == 0
    back = 5400 + down_s + 600
    _call(b, clock, back + 3600 - 600, offset=0.05)   # 1 h after the pre-restart reading
    assert b.mode == "fallback" and b.controller.observer.state.coherent_obs == 1
    _call(b, clock, back + 3600 - 600 + 3600, offset=0.05)
    assert b.mode == "predictive"


def test_restart_interrupts_the_runs_of_the_reference_observer():
    a, clock = _algo()
    _call(a, clock, 0, t_air=SP + 0.05)
    m = a.manager
    m.state.provisional = Multipliers(k_gain=1.1)
    m.state.status = "provisional"
    m._make_ref(a.controller.observer.clone_state())
    _call(a, clock, 600, offset=+0.6)
    assert m.ref_obs.state.diverged_obs == 1
    b = _restarted(a, clock, 1800)
    assert b.manager.state.provisional is not None
    assert b.manager.ref_obs.state.diverged_obs == 0 and b.manager.ref_obs.state.coherent_obs == 0
