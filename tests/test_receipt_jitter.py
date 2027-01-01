"""0.4.2: receipts a few milliseconds late must not make the learning windows unknown.

Every scheduler receipt arrived 1 to 55 ms after the end of the
previous cycle; the trace marked these slivers unknown and the buffer rejected every window crossing
a cycle end: no forecast evaluated, no sequence, no episode, no service reference in 18 h.
Rule: join two successive receipts of a scheduler that stayed
active when the gap is at most 1 s, with the terminal state of the previous cycle (on for 100 %,
off otherwise); every other gap stays unknown; repair the slivers already stored in the buffer.
"""
import json
import os
import sys

from floorpredict.learning import LearningBuffer, LearningConfig
from floorpredict import power_trace
from floorpredict.power_trace import AppliedPowerTrace

RECEIPT_BRIDGE_S = getattr(power_trace, "RECEIPT_BRIDGE_S", None)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "receipt_jitter_buffer.json")
T0 = 1_800_000_000.0
C = 1800.0


def unknown(segs):
    return [(round(a - T0, 3), round(b - a, 4)) for a, b, _u, k in segs if not k]


# -- trace -------------------------------------------------------------------------------------


def test_late_receipt_is_joined_with_the_terminal_state():
    tr = AppliedPowerTrace()
    tr.record(T0, 1.0, C)
    tr.record(T0 + C + 0.003, 1.0, C)          # full power, 3 ms late: relay stayed on
    tr.record(T0 + 2 * C + 0.0545, 0.4, C)     # 54.5 ms late
    tr.record(T0 + 3 * C + 0.0545 + 0.002, 0.0, C)  # after a partial cycle: relay was off
    segs = tr.segments(T0, T0 + 3.5 * C)
    assert unknown(segs) == []
    by = {round(a - T0, 4): u for a, _b, u, _k in segs}
    assert by[0.0] == 1.0                        # the two full cycles and the join merged, on
    assert tr.mean(T0, T0 + 2 * C) == 1.0
    on_end = T0 + 2 * C + 0.0545 + 0.4 * C
    off = [(a, b) for a, b, u, k in segs if u == 0.0 and a >= on_end - 1e-6]
    assert off and abs(off[0][0] - on_end) < 1e-6   # partial cycle: off from its on-time, join included


def test_overlapping_receipt_keeps_order_and_leaves_no_gap():
    tr = AppliedPowerTrace()
    tr.record(T0, 0.0, C)
    tr.record(T0 + C - 0.032, 1.0, C)            # 32 ms before the end of the previous cycle
    segs = tr.segments(T0, T0 + 1.5 * C)
    assert unknown(segs) == []
    assert all(b >= a for a, b, _u, _k in segs) and all(s1[1] <= s2[0] + 1e-9 for s1, s2 in zip(segs, segs[1:]))


def test_longer_gaps_and_other_records_stay_unknown():
    tr = AppliedPowerTrace()
    tr.record(T0, 1.0, C)
    tr.record(T0 + C + 2.0, 1.0, C)              # 2 s: beyond the join
    assert unknown(tr.segments(T0, T0 + 1.5 * C)) == [(C, 2.0)]
    tr2 = AppliedPowerTrace()
    tr2.record(T0, 1.0, C)
    tr2.record(T0 + C + 0.003, 0.0)              # not a scheduler receipt (OFF, override)
    assert unknown(tr2.segments(T0, T0 + 1.5 * C)) == [(C, 0.003)]
    tr3 = AppliedPowerTrace()
    tr3.record(T0, 1.0, C)                       # no receipt yet: the end of the trace stays unknown
    assert unknown(tr3.segments(T0, T0 + C + 0.5)) == [(C, 0.5)]
    assert RECEIPT_BRIDGE_S == 1.0


# -- buffer ------------------------------------------------------------------------------------


def test_buffer_repairs_a_sliver_once_a_known_piece_follows():
    """The decision is taken a few ms before the receipt: the buffer receives the unknown sliver
    first, then the known continuation; it repairs it with the terminal state."""
    buf = LearningBuffer()
    buf.add_segments([(T0, T0 + C, 1.0, True), (T0 + C, T0 + C + 0.002, 1.0, False)])
    assert unknown(buf.segs) == [(C, 0.002)]     # not repaired while nothing follows
    buf.add_segments([(T0 + C + 0.002, T0 + C + 0.004, 1.0, True), (T0 + C + 0.004, T0 + 2 * C, 1.0, True)])
    assert unknown(buf.segs) == [] and len(buf.segs) == 1 and buf.known_window(T0 + 600, T0 + 2 * C - 600)


def test_buffer_terminal_state_after_a_partial_cycle_and_true_gaps():
    buf = LearningBuffer()
    buf.add_segments([(T0, T0 + 600, 1.0, True), (T0 + 600, T0 + C, 0.0, True),
                      (T0 + C, T0 + C + 0.01, 0.4, False), (T0 + C + 0.01, T0 + 2 * C, 0.0, True)])
    assert unknown(buf.segs) == [] and buf.segs[-1][2] == 0.0
    buf.add_segments([(T0 + 2 * C, T0 + 2 * C + 5.0, 0.0, False), (T0 + 2 * C + 5.0, T0 + 3 * C, 0.0, True)])
    assert unknown(buf.segs) == [(2 * C, 5.0)]   # 5 s: a true gap, kept unknown


def test_real_buffer_is_repaired_at_load():
    """Regression on the state saved in use (replay of stored data, not a closed-loop proof)."""
    d = json.load(open(FIXTURE))
    raw = d["buffer"]
    assert sum(1 for s in raw["segs"] if not s[3]) == 31
    buf = LearningBuffer()
    buf.load(raw)
    assert [s for s in buf.segs if not s[3]] == []
    on = [(round(a), round(b)) for a, b, u, k in buf.segs if u > 0.5]
    assert len(on) == 2 and all(b - a >= 7200 for a, b in on)   # the two pulses of the night, 2 h each
    obs = [o[0] for o in buf.obs]
    assert sum(1 for t in obs if buf.known_window(t - 3600, t)) == 34
    seqs = buf.informative_sequences(LearningConfig())
    assert [k for _a, _b, k in seqs] == ["restitution"]
    # the trace saved with it is joined too
    tr = AppliedPowerTrace()
    tr.load(d["trace"])
    assert unknown(tr.segments(obs[0], obs[-1])) == []
