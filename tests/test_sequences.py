"""Stable informative sequences.

A restitution is qualified on its observed prefix (admissible pulse, minimum observed idle,
minimum number of readings, admissible spacing, peak passed). A sensor gap after that prefix
no longer withdraws it from the buffer count; normal expiry and explicit invalidations keep
their effect; the monotone total never counts a sequence twice. The live episode tracker
applies the same rule.
"""
from floorpredict.adaptive import ModelManager
from floorpredict.controller import ControllerConfig, PredictiveCutController
from floorpredict.learning import LearningBuffer, LearningConfig, Learner, restitution_status
from floorpredict.model import FloorModelParams

P = FloorModelParams.default_for_power(880.0)
CFG = LearningConfig()
T0 = 2_000_000.0
CUT = T0 + 3600.0


def _buffer_with_pulse(idle_h=6.0, relight_at=None):
    b = LearningBuffer(CFG.buffer_s)
    segs = [(T0, CUT, 1.0, True)]
    end = CUT + idle_h * 3600.0
    if relight_at is None:
        segs.append((CUT, end, 0.0, True))
    else:
        segs += [(CUT, relight_at, 0.0, True), (relight_at, relight_at + 3600.0, 1.0, True)]
    b.add_segments(segs)
    return b


def _obs(b, offsets_min, values):
    for m, v in zip(offsets_min, values):
        b.add_obs(CUT + m * 60.0, v)


def _restitutions(b):
    return [s for s in b.informative_sequences(CFG) if s[2] == "restitution"]


def test_gap_after_qualification_keeps_the_sequence():
    # the case seen: qualified after 2 h of observed idle, then a 60 min gap at +3 h
    lr = Learner(P, CFG)
    b = lr.buffer
    b.add_segments([(T0, CUT, 1.0, True), (CUT, CUT + 6 * 3600, 0.0, True)])
    _obs(b, [0, 30, 60, 90, 120], [19.0, 19.1, 19.2, 19.15, 19.1])
    lr.note_sequences(CUT + 2 * 3600)
    assert (lr.state.sequences_seen, lr.state.sequences_total) == (1, 1)
    b.add_obs(CUT + 3 * 3600, 19.0)
    lr.note_sequences(CUT + 3 * 3600)
    assert (lr.state.sequences_seen, lr.state.sequences_total) == (1, 1)
    # still counted once at the following ticks
    b.add_obs(CUT + 3.5 * 3600, 18.95)
    lr.note_sequences(CUT + 4 * 3600)
    assert (lr.state.sequences_seen, lr.state.sequences_total) == (1, 1)


def test_gap_before_qualification_disqualifies():
    b = _buffer_with_pulse()
    # 30 min, then a 60 min gap before the peak has been passed
    _obs(b, [0, 30, 90, 120, 150], [19.0, 19.1, 19.25, 19.2, 19.1])
    assert _restitutions(b) == []
    status, _ = restitution_status(CUT, [(CUT + m * 60, v) for m, v in zip([0, 30, 90], [19.0, 19.1, 19.25])], CFG)
    assert status == "broken"


def test_late_peak_qualifies_when_observed():
    b = _buffer_with_pulse()
    # the air still rises for 2 h 30, then falls: qualified at the first reading below the max
    mins = [0, 30, 60, 90, 120, 150, 180]
    _obs(b, mins, [19.0, 19.1, 19.2, 19.3, 19.35, 19.4, 19.38])
    assert len(_restitutions(b)) == 1
    status, t_q = restitution_status(CUT, [(CUT + m * 60, v) for m, v in zip(mins, [19.0, 19.1, 19.2, 19.3, 19.35, 19.4, 19.38])], CFG)
    assert status == "qualified" and t_q == CUT + 180 * 60


def test_relight_before_the_minimum_idle_is_not_a_restitution():
    b = _buffer_with_pulse(relight_at=CUT + 40 * 60)
    _obs(b, [0, 15, 30], [19.0, 19.1, 19.05])
    assert _restitutions(b) == []


def test_relight_before_the_peak_is_passed_is_not_a_restitution():
    b = _buffer_with_pulse(relight_at=CUT + 100 * 60)
    _obs(b, [0, 30, 60, 90, 120, 150], [19.0, 19.1, 19.2, 19.3, 19.2, 19.1])
    # the readings after the relight are not part of the idle
    assert _restitutions(b) == []


def test_exclusion_in_the_prefix_invalidates_after_it_does_not():
    b = _buffer_with_pulse()
    _obs(b, [0, 30, 60, 90, 120, 150, 180], [19.0, 19.1, 19.2, 19.15, 19.1, 19.0, 18.9])
    assert len(_restitutions(b)) == 1
    b2 = _buffer_with_pulse()
    _obs(b2, [0, 30, 60, 90, 120, 150, 180], [19.0, 19.1, 19.2, 19.15, 19.1, 19.0, 18.9])
    b2.exclude(CUT + 150 * 60, CUT + 200 * 60, "off")        # after the qualifying prefix
    assert len(_restitutions(b2)) == 1
    b3 = _buffer_with_pulse()
    _obs(b3, [0, 30, 60, 90, 120, 150, 180], [19.0, 19.1, 19.2, 19.15, 19.1, 19.0, 18.9])
    b3.exclude(CUT + 40 * 60, CUT + 50 * 60, "shedding")    # inside: explicit invalidation
    assert _restitutions(b3) == []


def test_expiry_lowers_the_buffer_count_not_the_total():
    lr = Learner(P, CFG)
    b = lr.buffer
    b.add_segments([(T0, CUT, 1.0, True), (CUT, CUT + 6 * 3600, 0.0, True)])
    _obs(b, [0, 30, 60, 90, 120], [19.0, 19.1, 19.2, 19.15, 19.1])
    lr.note_sequences(CUT + 2 * 3600)
    assert (lr.state.sequences_seen, lr.state.sequences_total) == (1, 1)
    later = T0 + CFG.buffer_s + 4 * 3600
    b.add_obs(later, 19.0)
    b.prune(later)
    lr.note_sequences(later)
    assert (lr.state.sequences_seen, lr.state.sequences_total) == (0, 1)


def test_restart_does_not_count_twice():
    lr = Learner(P, CFG)
    b = lr.buffer
    b.add_segments([(T0, CUT, 1.0, True), (CUT, CUT + 6 * 3600, 0.0, True)])
    _obs(b, [0, 30, 60, 90, 120], [19.0, 19.1, 19.2, 19.15, 19.1])
    lr.note_sequences(CUT + 2 * 3600)
    saved_state, saved_buf = lr.state.to_dict(), b.to_dict()
    lr2 = Learner(P, CFG)
    from floorpredict.learning import LearningState
    lr2.state = LearningState.from_dict(saved_state)
    lr2.buffer.load(saved_buf)
    lr2.buffer.add_obs(CUT + 3 * 3600, 19.0)           # gap after the prefix, after the restart
    lr2.note_sequences(CUT + 3 * 3600)
    assert (lr2.state.sequences_seen, lr2.state.sequences_total) == (1, 1)


def test_three_sequences_in_buffer_still_required_and_refusal_wait_uses_new_ones():
    lr = Learner(P, CFG)
    b = lr.buffer
    t = T0
    for _ in range(3):
        cut = t + 3600.0
        b.add_segments([(t, cut, 1.0, True), (cut, cut + 4 * 3600, 0.0, True)])
        for m, v in zip([0, 30, 60, 90, 120], [19.0, 19.1, 19.2, 19.15, 19.1]):
            b.add_obs(cut + m * 60, v)
        b.add_obs(cut + 4 * 3600 - 60, 18.9)            # a long silence after the prefix
        t = cut + 4 * 3600
    lr.note_sequences(t)
    assert lr.state.sequences_seen == 3 and lr.state.sequences_total == 3
    ok, _ = lr.can_propose(t)
    assert ok
    # a refusal waits for new sequences counted by the total, not by the buffer
    from floorpredict.learning import Multipliers
    h = lr.record_refusal(Multipliers(k_gain=1.1), Multipliers(), t, "degradation")
    assert lr.remaining_wait(h) == 2


def _manager():
    c = PredictiveCutController(P, ControllerConfig(cycle_s=1800.0, min_on_s=1800.0))
    return ModelManager(P, CFG, c), c


def _live_episode(values, offsets_min):
    """Live tracker: a 1 h pulse then an idle observed at the given offsets after the cut."""
    m, c = _manager()
    ctx = {"setpoint": 19.0, "hvac_heat": True, "shedding": False, "stale": False, "has_outdoor": True}
    c.observer.reset(19.0, T0)
    c.state.heating = True
    m.after_decision(T0, 1.0, "relight", 8.0, 19.0, [], ctx)
    m.learner.buffer.add_segments([(T0, CUT, 1.0, True)])
    c.state.heating = False
    c.state.last_off_ts = CUT
    m.after_decision(CUT, 0.0, "cut_peak", 8.0, 19.0, [(T0, CUT, 1.0, True)], ctx)
    m.learner.buffer.add_segments([(CUT, CUT + 6 * 3600, 0.0, True)])
    for mins, v in zip(offsets_min, values):
        m._track_episode(CUT + mins * 60, {**ctx, "t_air": v})
    return m


def test_live_tracker_shares_the_prefix_rule():
    # qualified at +120 min, then a gap: counted once
    m = _live_episode([19.0, 19.1, 19.2, 19.15, 19.1, 19.0], [0, 30, 60, 90, 120, 200])
    assert m.ep["idle_done"] and m.service.current.episodes == 1
    # gap before the qualification: never counted, even if the readings resume
    m = _live_episode([19.0, 19.1, 19.25, 19.2, 19.1, 19.0], [0, 30, 90, 120, 150, 180])
    assert not m.ep["idle_done"] and m.ep["idle_broken"] and m.service.current.episodes == 0
    # late peak: counted when it is passed
    m = _live_episode([19.0, 19.1, 19.2, 19.3, 19.35, 19.4, 19.38], [0, 30, 60, 90, 120, 150, 180])
    assert m.ep["idle_done"] and m.service.current.episodes == 1


def test_live_episode_counts_for_the_validation_of_a_provisional_candidate():
    from floorpredict.learning import Multipliers
    m, c = _manager()
    m.state.provisional = Multipliers(k_gain=1.1)
    ctx = {"setpoint": 19.0, "hvac_heat": True, "shedding": False, "stale": False, "has_outdoor": True}
    c.observer.reset(19.0, T0)
    m.ep.update(cut_ts=CUT, pulse_len_s=3600.0)
    m.learner.buffer.add_segments([(T0, CUT, 1.0, True), (CUT, CUT + 6 * 3600, 0.0, True)])
    for mins, v in zip([0, 30, 60, 90, 120, 240], [19.0, 19.1, 19.2, 19.15, 19.1, 19.0]):
        m._track_episode(CUT + mins * 60, {**ctx, "t_air": v})
    assert m.state.episodes_since_activation == 1
