"""Timestamped assimilation, applied-power segments, frozen forecasts, learning
proposal/validation/rollback and persistence (HA-free)."""
import pytest

from floorpredict.adaptive import ModelManager
from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.forecasts import ForecastBook, PairedErrors
from floorpredict.learning import (
    LearningBuffer, LearningConfig, Multipliers, evaluation_set, peak_passed, replay_score,
)
from floorpredict.model import IDX_AIR, IDX_SLAB, DiscreteModel, FloorModelParams
from floorpredict.observer import StateObserver
from floorpredict.power_trace import AppliedPowerTrace

PRIOR = FloorModelParams.default_for_power(890.0)
SP = 19.5
T0 = 1_800_000_000.0


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class Receipt:
    def __init__(self, u, cycle=1800.0):
        self.applied_on_percent = u
        self.hvac_mode = "heat"
        self.cycle_duration_sec = cycle


# --- applied power segments -------------------------------------------------------------


def test_receipt_segments_on_then_off_then_unknown():
    tr = AppliedPowerTrace()
    tr.record(0.0, 0.5, 1800.0)
    segs = tr.segments(0.0, 3600.0)
    assert segs == [(0.0, 900.0, 1.0, True), (900.0, 1800.0, 0.0, True), (1800.0, 3600.0, 0.5, False)]
    assert tr.unknown_s(0.0, 3600.0) == 1800.0
    assert tr.mean(0.0, 1800.0) == pytest.approx(0.5)
    tr.record(1800.0, 0.0)  # legacy record: held and known
    assert tr.segments(1700.0, 2000.0) == [(1700.0, 2000.0, 0.0, True)]  # adjacent equal pieces merge
    assert tr.unknown_s(0.0, 3600.0) == 0.0
    tr2 = AppliedPowerTrace()
    tr2.load(tr.to_dict())
    assert tr2.segments(0.0, 3600.0) == tr.segments(0.0, 3600.0)


def test_segments_before_first_record_are_unknown():
    tr = AppliedPowerTrace()
    tr.record(100.0, 1.0)
    assert tr.segments(0.0, 200.0) == [(0.0, 100.0, 1.0, False), (100.0, 200.0, 1.0, True)]
    assert tr.segments(0.0, 50.0) == [(0.0, 50.0, 1.0, False)]
    assert AppliedPowerTrace().segments(0.0, 10.0) == []


# --- observer: once, at the timestamp, with rewind -----------------------------------------


def test_assimilate_once_and_rewind_for_a_late_observation():
    model = DiscreteModel(PRIOR)
    obs = StateObserver(model)
    obs.reset(18.0, 0.0)
    segs = [(0.0, 3600.0, 1.0, True)]
    assert obs.assimilate(1800.0, 18.3, segs, 1.0, 5.0) is not None
    assert obs.assimilate(1800.0, 18.3, segs, 1.0, 5.0) is None  # same observation: ignored
    assert obs.state.obs_ignored == 1
    obs.propagate(3600.0, segs, 1.0, 5.0)  # decision at 3600 before the 3000 s reading arrived
    x_direct = list(obs.x)
    inn = obs.assimilate(3000.0, 18.6, segs, 1.0, 5.0)  # late observation: rewind, correct, re-propagate
    assert inn is not None and obs.state.last_ts == 3600.0 and obs.state.last_obs_ts == 3000.0
    # the same inputs assimilated in order give the same state (exactness of the rewind)
    ref = StateObserver(model)
    ref.reset(18.0, 0.0)
    ref.assimilate(1800.0, 18.3, segs, 1.0, 5.0)
    ref.assimilate(3000.0, 18.6, segs, 1.0, 5.0)
    ref.propagate(3600.0, segs, 1.0, 5.0)
    assert obs.x == pytest.approx(ref.x, abs=1e-9)
    assert obs.x != pytest.approx(x_direct, abs=1e-6)
    # too old to rewind (before the previous assimilation): ignored
    assert obs.assimilate(2000.0, 18.4, segs, 1.0, 5.0) is None


def test_unknown_input_is_counted_not_invented():
    obs = StateObserver(DiscreteModel(PRIOR))
    obs.reset(18.0, 0.0)
    obs.propagate(1800.0, [(0.0, 900.0, 1.0, True), (900.0, 1800.0, 1.0, False)], 1.0, 5.0)
    assert obs.state.unknown_input_s == 900.0
    d = obs.state.to_dict()
    obs2 = StateObserver(DiscreteModel(PRIOR))
    assert obs2.restore(d) and obs2.state.unknown_input_s == 900.0 and obs2.state.checkpoint == d["checkpoint"]


# --- frozen forecasts ------------------------------------------------------------------------


def test_forecast_book_emit_evaluate_cancel_and_pair():
    model = DiscreteModel(PRIOR)
    book = ForecastBook(tolerance_s=900.0, slot_s=1800.0)
    x0 = [21.0, 19.0, 16.0]
    assert book.emit(1000.0, x0, 0.0, 5.0)
    assert not book.emit(1500.0, x0, 0.0, 5.0)  # same slot
    assert len(book.pending) == 3
    # an observation 10 min after the 1 h due time is evaluated at its real time
    z = model.step(x0, 0.0, 5.0, 4600.0 - 1000.0)
    res = book.on_observation(4600.0, z[IDX_AIR] + 0.05, model)
    assert len(res) == 1 and res[0][1] == pytest.approx(0.05)
    assert book.summary()["1h"]["evaluated"] == 1 and book.summary()["1h"]["mae_c"] == pytest.approx(0.05)
    # a relight cancels the 2 h and 4 h due times
    assert book.on_command_change(5000.0, 1.0) == 2
    assert book.summary()["2h"]["cancelled"] == 1 and not book.pending
    # not evaluable when no observation falls within the tolerance
    book2 = ForecastBook()
    book2.emit(0.0, x0, 0.0, 5.0)
    book2.on_observation(3600.0 + 1000.0, 19.0, model)
    assert book2.summary()["1h"]["unevaluable"] == 1 and book2.summary()["1h"]["evaluated"] == 0
    # pairing on the same key
    pairs = PairedErrors()
    pairs.add("0:3600", 0.10, 0.04)
    pairs.add("0:3600", 0.10, 0.04)  # duplicate ignored
    pairs.add("1800:3600", -0.02, 0.06)
    assert pairs.n["1h"] == 2 and pairs.delta("1h") == pytest.approx((0.12 - 0.10) / 2)
    b3 = ForecastBook()
    b3.load(book.to_dict())
    assert b3.summary() == book.summary()


# --- buffer and replay score -------------------------------------------------------------------


def _simulate_buffer(plant_gain: float, days: float = 4.0, cycle_s: float = 1800.0):
    """Closed-loop run of the controller on a plant with another gain; returns the buffer."""
    plant = DiscreteModel(FloorModelParams(**{**PRIOR.to_dict(), "power_w": PRIOR.power_w * plant_gain}))
    ctrl = PredictiveCutController(PRIOR, ControllerConfig(cycle_s=cycle_s, min_on_s=cycle_s))
    buf = LearningBuffer()
    x = [17.5, 16.0, 13.0]
    u = 0.0
    t = 0.0
    while t < days * 86400:
        if t % cycle_s == 0:
            d = ctrl.update(t, round(x[IDX_AIR], 2), 5.0, SP, u)
            buf.add_setpoint(t, SP)
            if u != d.on_percent:
                pass
            u_new = d.on_percent
            buf.add_segments([(t, t + u_new * cycle_s, 1.0, True), (t + u_new * cycle_s, t + cycle_s, 0.0, True)] if 0 < u_new < 1 else [(t, t + cycle_s, u_new, True)])
            u = u_new
        if t % 1800 == 600:
            buf.add_obs(t, round(x[IDX_AIR], 2))
            buf.add_ext(t, 5.0)
        # plant with the pulse at the start of the cycle
        in_pulse = (t % cycle_s) < u * cycle_s
        x = plant.step(x, 1.0 if in_pulse else 0.0, 5.0, 60.0)
        t += 60.0
    return buf


def test_informative_sequences_and_peak_passed():
    assert peak_passed([19.3, 19.5, 19.6, 19.55]) and not peak_passed([19.3, 19.5, 19.6])
    buf = _simulate_buffer(1.0, days=3.0)
    cfg = LearningConfig()
    seqs = buf.informative_sequences(cfg)
    assert len(seqs) >= 3 and any(k == "warm-up" for _a, _b, k in seqs) and any(k == "restitution" for _a, _b, k in seqs)
    # an unknown input portion inside a sequence removes it
    buf.segs[3][3] = False
    assert len(buf.informative_sequences(cfg)) < len(seqs)
    d = buf.to_dict()
    b2 = LearningBuffer()
    b2.load(d)
    assert b2.obs == buf.obs and b2.segs == buf.segs


def test_replay_score_prefers_the_right_gain_neighbour():
    cfg = LearningConfig()
    for plant_gain, better in ((1.2, "k_gain"), (0.8, "k_gain")):
        buf = _simulate_buffer(plant_gain, days=4.0)
        ev = evaluation_set(buf, cfg)
        assert ev and all(len(p) for _i, _t, p in ev)
        base = replay_score(PRIOR, Multipliers(), buf, cfg, ev)
        scores = {m.key(): replay_score(PRIOR, m, buf, cfg, ev)["score"] for m in Multipliers().neighbours(0.1, 0.5, 2.0)}
        best = min(scores, key=scores.get)
        # 0.4.6: the step down is the reciprocal grid point 1 / 1.1
        expected = Multipliers(k_gain=1.1 if plant_gain > 1 else round(1 / 1.1, 6)).key()
        assert best == expected and scores[best] < base["score"]
        assert base["x"] is not None and len(base["x"]) == 3


def test_multipliers_apply_bounds_and_neighbours():
    m = Multipliers(k_gain=1.1, k_time=0.9, k_rest=1.0)
    p = m.apply(PRIOR)
    assert p.power_w == pytest.approx(PRIOR.power_w * 1.1) and p.C_s == pytest.approx(PRIOR.C_s * 0.9) and p.G_ae == PRIOR.G_ae
    assert len(Multipliers().neighbours(0.1, 0.5, 2.0)) == 6
    assert len(Multipliers(k_gain=0.5).neighbours(0.1, 0.5, 2.0)) == 5  # lower bound reached
    assert Multipliers.from_dict(m.to_dict()) == m and Multipliers().is_prior()


# --- manager through the algorithm (chronological, causal) ----------------------------------------


def _run_algo(plant_gain: float, days: float, cfg: LearningConfig | None = None, algo: FloorPredictAlgorithm | None = None, clk: Clock | None = None, x=None, sensor_delay_s=20.0):
    cycle = 1800.0
    plant = DiscreteModel(FloorModelParams(**{**PRIOR.to_dict(), "power_w": PRIOR.power_w * plant_gain}))
    clk = clk or Clock()
    if algo is None:
        algo = FloorPredictAlgorithm("sim", 30, PRIOR, ControllerConfig(cycle_s=cycle, min_on_s=cycle), clock=clk, learning=cfg or LearningConfig())
    x = x or [17.5, 16.0, 13.0]
    u, start, current, pending, events = 0.0, None, round(x[IDX_AIR], 2), None, []
    t_end = clk.t + days * 86400
    first = True
    while clk.t < t_end:
        ts = clk.t
        if ts % cycle == 600.0:
            pending = (ts, round(x[IDX_AIR], 2))
        if pending and ts >= pending[0] + sensor_delay_s:
            algo.last_measurement_ts, current, pending = pending[0], pending[1], None
        if ts % cycle == 1260.0 or first:
            on = algo.calculate(SP, current, 5.0, hvac_mode="heat", cycle_boundary=True, force=first)
            first = False
            if on is not None:
                algo.on_command_receipt(Receipt(on, cycle))
                u, start = on, ts
            if algo.learning_due():
                ev = algo.learning_tick()
                if ev:
                    events.append((ts, ev, algo.model_source))
        heat = 1.0 if start is not None and ts < start + u * cycle else 0.0
        x = plant.step(x, heat, 5.0, 60.0)
        clk.t += 60.0
    return algo, events, x, clk


def test_learning_proposes_validates_and_never_blocks_the_command():
    algo, events, _x, _clk = _run_algo(1.2, days=5.0)
    kinds = [e[1] for e in events]
    assert "activated" in kinds and "validated" in kinds
    L = algo.diagnostics()["learning"]
    assert L["validated"]["k_gain"] > 1.0 and algo.model_source == "learned:validé"
    assert L["counters"]["validated"] >= 1 and L["last_duration_ms"] is not None
    assert algo.decisions > 5 * 40  # decisions kept coming every cycle
    assert algo.diagnostics()["model"]["power_w"] == pytest.approx(PRIOR.power_w * L["validated"]["k_gain"])


def test_prior_kept_when_the_plant_matches():
    algo, events, _x, _clk = _run_algo(1.0, days=5.0)
    L = algo.diagnostics()["learning"]
    assert L["validated"] == Multipliers().to_dict() or L["counters"]["rolled_back"] >= 1
    assert "activated" not in [e[1] for e in events] or L["counters"]["rolled_back"] >= 1 or L["validated"] == Multipliers().to_dict()


def test_rollback_on_grave_alert_and_refusal_memory():
    algo, events, x, clk = _run_algo(1.2, days=2.5)
    m = algo.manager
    if m.state.provisional is None:
        # force a provisional candidate for the test
        m.activate({"mult": Multipliers(k_gain=1.1), "x": None, "last_ts": None, "score_before": 0.1, "score_after": 0.05, "per_horizon": {}}, clk.t, {})
    assert m.state.provisional is not None
    m.warmup_active = False
    m.last_setpoint = SP
    m.observe(clk.t + 10, SP + 0.6, 5.0, [], clk.t + 10, {"setpoint": SP, "hvac_heat": True})
    assert m.state.provisional is None and m.state.status == "rolled_back" and m.state.refusals
    assert algo.model_source.startswith("learned:retour") or algo.model_source.endswith("(retour)")
    # the refused candidate is remembered: it is excluded from the next proposal's snapshot
    snap = m.learner.snapshot(clk.t + 20)
    assert Multipliers(k_gain=1.1).key() in snap["refused"]


def test_persistence_short_and_long_stop_keep_the_learning():
    algo, _events, x, clk = _run_algo(1.2, days=4.0)
    saved = algo.save_state()
    assert saved["learning"]["state"]["validated"]["k_gain"] >= 1.0
    # short stop: thermal state and learning restored
    clk2 = Clock(clk.t + 600)
    a2 = FloorPredictAlgorithm("sim", 30, PRIOR, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0), clock=clk2, learning=LearningConfig())
    assert a2.load_state(saved)
    assert a2.manager.state.validated == algo.manager.state.validated
    assert a2.controller.observer.state is not None and a2.controller.params.power_w == pytest.approx(algo.controller.params.power_w)
    assert len(a2.manager.learner.buffer.obs) == len(algo.manager.learner.buffer.obs)
    # long stop (3 days): thermal state dropped, learning kept, no forecast pending
    clk3 = Clock(clk.t + 3 * 86400)
    a3 = FloorPredictAlgorithm("sim", 30, PRIOR, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0), clock=clk3, learning=LearningConfig())
    assert not a3.load_state(saved)
    assert a3.manager.state.validated == algo.manager.state.validated
    assert a3.controller.observer.state is None and not a3.manager.book.pending
    # the set in command is kept (a provisional candidate stays in validation, its reference is rebuilt)
    assert a3.controller.params.power_w == pytest.approx(PRIOR.power_w * algo.manager.state.current.k_gain)
    assert (a3.manager.ref_obs is not None) == (algo.manager.state.provisional is not None)
    # the buffer survives and the next decision works
    assert a3.calculate(SP, 19.0, 5.0, hvac_mode="heat", force=True) is not None


def test_observation_is_assimilated_once_whatever_the_number_of_calls():
    clk = Clock()
    algo = FloorPredictAlgorithm("sim", 30, PRIOR, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0), clock=clk, learning=LearningConfig())
    algo.last_measurement_ts = clk.t - 60
    algo.calculate(SP, 19.0, 5.0, hvac_mode="heat", force=True)
    n0 = algo.controller.observer.state.corrections
    for _ in range(5):
        clk.t += 60
        algo.calculate(SP, 19.0, 5.0, hvac_mode="heat")
    assert algo.controller.observer.state.corrections == n0  # same measurement time: not re-assimilated
    algo.last_measurement_ts = clk.t - 30
    algo.calculate(SP, 19.05, 5.0, hvac_mode="heat")
    assert algo.controller.observer.state.corrections == n0 + 1
    # a timestamp in the future is rejected and counted
    algo.last_measurement_ts = clk.t + 600
    algo.calculate(SP, 19.1, 5.0, hvac_mode="heat")
    assert algo.controller.observer.state.corrections == n0 + 1 and algo.manager.obs_rejected_future == 1


def test_reset_learning_service_and_legacy_path_without_learning():
    clk = Clock()
    algo = FloorPredictAlgorithm("sim", 30, PRIOR, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0), clock=clk, learning=LearningConfig())
    algo.manager.state.validated = Multipliers(k_gain=1.2)
    algo.reset_learning()
    assert algo.manager.state.validated.is_prior() and algo.model_source.startswith("prior:floor")
    legacy = FloorPredictAlgorithm("sim", 30, PRIOR, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0), clock=clk)
    assert legacy.manager is None and "learning" not in legacy.diagnostics()
    assert legacy.calculate(SP, 19.0, 5.0, hvac_mode="heat", force=True) is not None
