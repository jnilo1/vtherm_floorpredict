"""Regressions: retries, refusals and restarts of the learning.

1. an imposed stop (OFF, load shedding) ends the pulse in the controller and the next call decides;
2. a refused set or direction is retried after enough *new* informative sequences (monotone count),
   not after a change of the rolling buffer count;
3. a restart after 6-24 h (thermal state kept) re-arms the warm-up and credits no service time
   across the interruption.
"""
from floorpredict.algo import FloorPredictAlgorithm
from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.learning import Learner, LearningConfig, LearningState, Multipliers
from floorpredict.model import FloorModelParams
from floorpredict.service import ServiceMonitor

T0 = 1800000000.0


def make_algorithm(clock):
    return FloorPredictAlgorithm(
        "room", 30, FloorModelParams.default_for_power(890),
        ControllerConfig(cycle_s=1800, min_on_s=1800),
        clock=lambda: clock[0], learning=LearningConfig(),
    )


# -- 1. imposed stop ------------------------------------------------------------------------


def test_off_then_forced_resume_records_a_new_pulse():
    clock = [T0]
    algo = make_algorithm(clock)
    algo.last_measurement_ts = clock[0]
    assert algo.calculate(19.5, 17.0, 5, hvac_mode="heat", force=True) == 1
    algo.trace.record(clock[0], 1, 1800)
    clock[0] += 600
    assert algo.calculate(19.5, 17.0, 5, hvac_mode="off", force=True) == 0
    algo.notify_off()
    st = algo.controller.state
    assert not st.heating and st.last_off_ts == T0 + 600 and st.off_imposed
    clock[0] += 600
    algo.last_measurement_ts = clock[0]
    assert algo.calculate(19.5, 17.0, 5, hvac_mode="heat", force=True) == 1
    assert len(st.pulse_starts) == 2
    assert st.last_on_ts == T0 + 1200 and st.last_off_ts == T0 + 600
    assert st.last_reason == "resume" and not st.off_imposed


def test_shedding_release_recalculates_without_waiting_for_previous_cycle():
    clock = [T0]
    algo = make_algorithm(clock)
    algo.last_measurement_ts = clock[0]
    assert algo.calculate(19.5, 17.0, 5, hvac_mode="heat", force=True) == 1
    clock[0] += 60
    assert algo.calculate(19.5, 17.0, 5, hvac_mode="heat", power_shedding=True) == 0
    clock[0] += 60
    algo.last_measurement_ts = clock[0]
    # ordinary mid-cycle call: no new setpoint, no force flag
    assert algo.calculate(19.5, 17.0, 5, hvac_mode="heat") == 1
    assert len(algo.controller.state.pulse_starts) == 2
    # the following ordinary call stays within the new cycle
    clock[0] += 60
    decisions = algo.decisions
    assert algo.calculate(19.5, 17.0, 5, hvac_mode="heat") == 1
    assert algo.decisions == decisions


def test_imposed_stop_while_idle_keeps_the_last_cut():
    c = PredictiveCutController(FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800))
    c.state.last_off_ts = T0 - 3600.0
    assert not c.stop_imposed(T0, "off")
    assert c.state.last_off_ts == T0 - 3600.0 and not c.state.off_imposed


def test_imposed_stop_after_a_finished_partial_cycle_is_the_planned_cut():
    c = PredictiveCutController(FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800))
    st = c.state
    st.heating, st.on_percent, st.last_on_ts = True, 0.4, T0 - 7200.0
    st.planned_off_ts = T0 - 600.0
    assert c.stop_imposed(T0, "shedding")
    assert st.last_off_ts == T0 - 600.0 and not st.heating and not st.off_imposed
    # interrupted before the planned opening: imposed, dated now
    st.heating, st.on_percent, st.planned_off_ts = True, 0.4, T0 + 600.0
    assert c.stop_imposed(T0, "shedding")
    assert st.last_off_ts == T0 and st.off_imposed


def test_resume_is_not_taken_when_the_peak_already_reaches_target():
    c = PredictiveCutController(FloorModelParams.default_for_power(890), ControllerConfig(cycle_s=1800))
    c.state.off_imposed = True
    c.observer.reset(19.3, T0)
    # the resume is decided only when allowed (short, same context)
    on, reason = c._decide_predictive(T0, 19.5, 5.0, 19.5, peak=19.7, resume_ok=True)
    assert on == 0.0 and reason == "resume_not_needed"
    on, reason = c._decide_predictive(T0, 19.3, 5.0, 19.5, peak=19.4, resume_ok=True)
    assert on > 0.0 and reason in ("resume", "resume_partial")
    # not allowed: the normal path (air above the relight threshold -> idle)
    on, reason = c._decide_predictive(T0, 19.45, 5.0, 19.5, peak=19.46, resume_ok=False)
    assert on == 0.0 and reason == "idle"


def test_imposed_stop_survives_a_restart():
    clock = [T0]
    algo = make_algorithm(clock)
    algo.last_measurement_ts = clock[0]
    algo.calculate(19.5, 17.0, 5, hvac_mode="heat", force=True)
    clock[0] += 60
    algo.calculate(19.5, 17.0, 5, hvac_mode="heat", power_shedding=True)
    saved = algo.save_state()
    clock[0] += 60
    resumed = make_algorithm(clock)
    assert resumed.load_state(saved)
    assert resumed.controller.state.off_imposed and resumed._resume_pending
    resumed.last_measurement_ts = clock[0]
    assert resumed.calculate(19.5, 17.0, 5, hvac_mode="heat") == 1


# -- 2. monotone count of informative sequences -------------------------------------------------


def feed_day(buf, day):
    """Six 1 h pulses followed by a 3 h observed idle (one restitution each)."""
    for k in range(6):
        start = day * 86400 + k * 4 * 3600
        buf.add_segments([(start, start + 3600, 1, True), (start + 3600, start + 4 * 3600, 0, True)])
        for offset, temp in ((0, 19.0), (1800, 19.2), (3600, 19.4), (5400, 19.5), (7200, 19.4),
                             (9000, 19.3), (10800, 19.2), (12600, 19.1)):
            buf.add_obs(start + offset, temp)


def test_refused_direction_reopens_after_a_week_of_new_sequences():
    cfg = LearningConfig()
    learner = Learner(FloorModelParams.default_for_power(890), cfg)
    monitor = ServiceMonitor()
    seen = {}
    for day in range(14):
        feed_day(learner.buffer, day)
        now = (day + 1) * 86400.0
        learner.buffer.prune(now)
        learner.note_sequences(now)
        seen[day + 1] = (learner.state.sequences_seen, learner.state.sequences_total)
        if day + 1 == 7:
            monitor.refuse_direction("k_gain-", now, learner.state.sequences_total)
            learner.record_refusal(CAND, learner.state.validated, now, "degradation")
            assert "k_gain-" in monitor.blocked_directions(learner.state.sequences_total)
    # the rolling buffer plateaus, the total keeps counting
    assert seen[7][0] == seen[14][0]
    assert seen[14][1] - seen[7][1] >= 35
    assert "k_gain-" not in monitor.blocked_directions(learner.state.sequences_total)
    assert CAND.key() not in learner.snapshot(14 * 86400.0)["refused"]


CAND = Multipliers(k_gain=0.9)


def test_counting_twice_adds_nothing():
    learner = Learner(FloorModelParams.default_for_power(890), LearningConfig())
    feed_day(learner.buffer, 0)
    learner.note_sequences(86400.0)
    total = learner.state.sequences_total
    assert total > 0
    learner.note_sequences(86400.0 + 1800.0)
    assert learner.state.sequences_total == total


def test_pulse_truncated_at_the_buffer_edge_is_not_new():
    cfg = LearningConfig()
    learner = Learner(FloorModelParams.default_for_power(890), cfg)
    buf = learner.buffer
    # a 5 h warm-up split in two segments (full power, then 0.8), observed every 10 min
    buf.add_segments([(0, 5400, 1, True), (5400, 18000, 0.8, True), (18000, 25000, 0, True)])
    for t in range(0, 25000, 600):
        buf.add_obs(t, 18.0 + t / 25000.0)
    learner.note_sequences(25000.0)
    total = learner.state.sequences_total
    assert total >= 1
    # the first segment expires, the pulse now starts at 5400 at the edge of the buffer
    now = buf.keep_s + 5401.0
    buf.prune(now)
    # still informative, with a start moved to the edge
    assert [q[0] for q in buf.informative_sequences(cfg)] == [5400]
    learner.note_sequences(now)
    assert learner.state.sequences_total == total


def test_state_saved_before_041_migrates_without_unblocking():
    old = LearningState().to_dict()
    old.pop("sequences_total")
    old.pop("sequence_marks")
    old.pop("refusal_history")
    old["sequences_seen"] = 30
    old["refusals"] = [["1.10/1.00/1.00", 0.0, 42]]
    st = LearningState.from_dict(old)
    assert st.sequences_total == 42 and st.sequence_marks is None
    learner = Learner(FloorModelParams.default_for_power(890), LearningConfig())
    learner.state = st
    feed_day(learner.buffer, 0)
    learner.note_sequences(86400.0)
    # the first count only sets the marks: the refusal still needs new sequences
    assert st.sequences_total == 42 and st.sequence_marks
    assert "1.10/1.00/1.00" in learner.snapshot(86400.0)["refused"]
    feed_day(learner.buffer, 1)
    learner.note_sequences(2 * 86400.0)
    assert st.sequences_total > 43
    # round trip
    assert LearningState.from_dict(st.to_dict()).sequences_total == st.sequences_total


# -- 3. restart after 6-24 h ----------------------------------------------------------------------


def restart_after(hours, air_after=17.0):
    clock = [T0]
    algo = make_algorithm(clock)
    algo.last_measurement_ts = clock[0]
    algo.calculate(19.5, 19.5, 5, hvac_mode="heat", force=True)
    assert not algo.manager.warmup_active
    saved = algo.save_state()
    clock[0] += hours * 3600
    resumed = make_algorithm(clock)
    assert resumed.load_state(saved)
    assert resumed.manager.service.last_obs_ts is None
    resumed.last_measurement_ts = clock[0]
    resumed.calculate(19.5, air_after, 5, hvac_mode="heat", force=True)
    return resumed, clock


def test_eight_hour_restart_rearms_warmup_before_measuring_service():
    resumed, clock = restart_after(8)
    assert resumed.manager.warmup_active
    assert resumed.manager.service.current.seconds == 0.0
    # an hour of recovery at 17 °C raises no dip alert
    for _ in range(6):
        clock[0] += 600
        resumed.last_measurement_ts = clock[0]
        resumed.calculate(19.5, 17.0, 5, hvac_mode="heat")
    assert resumed.manager.alerts["dip"] == 0


def test_short_restart_keeps_the_maintenance_context():
    resumed, _clock = restart_after(2, air_after=19.5)
    assert not resumed.manager.warmup_active


# -- 2b. escalating retry wait -------------------------------------


def bare_learner():
    return Learner(FloorModelParams.default_for_power(890), LearningConfig())


def refuse_and_measure(learner, kind="degradation", validated=None):
    """Refuse CAND now and return the number of new sequences after which it is free again."""
    st = learner.state
    validated = validated or st.validated
    learner.record_refusal(CAND, validated, 0.0, kind)
    n = 0
    while CAND.key() in learner.blocked_candidates(validated):
        st.sequences_total += 1
        n += 1
        assert n < 100
    return n


def test_repeated_refusals_wait_2_4_8_then_8():
    learner = bare_learner()
    assert [refuse_and_measure(learner) for _ in range(5)] == [2, 4, 8, 8, 8]


def test_each_wait_runs_from_the_last_refusal():
    learner = bare_learner()
    st = learner.state
    refuse_and_measure(learner)          # first refusal: 2
    st.sequences_total += 50             # a long quiet period, the candidate was not retried
    learner.record_refusal(CAND, st.validated, 0.0, "degradation")
    # second refusal: 4 from this refusal, not from the first one
    st.sequences_total += 3
    assert CAND.key() in learner.blocked_candidates(st.validated)
    st.sequences_total += 1
    assert CAND.key() not in learner.blocked_candidates(st.validated)


def test_expiry_is_not_a_refusal_for_degradation():
    learner = bare_learner()
    assert refuse_and_measure(learner) == 2
    # an expiry without sufficient proof imposes the base wait, does not escalate and keeps
    # the escalation of the real refusals
    assert refuse_and_measure(learner, kind="expiry") == 2
    h = learner.state.refusal_history[f"{CAND.key()}|{learner.state.validated.key()}"]
    assert h["degradations"] == 1 and h["expiries"] == 1
    # the next refusal for degradation is the second one: 4
    assert refuse_and_measure(learner) == 4


def test_expiry_keeps_the_escalation_of_real_refusals():
    learner = bare_learner()
    assert refuse_and_measure(learner) == 2
    assert refuse_and_measure(learner) == 4
    # an expiry after the second refusal: base wait of 2 from the expiry ...
    assert refuse_and_measure(learner, kind="expiry") == 2
    # ... and the escalation is not reset: the third refusal for degradation waits 8
    assert refuse_and_measure(learner) == 8


def test_waits_are_counted_per_validated_set():
    learner = bare_learner()
    other = Multipliers(k_time=1.1)
    refuse_and_measure(learner)
    refuse_and_measure(learner)
    # the same candidate against another validated set starts at 2
    assert refuse_and_measure(learner, validated=other) == 2
    assert refuse_and_measure(learner) == 8


def test_history_survives_restart_and_buffer_expiry():
    learner = bare_learner()
    for _ in range(2):
        refuse_and_measure(learner)
    learner.record_refusal(CAND, learner.state.validated, 0.0, "degradation")  # third: 8
    learner.state.sequences_total += 3
    restored = bare_learner()
    restored.state = LearningState.from_dict(learner.state.to_dict())
    # the buffer is empty after the restart: the wait does not fall back to 2
    restored.note_sequences(30 * 86400.0)
    st = restored.state
    assert CAND.key() in restored.blocked_candidates(st.validated)
    st.sequences_total += 4
    assert CAND.key() in restored.blocked_candidates(st.validated)
    st.sequences_total += 1
    assert CAND.key() not in restored.blocked_candidates(st.validated)


def test_manager_counts_retries_refusals_and_returns():
    clock = [T0]
    algo = make_algorithm(clock)
    m = algo.manager
    st = m.state
    prop = {"mult": CAND, "x": None, "last_ts": None, "score_before": 0.1, "score_after": 0.05}
    m.activate(prop, T0, {})
    m.rollback(T0 + 3600, "prévisions dégradées")
    assert st.counters["refused"] == 1 and st.counters["rolled_back"] == 1 and st.counters["retries"] == 0
    st.sequences_total += 2
    m.activate(prop, T0 + 7200, {})
    assert st.counters["retries"] == 1
    m.rollback(T0 + 9000, "validation impossible après sept jours", kind="expiry")
    assert st.counters["refused"] == 1 and st.counters["rolled_back"] == 2
    h = st.refusal_history[f"{CAND.key()}|{st.validated.key()}"]
    assert h == {**h, "degradations": 1, "expiries": 1, "retries": 1}
    texts = [e["text"] for e in m.events if e["kind"] == "rolled_back"]
    assert "refus n° 1 de ce candidat, réessai après 2 nouvelles séquences" in texts[0]
    assert "refus n°" not in texts[1]
    assert any("(réessai)" in e["text"] for e in m.events if e["kind"] == "activated")
    assert [r[3] for r in st.refusals] == ["degradation", "expiry"]
    diag = m.diagnostics()
    assert diag["refusals_waiting"] and diag["refusals_waiting"][0]["remaining_sequences"] == 2


def test_ha_stop_gap_is_excluded_from_learning_and_forecast_validation():
    """The last command propagates the thermal state over an HA stop as an assumption only:
    the gap is excluded from the learning buffer and no forecast is validated across it."""
    clock = [T0]
    algo = make_algorithm(clock)

    def step(air):
        algo.last_measurement_ts = clock[0]
        on = algo.calculate(19.5, air, 5, hvac_mode="heat")
        algo.trace.record(clock[0], on, 1800)

    step(19.3)
    clock[0] += 1800
    step(19.35)
    pending_4h = [p for p in algo.manager.book.pending if p[6] == 4 * 3600]
    assert pending_4h  # forecasts frozen before the stop, 4 h due after the restart
    clock[0] += 600
    saved = algo.save_state()
    stop = clock[0]
    clock[0] += 2 * 3600
    resumed = make_algorithm(clock)
    assert resumed.load_state(saved)  # thermal state kept (< 24 h)
    m = resumed.manager
    buf = m.learner.buffer
    assert buf.excluded(stop, clock[0]) and not buf.known_window(stop - 60, clock[0] + 60)
    algo = resumed
    end = T0 + 5 * 3600
    while clock[0] < end:
        clock[0] += 600
        step(19.4)
    st4 = m.book.stats.get("4h", {})
    # never evaluated: cancelled (command changed after the restart) or not evaluable (window
    # across the excluded gap), never counted as a validated forecast
    assert st4.get("n", 0) == 0
    assert st4.get("unevaluable", 0) + st4.get("cancelled", 0) >= len(pending_4h)
    assert not m.pairs.n.get("4h")
