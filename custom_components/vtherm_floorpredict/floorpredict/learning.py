"""Embedded learning: three bounded multipliers on a declared prior model.

What is learned: k_gain on the effective power, k_time on
the three capacities, k_rest on the slab->air conductance; bounds [0.5, 2]. The values proposed lie on a logarithmic
grid anchored on 1.0, 1.1 ** n:
a step up is +10 %, the reciprocal step down about -9.09 % (not a symmetric +-10 %), so that
every move can be undone exactly and the prior 1.0 is reachable by a finite walk. A value off
the grid (a set validated before 0.4.6, e.g. 0.90) is kept exactly until a new proposal is
validated; its neighbours are the grid points just below and just above it. A proposal is made from a causal replay
of a 7-day
buffer of timestamped observations and applied-power segments: the current set
and its six axial neighbours are scored with the same forecast errors the
controller uses (1, 2 and 4 h ahead from each 30 min slot, matched to real
observations within 15 min). The replay uses the realised commands as scenario
(conditional identification); it proposes, it does not validate. Validation is
done later, on the future, by the paired comparison of the candidate and the
last validated set run side by side (see adaptive.py).

Equivalent model, not physics: the multipliers compensate indistinctly losses,
neighbours, the assumed outdoor temperature and the real power.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
import math
import time

import bisect

from .forecasts import HORIZONS_S, horizon_key
from .model import IDX_AIR, PRIOR_VERSION, DiscreteModel, FloorModelParams
from .observer import StateObserver
from .power_trace import RECEIPT_BRIDGE_S
from .texts import num, rel, tr

PRIOR_SOURCE = f"prior:{PRIOR_VERSION}"
# grid of the multipliers: canonical values round(ratio ** n, GRID_DIGITS)
GRID_DIGITS = 6
GRID_VERSION = 2


def grid_value(n: int, ratio: float) -> float:
    """Canonical grid point ratio ** n (computed from the integer index, never by repeated
    multiplication: no accumulated floating drift)."""
    return 1.0 if n == 0 else round(ratio ** n, GRID_DIGITS)


def grid_index(v: float, ratio: float) -> int | None:
    """Index of ``v`` on the grid, None when ``v`` is not a grid point."""
    if not v > 0:
        return None
    n = round(math.log(v) / math.log(ratio))
    return n if abs(grid_value(n, ratio) - v) <= 10.0 ** -GRID_DIGITS else None


def grid_neighbours(v: float, ratio: float, lo: float, hi: float) -> list[float]:
    """Adjacent grid points of ``v`` within [lo, hi]: n - 1 and n + 1 for a grid point, the
    points just below and just above for a value off the grid."""
    n = grid_index(v, ratio)
    if n is not None:
        idx = [n - 1, n + 1]
    else:
        f = math.floor(math.log(v) / math.log(ratio))
        idx = [f, f + 1]
    return [g for g in (grid_value(k, ratio) for k in idx) if lo - 1e-9 <= g <= hi + 1e-9 and abs(g - v) > 1e-12]


@dataclass(frozen=True)
class Multipliers:
    k_gain: float = 1.0
    k_time: float = 1.0
    k_rest: float = 1.0

    NAMES = ("k_gain", "k_time", "k_rest")

    def apply(self, prior: FloorModelParams) -> FloorModelParams:
        return FloorModelParams(
            C_s=prior.C_s * self.k_time,
            C_a=prior.C_a * self.k_time,
            C_w=prior.C_w * self.k_time,
            G_sa=prior.G_sa * self.k_rest,
            G_aw=prior.G_aw,
            G_ae=prior.G_ae,
            G_we=prior.G_we,
            power_w=prior.power_w * self.k_gain,
        )

    def to_dict(self) -> dict:
        return {"k_gain": self.k_gain, "k_time": self.k_time, "k_rest": self.k_rest}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Multipliers":
        if not d:
            return cls()
        return cls(**{n: float(d.get(n, 1.0)) for n in cls.NAMES})

    def key(self) -> str:
        return f"{self.k_gain:.4f}/{self.k_time:.4f}/{self.k_rest:.4f}"

    def is_prior(self) -> bool:
        return all(abs(getattr(self, n) - 1.0) < 1e-9 for n in self.NAMES)

    def neighbours(self, step: float, lo: float, hi: float) -> list["Multipliers"]:
        """Axial neighbours on the logarithmic grid of ratio 1 + ``step``: for each
        multiplier the adjacent grid point below, then above, within [lo, hi]; the other two
        multipliers are kept exactly."""
        out = []
        ratio = 1.0 + step
        for n in self.NAMES:
            for v in grid_neighbours(getattr(self, n), ratio, lo, hi):
                out.append(Multipliers(**{**self.to_dict(), n: v}))
        return out

    def off_grid(self, step: float) -> list[str]:
        """Names of the multipliers that are not grid points (values kept from before 0.4.6)."""
        return [n for n in self.NAMES if grid_index(getattr(self, n), 1.0 + step) is None]


@dataclass(frozen=True)
class LearningConfig:
    enabled: bool = True
    bound_lo: float = 0.5
    bound_hi: float = 2.0
    # grid ratio 1 + step: up +10 %, down 1/1.1 (about -9.09 %), see grid_neighbours
    step: float = 0.10
    buffer_s: float = 7 * 86400.0
    warmup_s: float = 86400.0            # start of the buffer excluded from the score
    slot_s: float = 1800.0
    tolerance_s: float = 900.0
    horizons_s: tuple = HORIZONS_S
    weights: tuple = (1.0, 1.0, 1.0)
    min_sequences: int = 3               # informative sequences needed to propose
    improve_rel: float = 0.10
    improve_abs_c: float = 0.01
    proposal_interval_s: float = 86400.0
    validation_min_pairs: tuple = (6, 6, 3)
    validation_min_episodes: int = 3
    validation_tol_c: float = 0.02          # guard: no horizon may degrade by more than this
    # proof of improvement: at this horizon the paired MAE of the candidate must be below the
    # reference's by at least this much;
    # an equality never validates, the candidate stays provisional until the expiry
    validation_improve_horizon_s: float = 7200.0
    validation_improve_c: float = -0.01
    validation_expire_s: float = 7 * 86400.0
    # retry of a refused candidate against the same validated set: the n-th refusal for degradation imposes min(base
    # * 2^(n-1), cap)
    # new informative sequences since that refusal (2, 4, 8, 8...); an expiry for lack of
    # proof is not a refusal for degradation: it imposes the base wait, without escalation
    refusal_new_sequences: int = 2
    refusal_wait_cap: int = 8
    # informative sequence: pulse >= one cycle fully covered, then an observed idle of at
    # least seq_idle_s with >= seq_idle_min_obs observations at most 45 min apart in which
    # the maximum has been passed (one reading below it afterwards), judged on the first
    # observed prefix that meets it (a later sensor gap keeps it); or a warm-up >= 2 h
    # with >= 8 observations. Short cycles (an optimistic prior relights every 1-2 h) are
    # informative too: the length of the idle is not what carries the information.
    seq_idle_s: float = 3600.0
    seq_idle_min_obs: int = 3
    min_pulse_s: float = 1800.0          # a restitution counts after a pulse of at least one cycle
    # a horizon whose paired minimum is still not met after this many episodes is declared
    # not evaluable in the current regime (e.g. 4 h when the room cycles every 2 h)
    validation_skip_horizon_episodes: int = 6
    seq_obs_gap_s: float = 45 * 60.0
    seq_warmup_s: float = 2 * 3600.0
    seq_warmup_min_obs: int = 8
    max_step_s: float = 1800.0


# --- buffer -------------------------------------------------------------------------


class LearningBuffer:
    """Seven days of timestamped observations, applied-power segments (known or not),
    outdoor temperature, setpoint and exclusion flags."""

    def __init__(self, keep_s: float = 7 * 86400.0) -> None:
        self.keep_s = keep_s
        self.obs: list[list[float]] = []        # [ts, t_air]
        self.ext: list[list[float]] = []        # [ts, t_ext]
        self.sp: list[list[float]] = []         # [ts, setpoint]
        self.segs: list[list] = []              # [a, b, u, known]
        self.excl: list[list] = []              # [a, b, kind]  (shedding, fallback, stale, off)
        self.seg_until: float | None = None

    # feeding
    def add_obs(self, ts: float, t_air: float) -> None:
        if self.obs and ts <= self.obs[-1][0]:
            return
        self.obs.append([float(ts), float(t_air)])

    def add_ext(self, ts: float, t_ext: float) -> None:
        if self.ext and abs(self.ext[-1][1] - t_ext) < 1e-9:
            return
        self.ext.append([float(ts), float(t_ext)])

    def add_setpoint(self, ts: float, sp: float) -> None:
        if self.sp and abs(self.sp[-1][1] - sp) < 1e-9:
            return
        self.sp.append([float(ts), float(sp)])

    def add_segments(self, segs: list) -> None:
        for a, b, u, known in segs:
            if self.seg_until is not None and b <= self.seg_until:
                continue
            a = max(a, self.seg_until) if self.seg_until is not None else a
            if b <= a:
                continue
            if self.segs and abs(self.segs[-1][2] - u) < 1e-9 and self.segs[-1][3] == bool(known) and abs(self.segs[-1][1] - a) < 1e-6:
                self.segs[-1][1] = b
            else:
                self.segs.append([a, b, float(u), bool(known)])
            self.seg_until = b
        self._join_slivers(max(0, len(self.segs) - len(segs) - 3))

    def _join_slivers(self, start: int = 0) -> None:
        """An unknown piece of at most ``RECEIPT_BRIDGE_S`` between two contiguous known pieces
        becomes known with the terminal state of the previous piece. In the plugin such a
        piece only arises at the end of a scheduler cycle: the decision is taken a few
        milliseconds before the next receipt, so the buffer received the sliver before the trace
        could join it. Longer gaps, and a sliver not yet followed by a known piece, stay unknown."""
        segs = self.segs
        i = max(1, start)
        while i < len(segs) - 1:
            prev, cur, nxt = segs[i - 1], segs[i], segs[i + 1]
            if (not cur[3] and prev[3] and nxt[3] and 0.0 < cur[1] - cur[0] <= RECEIPT_BRIDGE_S
                    and abs(prev[1] - cur[0]) < 1e-6 and abs(cur[1] - nxt[0]) < 1e-6):
                # the sliver takes the previous value: it extends the previous piece
                prev[1] = cur[1]
                del segs[i]
                if abs(nxt[2] - prev[2]) < 1e-9:
                    prev[1] = nxt[1]
                    del segs[i]
                continue
            i += 1

    def exclude(self, a: float, b: float, kind: str) -> None:
        if b <= a:
            return
        if self.excl and self.excl[-1][2] == kind and abs(self.excl[-1][1] - a) < 1e-6:
            self.excl[-1][1] = b
        else:
            self.excl.append([a, b, kind])

    def prune(self, now: float) -> None:
        cutoff = now - self.keep_s
        self.obs = [o for o in self.obs if o[0] >= cutoff]
        self.segs = [s for s in self.segs if s[1] >= cutoff]
        self.excl = [e for e in self.excl if e[1] >= cutoff]
        # keep the last value before the cutoff for held series
        for name in ("ext", "sp"):
            ser = getattr(self, name)
            idx = [i for i, v in enumerate(ser) if v[0] < cutoff]
            if len(idx) > 1:
                setattr(self, name, ser[idx[-1]:])

    # queries
    def span_s(self) -> float:
        return 0.0 if len(self.obs) < 2 else self.obs[-1][0] - self.obs[0][0]

    def ext_at(self, ts: float) -> float | None:
        val = None
        for t, v in self.ext:
            if t <= ts:
                val = v
            else:
                break
        return val if val is not None else (self.ext[0][1] if self.ext else None)

    def excluded(self, a: float, b: float) -> bool:
        return any(e[0] < b and e[1] > a for e in self.excl)

    def known_window(self, a: float, b: float) -> bool:
        """True when [a, b] is fully covered by known segments and free of exclusions."""
        return b > a and not self.unknown_in(a, b) and not self.excluded(a, b)

    def copy(self) -> "LearningBuffer":
        """Immutable-enough snapshot for a computation off the event loop."""
        c = LearningBuffer(self.keep_s)
        c.obs = [list(o) for o in self.obs]
        c.ext = [list(e) for e in self.ext]
        c.sp = [list(v) for v in self.sp]
        c.segs = [list(g) for g in self.segs]
        c.excl = [list(e) for e in self.excl]
        c.seg_until = self.seg_until
        return c

    def mean_known(self, a: float, b: float) -> float | None:
        """Time-weighted mean of the known applied power over [a, b]; None if not fully covered."""
        total = covered = 0.0
        for s in self.segs:
            lo, hi = max(a, s[0]), min(b, s[1])
            if hi > lo:
                if not s[3]:
                    return None
                total += s[2] * (hi - lo)
                covered += hi - lo
        if covered < (b - a) - 60.0:
            return None
        return total / covered if covered > 0 else None

    def continuously_known(self, a: float, b: float, gap_tol_s: float) -> bool:
        """True when [a, b] is covered without interruption by known segments: no unknown
        segment, and no interval without any segment longer than ``gap_tol_s`` (at the start,
        inside or at the end). Stricter than ``known_window`` (60 s of missing coverage)."""
        if b <= a:
            return False
        t = a
        for s in sorted(self.segs, key=lambda g: g[0]):
            lo, hi = max(a, s[0]), min(b, s[1])
            if hi <= lo:
                continue
            if lo - t > gap_tol_s or not s[3]:
                return False
            t = max(t, hi)
            if t >= b:
                break
        return b - t <= gap_tol_s

    def on_seconds_known(self, a: float, b: float) -> float:
        """Full-power-equivalent seconds of the known applied power over [a, b] (sum of
        u x duration of the known segments)."""
        total = 0.0
        for s in self.segs:
            lo, hi = max(a, s[0]), min(b, s[1])
            if hi > lo and s[3]:
                total += s[2] * (hi - lo)
        return total

    def unknown_in(self, a: float, b: float) -> bool:
        covered = 0.0
        for s in self.segs:
            lo, hi = max(a, s[0]), min(b, s[1])
            if hi > lo:
                if not s[3]:
                    return True
                covered += hi - lo
        return covered < (b - a) - 60.0

    def informative_sequences(self, cfg: LearningConfig) -> list[tuple[float, float, str]]:
        """Pulses followed by a long observed idle, and long observed warm-ups."""
        out: list[tuple[float, float, str]] = []
        pulses = [(s[0], s[1]) for s in self.segs if s[2] > 0.5 and s[3]]
        if not pulses:
            return out
        # merge contiguous pulses
        merged: list[list[float]] = []
        for a, b in pulses:
            if merged and a - merged[-1][1] <= 60.0:
                merged[-1][1] = b
            else:
                merged.append([a, b])
        obs_ts = [o[0] for o in self.obs]
        for i, (a, b) in enumerate(merged):
            nxt = merged[i + 1][0] if i + 1 < len(merged) else None
            # warm-up: long pulse fully observed
            if b - a >= cfg.seq_warmup_s and not self.unknown_in(a, b) and not self.excluded(a, b):
                n = sum(1 for t in obs_ts if a <= t <= b)
                if n >= cfg.seq_warmup_min_obs:
                    out.append((a, b, "warm-up"))
            # restitution: idle after a pulse of at least one cycle
            if b - a < cfg.min_pulse_s:
                continue
            idle_end = b + cfg.seq_idle_s
            if nxt is not None and nxt < idle_end:
                continue
            idle_stop = min(nxt, b + SEQ_IDLE_MAX_S) if nxt is not None else b + SEQ_IDLE_MAX_S
            idle_obs = [(t, v) for t, v in self.obs if b <= t <= idle_stop]
            status, t_q = restitution_status(b, idle_obs, cfg)
            if status != "qualified":
                continue
            # the justifying data (pulse and observed prefix) must be known and not excluded;
            # what comes after the prefix does not matter
            if self.unknown_in(a, t_q) or self.excluded(a, t_q):
                continue
            out.append((a, idle_end, "restitution"))
        return out

    def to_dict(self) -> dict:
        return {"obs": self.obs, "ext": self.ext, "sp": self.sp, "segs": self.segs, "excl": self.excl, "seg_until": self.seg_until}

    def load(self, d: dict | None) -> None:
        self.obs, self.ext, self.sp, self.segs, self.excl, self.seg_until = [], [], [], [], [], None
        if not d:
            return
        try:
            self.obs = [[float(a), float(b)] for a, b in d.get("obs", [])]
            self.ext = [[float(a), float(b)] for a, b in d.get("ext", [])]
            self.sp = [[float(a), float(b)] for a, b in d.get("sp", [])]
            self.segs = [[float(a), float(b), float(u), bool(k)] for a, b, u, k in d.get("segs", [])]
            self.excl = [[float(a), float(b), str(k)] for a, b, k in d.get("excl", [])]
            self.seg_until = d.get("seg_until")
        except (TypeError, ValueError):
            self.obs, self.ext, self.sp, self.segs, self.excl, self.seg_until = [], [], [], [], [], None
            return
        # states saved before 0.4.2 keep the slivers of the receipt jitter: repair them once
        self._join_slivers(0)


# the observed idle that may qualify a restitution is bounded to this after the cut
SEQ_IDLE_MAX_S = 6 * 3600.0


def restitution_status(cut_ts: float, idle_obs: list, cfg: LearningConfig) -> tuple[str, float | None]:
    """Qualification of a restitution on its observed prefix.

    ``idle_obs``: the (ts, value) observations after the cut, in order, bounded by the end of
    the idle (relight, or ``SEQ_IDLE_MAX_S``). The restitution is qualified at the first
    observation where the prefix holds at least ``seq_idle_min_obs`` observations, covers
    ``seq_idle_s`` after the cut, has no interval longer than ``seq_obs_gap_s`` and has passed
    its maximum (a later reading below it). Returns ("qualified", t_q) with that time,
    ("broken", t) when a long interval comes first (the prefix can no longer qualify), or
    ("pending", None). Observations after t_q are not read: a sensor gap after the
    qualification does not withdraw it. Shared by the buffer and the live episode tracker."""
    values: list[float] = []
    prev: float | None = None
    for t, v in idle_obs:
        if prev is not None and t - prev > cfg.seq_obs_gap_s:
            return "broken", t
        prev = t
        values.append(v)
        if t - cut_ts >= cfg.seq_idle_s and len(values) >= cfg.seq_idle_min_obs and peak_passed(values):
            return "qualified", t
    return "pending", None


def peak_passed(values: list[float]) -> bool:
    """True when the series has gone through its maximum (a later value is below it)."""
    if len(values) < 2:
        return False
    m = max(values)
    i = values.index(m)
    return any(v < m - 1e-9 for v in values[i + 1:])


# --- causal replay score -------------------------------------------------------------


def _segments_between(segs: list, t0: float, t1: float) -> list[tuple[float, float, float, bool]]:
    return [(max(a, t0), min(b, t1), u, k) for a, b, u, k in segs if b > t0 and a < t1]


def evaluation_set(buf: LearningBuffer, cfg: LearningConfig) -> list[tuple[int, float, list[tuple[float, int]]]]:
    """The origins and (horizon, observation index) pairs every candidate is scored on.

    One origin per slot (the first observation of the slot) after the warm-up; a due
    time is kept when an observation lies within the tolerance and the window
    [origin, observation] has known inputs and no exclusion. Independent of the model."""
    out = []
    if len(buf.obs) < 2:
        return out
    t_start = buf.obs[0][0] + cfg.warmup_s
    obs_ts = [o[0] for o in buf.obs]
    last_slot = None
    for i, (ts, _t) in enumerate(buf.obs):
        if ts < t_start:
            continue
        slot = ts - ts % cfg.slot_s
        if last_slot is not None and slot <= last_slot:
            continue
        last_slot = slot
        pairs = []
        for h in cfg.horizons_s:
            due = ts + h
            # nearest observation within the tolerance: independent search per due time
            lo = bisect.bisect_left(obs_ts, due - cfg.tolerance_s)
            hi = bisect.bisect_right(obs_ts, due + cfg.tolerance_s)
            best, best_d = None, cfg.tolerance_s + 1
            for k in range(lo, hi):
                d = abs(obs_ts[k] - due)
                if d < best_d:
                    best, best_d = k, d
            if best is None:
                continue
            if buf.unknown_in(ts, obs_ts[best]) or buf.excluded(ts, obs_ts[best]):
                continue
            pairs.append((h, best))
        if pairs:
            out.append((i, ts, pairs))
    return out


def replay_score(
    prior: FloorModelParams,
    mult: Multipliers,
    buf: LearningBuffer,
    cfg: LearningConfig,
    eval_set: list,
    observer_gain: float = 0.15,
) -> dict:
    """Causal replay of the buffer with one candidate; returns the score and the final state."""
    params = mult.apply(prior)
    model = DiscreteModel(params, dt_round_s=60.0)
    obs = StateObserver(model, observer_gain, max_step_s=cfg.max_step_s)
    if not buf.obs:
        return {"score": None, "x": None, "last_ts": None, "per_horizon": {}}
    t0, a0 = buf.obs[0]
    obs.reset(a0, t0)
    sums = {horizon_key(h): [0.0, 0] for h in cfg.horizons_s}
    eval_by_origin = {i: pairs for i, _ts, pairs in eval_set}
    for i, (ts, t_air) in enumerate(buf.obs):
        if i > 0:
            te = buf.ext_at(ts)
            if te is None:
                te = t_air - 10.0
            segs = _segments_between(buf.segs, obs.state.last_ts, ts)
            obs.assimilate(ts, t_air, segs, 0.0, te)
        pairs = eval_by_origin.get(i)
        if not pairs:
            continue
        te = buf.ext_at(ts)
        if te is None:
            te = t_air - 10.0
        for h, k in pairs:
            t_due = buf.obs[k][0]
            segs = _segments_between(buf.segs, ts, t_due)
            z, _unk = obs._run(list(obs.x), ts, t_due, segs, 0.0, te)
            err = buf.obs[k][1] - z[IDX_AIR]
            s = sums[horizon_key(h)]
            s[0] += abs(err)
            s[1] += 1
    per_h = {}
    total, wsum = 0.0, 0.0
    for h, w in zip(cfg.horizons_s, cfg.weights):
        key = horizon_key(h)
        s_abs, n = sums[key]
        if n:
            mae = s_abs / n
            per_h[key] = {"mae_c": round(mae, 4), "n": n}
            total += w * mae
            wsum += w
    score = total / wsum if wsum else None
    return {"score": score, "x": list(obs.x), "last_ts": obs.state.last_ts, "per_horizon": per_h}


# --- learning state and proposal ---------------------------------------------------------


@dataclass
class LearningState:
    validated: Multipliers = field(default_factory=Multipliers)
    provisional: Multipliers | None = None
    status: str = "prior"            # prior | learning | provisional | validated | rolled_back | insufficient
    reason: str = field(default_factory=lambda: tr("a priori commun, pas encore de séquence informative",
                                                      "common starting model, no informative sequence yet"))
    activated_ts: float | None = None
    last_proposal_ts: float | None = None
    last_adaptation: dict | None = None
    counters: dict = field(default_factory=lambda: {"proposed": 0, "accepted": 0, "retries": 0, "refused": 0, "rolled_back": 0, "expired": 0, "validated": 0})
    # log of the last returns: [candidate key, ts, sequences_total then, kind, validated key]
    # (kind "degradation" | "expiry"); the retry rule reads refusal_history, not this log
    refusals: list = field(default_factory=list)
    # per "candidate|validated" pair: {"degradations", "last_degradation_total", "expiries",
    # "last_expiry_total", "retries", "last_ts"}; persisted, never shortened by the buffer
    refusal_history: dict = field(default_factory=dict)
    episodes_since_activation: int = 0
    sequences_seen: int = 0          # informative sequences in the rolling buffer now (scoring)
    # monotone count of the informative sequences completed so far: a refused set or
    # direction is retried after enough *new* sequences, which the rolling buffer count
    # cannot tell (it plateaus, or decreases, once the old data expire)
    sequences_total: int = 0
    # per kind, start of the latest sequence already counted; None = not known (state saved
    # before 0.4.1): the next count only sets the marks
    sequence_marks: dict | None = field(default_factory=dict)
    last_duration_ms: float | None = None
    last_scores: dict | None = None
    degraded_outdoor: bool = False
    prior_version: str = PRIOR_VERSION
    # neighbourhood of the proposals: 1 = relative steps of +-10 % (before 0.4.6), 2 = grid 1.1 ** n
    grid_version: int = GRID_VERSION

    def to_dict(self) -> dict:
        d = asdict(self)
        d["validated"] = self.validated.to_dict()
        d["provisional"] = None if self.provisional is None else self.provisional.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: dict | None) -> "LearningState":
        if not d:
            return cls()
        st = cls()
        st.validated = Multipliers.from_dict(d.get("validated"))
        st.provisional = Multipliers.from_dict(d["provisional"]) if d.get("provisional") else None
        for k in ("status", "reason", "activated_ts", "last_proposal_ts", "last_adaptation", "episodes_since_activation", "sequences_seen", "last_duration_ms", "last_scores", "degraded_outdoor"):
            if k in d:
                setattr(st, k, d[k])
        # a saved learning states the prior its multipliers refer to; absent = unknown
        # (first versions), which the loader treats as a different prior
        st.prior_version = str(d["prior_version"]) if d.get("prior_version") else "inconnue"
        try:
            st.grid_version = int(d.get("grid_version", 1))
        except (TypeError, ValueError):
            st.grid_version = 1

        if isinstance(d.get("counters"), dict):
            st.counters.update({k: int(v) for k, v in d["counters"].items()})
        st.refusals = [list(r) for r in d.get("refusals", [])]
        if isinstance(d.get("refusal_history"), dict):
            st.refusal_history = {str(k): dict(v) for k, v in d["refusal_history"].items() if isinstance(v, dict)}
        else:
            # saved before the escalating wait: each logged refusal counts as one refusal for
            # degradation against the current validated set (the set at the time is unknown)
            for r in st.refusals:
                if len(r) > 2:
                    h = st.refusal_entry(str(r[0]), st.validated.key())
                    h["degradations"] += 1
                    h["last_degradation_total"] = max(int(r[2]), h["last_degradation_total"] or 0)
                    h["last_ts"] = r[1]
        if "sequences_total" in d:
            st.sequences_total = int(d.get("sequences_total") or 0)
            marks = d.get("sequence_marks")
            st.sequence_marks = {str(k): float(v) for k, v in marks.items()} if isinstance(marks, dict) else None
        else:
            # saved before 0.4.1: the refusals were stamped with buffer counts; the total
            # starts at the largest of them, so that each one still needs new sequences
            st.sequences_total = max([int(st.sequences_seen)] + [int(r[2]) for r in st.refusals if len(r) > 2])
            st.sequence_marks = None
        return st

    @property
    def current(self) -> Multipliers:
        return self.provisional if self.provisional is not None else self.validated

    def refusal_entry(self, cand_key: str, validated_key: str) -> dict:
        k = f"{cand_key}|{validated_key}"
        h = self.refusal_history.get(k)
        if h is None:
            h = self.refusal_history[k] = {"degradations": 0, "last_degradation_total": None, "expiries": 0,
                                           "last_expiry_total": None, "retries": 0, "last_ts": None}
        return h

    def tried_before(self, cand_key: str, validated_key: str) -> bool:
        h = self.refusal_history.get(f"{cand_key}|{validated_key}")
        return h is not None and (h["degradations"] > 0 or h["expiries"] > 0)


class Learner:
    """Proposal logic on the buffer (no live state here: see adaptive.ModelManager)."""

    def __init__(self, prior: FloorModelParams, cfg: LearningConfig, observer_gain: float = 0.15) -> None:
        self.prior = prior
        self.cfg = cfg
        self.observer_gain = observer_gain
        self.state = LearningState()
        self.buffer = LearningBuffer(cfg.buffer_s)
        # the daily proposal slot taken by the last snapshot, until its result is consumed or
        # given back: {"seq", "ts", "previous"}; compared by identity
        self.reservation: dict | None = None
        self._reservation_seq = 0

    def note_sequences(self, now: float, seqs: list | None = None) -> list:
        """Count the informative sequences of the buffer: ``sequences_seen`` (in the buffer
        now) and ``sequences_total`` (monotone, new ones only). A sequence is identified by
        its kind and its start; it is new when it starts after the latest one of its kind
        already counted. A pulse whose first segments expired from the buffer starts at its
        edge: it is not a new sequence and is not counted. Returns the sequences."""
        st = self.state
        if seqs is None:
            seqs = self.buffer.informative_sequences(self.cfg)
        st.sequences_seen = len(seqs)
        edge = now - self.buffer.keep_s + 120.0
        latest: dict = {}
        for a, _b, kind in seqs:
            latest[kind] = max(a, latest.get(kind, a))
        if st.sequence_marks is None:
            st.sequence_marks = latest
            return seqs
        marks = st.sequence_marks
        st.sequences_total += sum(1 for a, _b, kind in seqs if a > edge and (kind not in marks or a > marks[kind]))
        for kind, a in latest.items():
            marks[kind] = max(a, marks.get(kind, a))
        return seqs

    def refusal_wait(self, degradations: int) -> int:
        """New sequences required after the n-th refusal for degradation (2, 4, 8, 8...)."""
        cfg = self.cfg
        if degradations <= 0:
            return 0
        return min(cfg.refusal_new_sequences * 2 ** (degradations - 1), cfg.refusal_wait_cap)

    def remaining_wait(self, h: dict) -> int:
        """New sequences still needed before the candidate of this entry may be retried (0 = free).
        Every wait runs from its own last event: the refusal for degradation with its escalated
        wait, the expiry with the base wait; both must have elapsed."""
        total = self.state.sequences_total
        rem = 0
        if h.get("degradations", 0) > 0 and h.get("last_degradation_total") is not None:
            rem = max(rem, self.refusal_wait(h["degradations"]) - (total - h["last_degradation_total"]))
        if h.get("expiries", 0) > 0 and h.get("last_expiry_total") is not None:
            rem = max(rem, self.cfg.refusal_new_sequences - (total - h["last_expiry_total"]))
        return max(0, rem)

    def blocked_candidates(self, validated: Multipliers) -> set:
        suffix = "|" + validated.key()
        return {k[: -len(suffix)] for k, h in self.state.refusal_history.items() if k.endswith(suffix) and self.remaining_wait(h) > 0}

    def record_refusal(self, cand: Multipliers, validated: Multipliers, now: float, kind: str) -> dict:
        """A candidate leaves the command: ``kind`` "degradation" (forecasts or service degraded,
        grave alert, fallback) escalates the wait; "expiry" (no proof within the delay) does not."""
        st = self.state
        h = st.refusal_entry(cand.key(), validated.key())
        if kind == "degradation":
            h["degradations"] += 1
            h["last_degradation_total"] = st.sequences_total
        else:
            h["expiries"] += 1
            h["last_expiry_total"] = st.sequences_total
        h["last_ts"] = now
        if len(st.refusal_history) > 200:
            # bounded: the oldest entries go first (a few hundred pairs at most in practice)
            for k in sorted(st.refusal_history, key=lambda k: st.refusal_history[k].get("last_ts") or 0.0)[: len(st.refusal_history) - 200]:
                del st.refusal_history[k]
        st.refusals.append([cand.key(), now, st.sequences_total, kind, validated.key()])
        st.refusals = st.refusals[-20:]
        return h

    def can_propose(self, now: float) -> tuple[bool, str]:
        st, cfg = self.state, self.cfg
        if not cfg.enabled:
            return False, tr("apprentissage désactivé", "learning disabled")
        if st.provisional is not None:
            return False, tr("candidat en validation", "candidate under validation")
        if st.last_proposal_ts is not None and now - st.last_proposal_ts < cfg.proposal_interval_s:
            return False, tr("une proposition par 24 h", "one proposal per 24 h")
        seqs = self.note_sequences(now)
        if len(seqs) < cfg.min_sequences:
            return False, tr(f"{len(seqs)} séquence(s) informative(s) sur {cfg.min_sequences} requises", f"{len(seqs)} informative sequence(s) out of {cfg.min_sequences} required")
        return True, "ok"

    def snapshot(self, now: float) -> dict:
        """Everything the scoring needs, copied: computed off the loop, no shared state."""
        st = self.state
        previous = st.last_proposal_ts
        st.last_proposal_ts = now
        self._reservation_seq += 1
        self.reservation = {"seq": self._reservation_seq, "ts": now, "previous": previous}
        self.buffer.prune(now)
        refused_keys = self.blocked_candidates(st.validated)
        return {"now": now, "buffer": self.buffer.copy(), "current": st.validated, "refused": refused_keys, "sequences": st.sequences_seen,
                "previous_proposal_ts": previous, "reservation": self.reservation}

    def release(self, reservation: dict | None) -> bool:
        """Give the daily slot back when the computation it was taken for is lost (exception,
        result discarded). Only the very reservation still in force is given back: after
        a reset, a reload, a model change (new learner) or a newer snapshot, nothing changes."""
        st = self.state
        if reservation is None or reservation is not self.reservation or st.last_proposal_ts != reservation.get("ts"):
            return False
        st.last_proposal_ts = reservation.get("previous")
        self.reservation = None
        return True

    def compute(self, snap: dict) -> dict:
        """Pure scoring of the current set and its axial neighbours on the snapshot."""
        cfg = self.cfg
        started = time.perf_counter()
        buf, current = snap["buffer"], snap["current"]
        eval_set = evaluation_set(buf, cfg)
        n_eval = sum(len(p) for _i, _t, p in eval_set)
        base = replay_score(self.prior, current, buf, cfg, eval_set, self.observer_gain)
        out = {"now": snap["now"], "current": current, "base": base, "n_eval": n_eval, "sequences": snap["sequences"], "best": None, "best_res": None}
        if base["score"] is not None and n_eval > 0:
            best, best_res = None, None
            blocked = set(snap.get("blocked_directions") or [])
            for cand in current.neighbours(cfg.step, cfg.bound_lo, cfg.bound_hi):
                if cand.key() in snap["refused"]:
                    continue
                moved = next((n for n in Multipliers.NAMES if abs(getattr(cand, n) - getattr(current, n)) > 1e-9), None)
                if moved and (moved + ("+" if getattr(cand, moved) > getattr(current, moved) else "-")) in blocked:
                    continue
                res = replay_score(self.prior, cand, buf, cfg, eval_set, self.observer_gain)
                if res["score"] is not None and (best_res is None or res["score"] < best_res["score"]):
                    best, best_res = cand, res
            out["best"], out["best_res"] = best, best_res
        out["duration_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
        return out

    def apply(self, result: dict) -> dict | None:
        """Consume a computation on the loop: bookkeeping, then the proposal or None. A valid
        scoring consumes the daily slot, even when the current set is kept."""
        st, cfg = self.state, self.cfg
        if result.get("reservation") is self.reservation:
            self.reservation = None
        st.last_duration_ms = result["duration_ms"]
        base, best, best_res = result["base"], result["best"], result["best_res"]
        if base["score"] is None or result["n_eval"] == 0:
            st.reason = tr("aucune prévision évaluable dans le tampon", "no forecast can be evaluated in the buffer")
            return None
        st.counters["proposed"] += 1
        st.last_scores = {"current": round(base["score"], 4), "best_neighbour": None if best_res is None else round(best_res["score"], 4), "evaluations": result["n_eval"], "sequences": result["sequences"]}
        if best is None:
            st.reason = tr("aucun voisin évaluable", "no neighbour can be evaluated")
            return None
        gain = base["score"] - best_res["score"]
        if gain < cfg.improve_abs_c or gain < cfg.improve_rel * base["score"]:
            st.status = "validated" if not st.validated.is_prior() else "prior"
            st.reason = tr(f"jeu courant maintenu : meilleur voisin {num(best_res['score'])} contre {num(base['score'])} °C{rel(best_res['score'], base['score'])}", f"current set kept: best neighbour {num(best_res['score'])} against {num(base['score'])} °C{rel(best_res['score'], base['score'])}")
            return None
        return {"mult": best, "x": best_res["x"], "last_ts": best_res["last_ts"], "score_before": base["score"], "score_after": best_res["score"], "per_horizon": best_res["per_horizon"]}

    def propose(self, now: float) -> dict | None:
        """Synchronous form (bench, tests): snapshot, compute, apply."""
        return self.apply(self.compute(self.snapshot(now)))

    def diagnostics(self) -> dict:
        st = self.state
        return {
            "status": st.status,
            "reason": st.reason,
            "validated": st.validated.to_dict(),
            "provisional": None if st.provisional is None else st.provisional.to_dict(),
            "current": st.current.to_dict(),
            "counters": dict(st.counters),
            "last_adaptation": st.last_adaptation or {"ts": None, "multipliers": None, "score_before": None, "score_after": None, "reason": None},
            "last_scores": st.last_scores,
            "sequences_in_buffer": st.sequences_seen,
            "sequences_total": st.sequences_total,
            "refusals_waiting": [
                {"candidate": k.split("|")[0], "validated": k.split("|")[1], "degradations": h["degradations"],
                 "expiries": h["expiries"], "retries": h["retries"], "remaining_sequences": self.remaining_wait(h)}
                for k, h in st.refusal_history.items() if self.remaining_wait(h) > 0
            ],
            "buffer_span_h": round(self.buffer.span_s() / 3600.0, 1),
            "buffer_obs": len(self.buffer.obs),
            "last_duration_ms": st.last_duration_ms,
            "degraded_outdoor": st.degraded_outdoor,
            "prior_version": st.prior_version,
            "grid_version": st.grid_version,
            "off_grid": {
                "validated": st.validated.off_grid(self.cfg.step),
                "provisional": None if st.provisional is None else st.provisional.off_grid(self.cfg.step),
            },
        }
