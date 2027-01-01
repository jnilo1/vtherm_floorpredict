"""Learning: admissibility of the data, validation of a candidate, observed service."""
import json
import re
from collections import Counter
from threading import Event, Thread

import pytest

from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig
from floorpredict.learning import LearningBuffer, LearningConfig, Multipliers, evaluation_set
from floorpredict.model import PRIOR_VERSION, FloorModelParams

PRIOR = FloorModelParams.default_for_power(890)


def algorithm(temp=19.5):
    clock = [1800000000.0]
    a = FloorPredictAlgorithm("room", 30, PRIOR, ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: clock[0], learning=LearningConfig())
    a.last_measurement_ts = clock[0]
    a.calculate(19.5, temp, 5, hvac_mode="heat", force=True)
    return a, clock


def test_all_horizons_present_for_regular_fully_known_buffer():
    cfg = LearningConfig(warmup_s=0)
    b = LearningBuffer()
    for t in range(0, 86400 + 1, 1800):
        b.add_obs(t, 19)
    b.add_segments([(0, 86400, 0, True)])
    ev = evaluation_set(b, cfg)
    counts = Counter(h for _, _, pairs in ev for h, _ in pairs)
    expected = {h: sum(t + h <= 86400 for t, _ in b.obs) for h in cfg.horizons_s}
    assert dict(counts) == expected, (dict(counts), expected)


def test_shedding_and_off_cancel_frozen_forecasts_and_mark_exclusion():
    a, clock = algorithm(17)
    assert a.manager.book.pending
    clock[0] += 60
    a.calculate(19.5, 19.5, 5, hvac_mode="heat", power_shedding=True, force=True)
    assert not a.manager.book.pending
    assert a.manager.learner.buffer.excl and a.manager.learner.buffer.excl[-1][2] == "shedding"
    assert a.manager.ep["excluded"]
    # OFF mode and unknown temperature take the same path
    clock[0] += 60
    a.calculate(19.5, 19.5, 5, hvac_mode="off")
    assert a.manager.inactive_kind == "off"
    clock[0] += 60
    a.calculate(19.5, None, 5, hvac_mode="heat")
    assert a.manager.inactive_kind == "no_temperature"
    # back to normal: the exclusion closes at the next decision and the scenario restarts
    clock[0] += 1800
    a.last_measurement_ts = clock[0]
    a.calculate(19.5, 17.0, 5, hvac_mode="heat", force=True)
    assert a.manager.inactive_kind is None
    assert any(e[2] in ("shedding", "off", "no_temperature") and e[1] >= clock[0] - 1 for e in a.manager.learner.buffer.excl)


def test_unknown_power_cannot_feed_validation_pairs():
    a, clock = algorithm()
    m = a.manager
    m.activate({"mult": Multipliers(k_gain=1.1), "x": None, "score_before": 0.1, "score_after": 0.05}, clock[0], {})
    t = clock[0]
    m.observe(t + 1800, 19.5, 5, [], t + 1800, {"setpoint": 19.5, "hvac_heat": True})
    m.after_decision(t + 1800, 0, "idle", 5, 19.5, [], {"hvac_heat": True})
    m.observe(t + 5400, 19.5, 5, [(t + 1800, t + 5400, 0, False)], t + 5400, {"setpoint": 19.5, "hvac_heat": True})
    assert m.pairs.n.get("1h", 0) == 0, m.pairs.summary()
    assert m.book.summary()["1h"]["unevaluable"] == 1
    # the same window with a known power is paired
    m.after_decision(t + 5400, 0, "idle", 5, 19.5, [(t + 1800, t + 5400, 0, True)], {"hvac_heat": True})
    m.observe(t + 9000, 19.5, 5, [(t + 5400, t + 9000, 0, True)], t + 9000, {"setpoint": 19.5, "hvac_heat": True})
    assert m.pairs.n.get("1h", 0) == 1


def test_buffer_rejects_one_second_heating_sequence():
    b = LearningBuffer()
    b.add_segments([(0, 1, 1, True), (1, 7200, 0, True)])
    for t, v in ((1, 19.3), (1801, 19.4), (3601, 19.3), (5401, 19.2)):
        b.add_obs(t, v)
    assert b.informative_sequences(LearningConfig()) == []
    # a full cycle of heating followed by the same idle is informative
    b2 = LearningBuffer()
    b2.add_segments([(0, 1800, 1, True), (1800, 9000, 0, True)])
    for t, v in ((1800, 19.3), (3600, 19.4), (5400, 19.3), (7200, 19.2)):
        b2.add_obs(t, v)
    assert b2.informative_sequences(LearningConfig())


def test_proposal_computed_before_a_new_decision_is_discarded():
    a, clock = algorithm()
    m = a.manager
    m.controller.state.heating = False
    entered, release = Event(), Event()
    m.learner.can_propose = lambda now: (True, "ok")
    _service(m, ref=(100.0, 0.05))  # v7: no proposal without a service reference
    real_compute = m.learner.compute

    def slow_compute(snap):
        entered.set()
        assert release.wait(5)
        res = real_compute(snap)
        res["best"] = Multipliers(k_gain=1.1)
        res["best_res"] = {"score": 0.05, "x": None, "last_ts": None, "per_horizon": {}}
        res["base"] = {"score": 0.1, "x": None, "last_ts": None, "per_horizon": {}}
        res["n_eval"] = 1
        return res

    m.learner.compute = slow_compute
    ctx = {"hvac_heat": True, "setpoint": 19.5}
    outcome = []
    worker = Thread(target=lambda: outcome.append(m.tick(clock[0], ctx)))
    worker.start()
    assert entered.wait(5)
    # the event loop processes a new decision that starts heating while the executor scores
    clock[0] += 60
    a.last_measurement_ts = clock[0]
    a.calculate(22, 17, 5, hvac_mode="heat", force=True)
    assert a.controller.state.heating
    release.set()
    worker.join(5)
    assert m.state.provisional is None and outcome == ["discarded"] and m.discarded_results == 1
    # the split API used by the HA handler: a stale snapshot is discarded the same way
    m.learner.compute = real_compute
    m.controller.state.heating = False
    snap = a.learning_prepare()
    assert snap is not None
    m.generation += 1  # anything happened meanwhile
    assert a.learning_apply(a.learning_compute(snap)) == "discarded"


# --- snapshots, scenarios and resets ---------------------------------------


def _setup_v2():
    now = [1800000000.0]
    a = FloorPredictAlgorithm("room", 30, FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0], learning=LearningConfig())
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 19.5, 5, hvac_mode="heat", force=True)
    return a, now


def test_new_observation_during_compute_discards_the_result_and_keeps_the_daily_slot():
    a, now = _setup_v2()
    m = a.manager
    m.learner.can_propose = lambda t: (True, "ok")
    _service(m, ref=(100.0, 0.05))  # v7: no proposal without a service reference
    before = m.state.last_proposal_ts
    snap = a.learning_prepare()
    result = a.learning_compute(snap)
    result.update(best=Multipliers(k_gain=1.1), base={"score": 0.1}, best_res={"score": 0.05, "x": list(a.controller.observer.x), "last_ts": now[0], "per_horizon": {}}, n_eval=1)
    n_decisions = a.decisions
    now[0] += 60
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 19.65, 5, hvac_mode="heat")
    assert a.decisions == n_decisions and a.controller.observer.state.checkpoint[1] == 19.65
    assert a.learning_apply(result) == "discarded"
    st = a.controller.observer.state
    assert st.last_obs_ts == now[0] and abs(st.checkpoint[1] - 19.65) < 1e-9 and m.state.provisional is None
    assert m.state.last_proposal_ts == before  # the slot is given back, the next tick may retry
    # without any observation in between, the same result is applied and the candidate carries
    # its own timestamps (assimilated up to the end of the snapshot)
    snap = a.learning_prepare()
    result = a.learning_compute(snap)
    result.update(best=Multipliers(k_gain=1.1), base={"score": 0.1}, best_res={"score": 0.05, "x": list(a.controller.observer.x), "last_ts": now[0], "per_horizon": {}}, n_eval=1)
    assert a.learning_apply(result) == "activated"
    assert a.controller.observer.state.last_obs_ts == now[0]


def test_known_applied_power_must_match_the_frozen_scenario():
    a, now = _setup_v2()
    m = a.manager
    m.activate({"mult": Multipliers(k_gain=1.1), "x": None, "score_before": 0.1, "score_after": 0.05}, now[0], {})
    t = now[0] + 1800
    m.observe(t, 19.5, 5, [], t, {"setpoint": 19.5, "hvac_heat": True})
    # stop requested, but the scheduler keeps the relay on for the whole hour
    m.after_decision(t, 0, "idle", 5, 19.5, [], {"hvac_heat": True})
    m.observe(t + 3600, 19.5, 5, [(t, t + 3600, 1, True)], t + 3600, {"setpoint": 19.5, "hvac_heat": True})
    assert m.pairs.n.get("1h", 0) == 0, m.pairs.summary()
    assert m.book.summary()["1h"]["unevaluable"] == 1
    # the same window with the relay really off is paired
    m.after_decision(t + 3600, 0, "idle", 5, 19.5, [(t, t + 3600, 1, True)], {"hvac_heat": True})
    m.observe(t + 7200, 19.5, 5, [(t + 3600, t + 7200, 0, True)], t + 7200, {"setpoint": 19.5, "hvac_heat": True})
    assert m.pairs.n.get("1h", 0) == 1


def test_prior_change_resets_the_learned_multipliers_instead_of_reinterpreting_them():
    a, now = _setup_v2()
    a.manager.state.validated = Multipliers(k_gain=1.2)
    saved = a.save_state()
    saved["learning"]["state"]["prior_version"] = "ancien-2026-11-01"
    b = FloorPredictAlgorithm("room", 30, FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0] + 60, learning=LearningConfig())
    b.load_state(saved)
    assert b.manager.state.validated.is_prior() and b.manager.events[-1]["kind"] == "prior_changed"
    assert b.model_source.startswith("prior:floor-")


def _taken_over(saved: dict, label: str) -> dict:
    """The saved state as the state store hands it over after copying it from FloorPI."""
    saved = json.loads(json.dumps(saved))
    saved["learning"]["state"]["prior_version"] = label
    saved["imported_from"] = {"key": "vtherm_floorpi.uid.00", "saved_at": saved["saved_at"]}
    return saved


def test_state_taken_over_from_floorpi_keeps_its_multipliers_under_another_prior_label():
    """FloorPI named the same prior differently. A state taken over from it (``imported_from``) with
    the identity of the current base keeps its learning; its label is rewritten."""
    a, now = _setup_v2()
    a.manager.state.validated = Multipliers(k_gain=1.2)
    b = FloorPredictAlgorithm("room", 30, FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0] + 60, learning=LearningConfig())
    b.load_state(_taken_over(a.save_state(), "label-given-by-floorpi"))
    assert b.manager.state.validated.k_gain == 1.2
    assert not any(e["kind"] in ("prior_changed", "base_changed") for e in b.manager.events)
    assert b.manager.state.prior_version == PRIOR_VERSION
    assert b.save_state()["learning"]["state"]["prior_version"] == PRIOR_VERSION


def test_state_taken_over_from_floorpi_on_another_base_is_reset():
    """The label is only ignored when the numbers are the same: another power is another base."""
    a, now = _setup_v2()
    a.manager.state.validated = Multipliers(k_gain=1.2)
    b = FloorPredictAlgorithm("room", 30, FloorModelParams.default_for_power(880), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0] + 60, learning=LearningConfig())
    b.load_state(_taken_over(a.save_state(), "label-given-by-floorpi"))
    assert b.manager.state.validated.is_prior()


def test_no_fingerprint_of_a_former_label_is_shipped():
    """A digest of a guessable label gives the label away: the code carries none."""
    from floorpredict import model

    assert not hasattr(model, "canonical_prior_version")
    assert not [n for n in vars(model) if "FORMER" in n or "DIGEST" in n]


def test_saved_learning_without_prior_version_is_reset():
    a, now = _setup_v2()
    a.manager.state.validated = Multipliers(k_gain=1.2)
    saved = a.save_state()
    del saved["learning"]["state"]["prior_version"]  # format of the first versions
    b = FloorPredictAlgorithm("room", 30, FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0] + 60, learning=LearningConfig())
    b.load_state(saved)
    assert b.manager.state.validated.is_prior()
    assert b.manager.events[-1]["kind"] == "prior_changed" and "inconnue" in b.manager.events[-1]["text"]
    assert b.manager.state.prior_version.startswith("floor-")
    # a fresh learning (no saved state) is simply the current prior, without event
    assert a.manager.state.prior_version.startswith("floor-") and not any(e["kind"] == "prior_changed" for e in a.manager.events)


def test_validation_requires_a_proven_improvement_at_two_hours():
    from floorpredict.forecasts import horizon_key

    a, now = _setup_v2()
    m = a.manager
    cfg = m.cfg
    m.activate({"mult": Multipliers(k_gain=1.1), "x": None, "score_before": 0.1, "score_after": 0.05}, now[0], {})
    m.state.episodes_since_activation = cfg.validation_min_episodes
    keys = [horizon_key(h) for h in cfg.horizons_s]
    # equal errors everywhere: enough pairs, no degradation, but no proof -> stays provisional
    for k, n in zip(keys, cfg.validation_min_pairs):
        for i in range(n):
            m.pairs.add(f"{i}:{int(float(k[:-1]) * 3600)}", 0.05, 0.05)
    assert m._check_validation(now[0] + 3600) is None and m.state.provisional is not None
    assert "ni validé ni rejeté" in m.state.reason
    # after the expiry without proof: back to the reliable set
    assert m._check_validation(now[0] + cfg.validation_expire_s + 1) == "expired" and m.state.provisional is None
    # improvement of 0.01 at 2 h validates, once the observed service is comparable to the reference
    m.activate({"mult": Multipliers(k_gain=1.1), "x": None, "score_before": 0.1, "score_after": 0.05}, now[0], {})
    m.state.episodes_since_activation = cfg.validation_min_episodes
    for k, n in zip(keys, cfg.validation_min_pairs):
        for i in range(n):
            m.pairs.add(f"{i}:{int(float(k[:-1]) * 3600)}", 0.04 if k == "2h" else 0.05, 0.05)
    _service(m, ref=(98.0, 0.10), current=(97.0, 0.12, 30.0, 2))
    assert m._check_validation(now[0] + 3600) == "validated" and m.state.validated.k_gain == 1.1


def _service(m, ref=None, current=None):
    """Set the observed-service state of a manager directly (unit tests of the rules)."""
    from floorpredict.service import ServiceWindow

    if ref is not None:
        inband, over = ref
        w = ServiceWindow(seconds=48 * 3600.0, inband_s=48 * 3600.0 * inband / 100.0, overshoot_max=over, n_obs=96, setpoint=19.5, started_ts=0.0, episodes=4)
        m.service.reference = {"window": w.to_dict(), "multipliers": m.state.validated.to_dict(), "since_ts": 0.0}
    if current is not None:
        inband, over, hours, episodes = current
        m.service.current = ServiceWindow(seconds=hours * 3600.0, inband_s=hours * 3600.0 * inband / 100.0, overshoot_max=over, n_obs=int(hours * 2), setpoint=19.5, started_ts=0.0, episodes=episodes)


# --- warm-up, shedding and alerts -----------------


def test_warmup_is_rearmed_after_an_off_period_and_after_a_long_stop():
    a, now = _setup_v2()
    m = a.manager
    m.warmup_active = False
    # three days with the thermostat off, the room cools to 12 degC
    now[0] += 3600
    a.calculate(19.5, 18.0, 5, hvac_mode="off")
    assert m.inactive_kind == "off"
    now[0] += 3 * 86400
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 12.0, 5, hvac_mode="heat", force=True)
    assert m.warmup_active and m.alerts["dip"] == 0
    # the recovery observations do not raise dip alerts until the band is reached
    for i in range(1, 6):
        now[0] += 1800
        a.last_measurement_ts = now[0]
        a.calculate(19.5, 12.0 + i, 5, hvac_mode="heat")
    assert m.alerts["dip"] == 0 and m.warmup_active
    now[0] += 1800
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 19.35, 5, hvac_mode="heat")
    assert not m.warmup_active
    # long HA interruption: the state saved before the gap is stale, the recovery is a warm-up too
    saved = a.save_state()
    b = FloorPredictAlgorithm("s2", 30, FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0] + 30 * 3600, learning=LearningConfig())
    assert not b.load_state(saved)
    assert b.manager.warmup_active


def test_disabled_learning_keeps_the_timestamped_processing():
    now = [1800000000.0]
    a = FloorPredictAlgorithm("ctl", 30, FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0], learning=LearningConfig(enabled=False))
    assert a.manager is not None
    a.last_measurement_ts = now[0] - 60
    a.calculate(19.5, 19.0, 5, hvac_mode="heat", force=True)
    assert a.controller.observer.state.last_obs_ts == now[0] - 60  # assimilated at its own time
    a.manager.learner.state.sequences_seen = 10
    ok, why = a.manager.learner.can_propose(now[0] + 86400)
    assert not ok and "désactivé" in why
    assert a.diagnostics()["learning"]["status"] == "prior"


def test_overshoot_alert_needs_a_recent_pulse_and_shedding_recovery_is_a_warmup():
    a, now = _setup_v2()
    m = a.manager
    # low absence setpoint, no heating for days, the weather warms the room above setpoint + 0.5
    m.warmup_active = False
    m.cooldown_active = False
    m.controller.state.last_on_ts = now[0] - 2 * 86400
    now[0] += 1800
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 20.1, 23.0, hvac_mode="heat")
    assert m.alerts["overshoot"] == 0
    # the same reading one hour after a pulse is an overshoot
    m.controller.state.last_on_ts = now[0] - 3600
    now[0] += 1800
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 20.1, 23.0, hvac_mode="heat")
    assert m.alerts["overshoot"] == 1
    # load shedding of two hours, then a slow recovery with the heater on: no dip alert
    b, t = _setup_v2()
    mb = b.manager
    mb.warmup_active = False
    t[0] += 1800
    b.calculate(19.5, 19.3, 5, hvac_mode="heat", power_shedding=True, force=True)
    t[0] += 7200
    b.last_measurement_ts = t[0]
    b.calculate(19.5, 18.9, 5, hvac_mode="heat", force=True)
    assert mb.warmup_active
    for i in range(6):
        t[0] += 1800
        b.last_measurement_ts = t[0]
        b.calculate(19.5, 18.85 + 0.05 * i, 5, hvac_mode="heat")
    assert mb.alerts["dip"] == 0


def test_overshoot_recency_uses_the_end_of_the_pulse():
    a, now = _setup_v2()
    m = a.manager
    m.warmup_active = False
    m.cooldown_active = False
    m.activate({"mult": Multipliers(k_gain=1.1), "x": None, "score_before": 0.1, "score_after": 0.05}, now[0], {})
    # a long warm-up started ten hours ago and ended one hour ago: the overshoot is the regulator's
    m.controller.state.last_on_ts = now[0] - 10 * 3600
    m.controller.state.last_off_ts = now[0] - 3600
    m.controller.state.heating = False
    now[0] += 1800
    a.last_measurement_ts = now[0]
    a.calculate(19.5, 20.1, 5.0, hvac_mode="heat")
    assert m.alerts["overshoot"] == 1 and m.state.provisional is None


# --- observed-service guard -----------------------------


def _provisional_with_good_forecasts(m, now, cfg):
    from floorpredict.forecasts import horizon_key

    m.activate({"mult": Multipliers(k_gain=0.9), "x": None, "score_before": 0.1, "score_after": 0.05}, now, {})
    m.state.episodes_since_activation = cfg.validation_min_episodes
    for k, n in zip([horizon_key(h) for h in cfg.horizons_s], cfg.validation_min_pairs):
        for i in range(n):
            m.pairs.add(f"{i}:{int(float(k[:-1]) * 3600)}", 0.03 if k == "2h" else 0.05, 0.05)


def test_better_forecasts_do_not_validate_a_degraded_service():
    a, now = _setup_v2()
    m, cfg = a.manager, a.manager.cfg
    _provisional_with_good_forecasts(m, now[0], cfg)
    _service(m, ref=(99.0, 0.05), current=(91.0, 0.19, 30.0, 3))   # the four-node + 0.8 P case
    assert m._check_validation(now[0] + 3600) == "rolled_back"
    assert m.state.provisional is None and "service dégradé" in m.state.reason
    assert m.service.service_refusals and m.service.service_refusals[-1][0] == "k_gain-"
    # overshoot alone also refuses
    _provisional_with_good_forecasts(m, now[0] + 7200, cfg)
    _service(m, ref=(99.0, 0.05), current=(99.0, 0.20, 30.0, 3))
    assert m._check_validation(now[0] + 7200 + 3600) == "rolled_back"


def test_small_successive_degradations_hit_the_consolidated_reference():
    a, now = _setup_v2()
    m, cfg = a.manager, a.manager.cfg
    _service(m, ref=(99.0, 0.05))
    inband = 99.0
    outcome = []
    for step in range(4):
        _provisional_with_good_forecasts(m, now[0] + step * 86400, cfg)
        inband -= 3.0   # each step 3 points worse than the previous one: never 5 at once
        _service(m, current=(inband, 0.05, 30.0, 3))
        outcome.append(m._check_validation(now[0] + step * 86400 + 3600))
        if outcome[-1] == "validated":
            # the reference does not follow a validated set that is worse than it
            assert not m.service.maybe_consolidate(m.state.validated.to_dict(), now[0] + step * 86400 + 3600)
    # measured against the consolidated reference (99 %), not the previous step: the second
    # 3-point step already exceeds 5 points and is refused
    assert outcome[:2] == ["validated", "rolled_back"]
    assert m.service.reference["window"]["inband_pct"] == 99.0


def test_insufficient_or_non_comparable_data_never_validate():
    a, now = _setup_v2()
    m, cfg = a.manager, a.manager.cfg
    # no reference yet: forecasts improved, service unprovable -> stays provisional, expires
    _provisional_with_good_forecasts(m, now[0], cfg)
    _service(m, current=(99.0, 0.05, 40.0, 3))
    assert m._check_validation(now[0] + 3600) is None and "non démontré" in m.state.reason
    assert m._check_validation(now[0] + cfg.validation_expire_s + 1) == "expired" and m.state.provisional is None
    # a reference exists but the candidate's window is short or at another setpoint
    _service(m, ref=(99.0, 0.05))
    _provisional_with_good_forecasts(m, now[0] + 10 * 86400, cfg)
    _service(m, current=(99.0, 0.05, 6.0, 1))
    assert m._check_validation(now[0] + 10 * 86400 + 3600) is None
    from floorpredict.service import ServiceWindow
    m.service.current = ServiceWindow(seconds=30 * 3600.0, inband_s=30 * 3600.0, overshoot_max=0.05, n_obs=60, setpoint=17.0, started_ts=0.0, episodes=3)
    assert m._check_validation(now[0] + 10 * 86400 + 7200) is None and "non comparable" in m.state.reason


def test_return_after_validation_is_persisted_and_blocks_the_direction():
    a, now = _setup_v2()
    m = a.manager
    _service(m, ref=(99.0, 0.05))
    m.state.validated = Multipliers(k_gain=0.81)
    m._apply_current(m.controller.observer.clone_state())
    m.state.sequences_seen = 5
    # rolling service clearly degraded under the validated set
    for i in range(60):
        m.service.rolling.append([now[0] + i * 1800.0, 1800.0, 0.6 if i % 2 else 0.0, 19.5])
    m.service.current.setpoint = 19.5
    m.service.last_setpoint = 19.5
    snap = m.prepare(now[0] + 60 * 1800.0, {"hvac_heat": True, "setpoint": 19.5})
    assert snap == {"verdict": "service_return"}
    assert m.state.validated.is_prior() and m.controller.params.power_w == 890.0
    assert m.service.service_refusals[-1][0] == "k_gain-"
    # the same direction is not proposed again on the same data
    assert "k_gain-" in m.service.blocked_directions(m.state.sequences_seen)
    m.learner.can_propose = lambda t: (True, "ok")
    m.service.rolling = []
    snap = m.prepare(now[0] + 61 * 1800.0, {"hvac_heat": True, "setpoint": 19.5})
    assert snap is not None and "k_gain-" in snap.get("blocked_directions", [])
    # persistence: the reference, the refusal and the return survive a restart
    saved = a.save_state()
    b = FloorPredictAlgorithm("s4", 30, FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800, min_on_s=1800), clock=lambda: now[0] + 7200.0, learning=LearningConfig())
    assert b.load_state(saved)
    assert b.manager.service.reference["window"]["inband_pct"] == 99.0 and b.manager.service.service_refusals[-1][0] == "k_gain-"
    assert b.manager.state.validated.is_prior()


def test_monitor_is_causal_and_time_weighted():
    from floorpredict.service import ServiceMonitor

    mon = ServiceMonitor()
    mon.observe(0.0, 19.5, 19.5, True)
    mon.observe(1800.0, 19.5, 19.5, True)        # 30 min in band
    mon.observe(1860.0, 19.9, 19.5, True)        # extra publication: weighs 60 s only
    mon.observe(3660.0, 19.9, 19.5, True)        # 30 min out of band
    w = mon.current
    assert w.seconds == 3660.0 and abs(w.inband_pct - 100.0 * 1800.0 / 3660.0) < 1e-9 and w.overshoot_max == pytest.approx(0.4)
    # an inadmissible observation (warm-up, shedding...) adds nothing; a setpoint change restarts the window
    mon.observe(5460.0, 18.0, 19.5, False)
    assert mon.current.seconds == 3660.0
    mon.observe(7260.0, 17.0, 17.0, True)
    assert mon.current.setpoint == 19.5 and mon.current.seconds == 3660.0   # first reading at the new setpoint: not comparable yet
    mon.observe(9060.0, 17.0, 17.0, True)
    assert mon.current.setpoint == 17.0 and mon.current.seconds == 1800.0
    # only observations enter: no reference to any plant or future value exists in the module
    import inspect, floorpredict.service as srv
    assert "plant" not in inspect.getsource(srv).lower().replace("plant trajectory", "")


# --- invariants of the service monitor ------------


def _ref(pct=100.0, setpoint=19.5, mult=None):
    from floorpredict.service import ServiceWindow

    w = ServiceWindow(seconds=48 * 3600, inband_s=48 * 3600 * pct / 100, setpoint=setpoint, episodes=3)
    return dict(window=w.to_dict(), multipliers=(mult or Multipliers()).to_dict(), since_ts=0)


def test_sub_tolerance_consolidations_cannot_erode_the_reference():
    from floorpredict.service import ServiceMonitor, ServiceWindow

    monitor = ServiceMonitor()
    monitor.reference = _ref()
    monitor.last_consolidated_ts = 0
    multipliers = Multipliers().to_dict()
    verdicts = []
    for i in range(1, 9):
        pct = 100 - 0.8 * i
        monitor.current = ServiceWindow(seconds=60 * 3600, inband_s=60 * 3600 * pct / 100, setpoint=19.5, episodes=3)
        verdict, _ = monitor.candidate_verdict()
        verdicts.append(verdict)
        if verdict == "refuse":
            break
        axis = Multipliers.NAMES[(i - 1) % 3]
        multipliers[axis] *= 0.9
        assert not monitor.maybe_consolidate(multipliers, i * 3 * 86400)  # a worse window never replaces the anchor
    assert "refuse" in verdicts and monitor.reference["window"]["inband_pct"] == 100.0
    # the same for the overshoot: small rises never move the anchor either
    monitor.current = ServiceWindow(seconds=60 * 3600, inband_s=60 * 3600, overshoot_max=0.015, setpoint=19.5, episodes=3)
    assert not monitor.maybe_consolidate(multipliers, 40 * 86400)
    # a window at least as good does replace it
    monitor.current = ServiceWindow(seconds=60 * 3600, inband_s=60 * 3600, overshoot_max=0.0, setpoint=19.5, episodes=3)
    assert monitor.maybe_consolidate({"k_gain": 0.9, "k_time": 1.0, "k_rest": 1.0}, 50 * 86400)


def test_rolling_window_keeps_the_setpoint_of_its_samples_and_expires_by_time():
    from floorpredict.service import ServiceMonitor

    monitor = ServiceMonitor()
    monitor.reference = _ref(setpoint=19.5)
    for i in range(53):
        monitor.observe(i * 1800, 17.4, 17.0, True)
    for i in range(1, 25):
        monitor.observe((52 + i) * 1800, 17.4 + 2.1 * i / 24, 19.5, False)
    monitor.observe(77 * 1800, 19.5, 19.5, True)
    assert monitor.current.hours == 0.5 and monitor.current.inband_pct == 100
    bad, why = monitor.validated_verdict(77 * 1800)
    assert not bad and "insuffisante" in why
    assert monitor.rolling_window(77 * 1800).hours == 0.5  # the 26 h at 17 degC are not relabelled
    # expiry at the time of the check, without new observations
    assert monitor.rolling_window(77 * 1800 + 80 * 3600).hours == 0.0


def test_prior_migration_voids_the_service_reference_too():
    from floorpredict.service import ServiceWindow

    now = 1800000000.0
    params = FloorModelParams.default_for_power(890)
    old = FloorPredictAlgorithm("old", 30, params, clock=lambda: now, learning=LearningConfig())
    service = old.manager.service
    service.reference = _ref(mult=Multipliers(k_gain=1.2))
    service.last_consolidated_ts = now - 3600
    service.current = ServiceWindow(seconds=30 * 3600, inband_s=15 * 3600, setpoint=19.5, episodes=3)
    service.rolling = [[now - (60 - i) * 1800, 1800, 0.6 if i % 2 else 0, 19.5] for i in range(60)]
    service.refuse_direction("k_gain-", now - 60, 2)
    saved = old.save_state()
    saved["learning"]["state"]["prior_version"] = "different-prior"
    new = FloorPredictAlgorithm("new", 30, params, clock=lambda: now + 60, learning=LearningConfig())
    new.load_state(saved)
    assert new.manager.state.validated.is_prior()
    assert new.manager.service.reference is None and not new.manager.service.service_refusals and not new.manager.service.rolling
    result = new.manager.prepare(now + 60, dict(hvac_heat=True, setpoint=19.5))
    assert new.manager.state.validated.is_prior() and result != {"verdict": "service_return"}
    # an explicit replacement of the prior voids them as well
    new.manager.service.reference = _ref(mult=Multipliers(k_gain=1.2))
    new.set_model(FloorModelParams.default_for_power(700), "file")
    assert new.manager.service.reference is None
