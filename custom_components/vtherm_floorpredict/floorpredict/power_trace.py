"""Time-weighted record of the power actually applied by the actuator."""
from __future__ import annotations

# Two successive scheduler receipts closer than this to the end of the previous cycle are joined: the next receipt
# arrives a few milliseconds after the end of the cycle
# (1 to 55 ms observed), and these slivers made every learning window "unknown".
RECEIPT_BRIDGE_S = 1.0


class AppliedPowerTrace:
    """Piecewise-constant trace of the applied power fraction, with known/unknown portions.

    ``record(ts, u)`` states that from ``ts`` on the actuator runs at ``u`` (legacy form:
    the value holds until the next record and is considered known).
    ``record(ts, u, cycle_s)`` is a scheduler receipt at the start of a PWM cycle: the
    switch is on for ``u * cycle_s`` seconds then off until the end of the cycle (VTherm's
    scheduler applies the on-time first; the Zigbee relay confirms it to the second). Past
    the end of that cycle and until the next record, the power is *unknown*: the trace then
    assumes the commanded fraction ``u`` but flags the portion so that the learning never
    treats it as an observed input.
    Join: when the next record is itself a receipt (the scheduler stayed active, no
    other record in between) and arrives after the end of the cycle by at most
    ``RECEIPT_BRIDGE_S``, that short interval is known and takes the terminal state of the
    previous cycle: on when it ran at 100 %, off otherwise. Any longer gap stays unknown.
    ``mean(t0, t1)`` is the time-weighted mean over a window (observer input between two
    decisions in the legacy path); ``segments(t0, t1)`` is the exact piecewise description.
    """

    def __init__(self, keep_s: float = 86400.0) -> None:
        # (ts, u, cycle_s or None)
        self._segments: list[tuple[float, float, float | None]] = []
        self._keep_s = keep_s

    def record(self, ts: float, u: float, cycle_s: float | None = None) -> None:
        u = max(0.0, min(1.0, float(u)))
        if cycle_s is not None and not cycle_s > 0:
            cycle_s = None
        if self._segments and ts < self._segments[-1][0]:
            # clock went backwards (restart): start a fresh trace
            self._segments = []
        if self._segments:
            last_ts, last_u, last_cycle = self._segments[-1]
            if cycle_s is None and last_cycle is None and abs(last_u - u) < 1e-9:
                return
        self._segments.append((ts, u, cycle_s))
        cutoff = ts - self._keep_s
        while len(self._segments) > 1 and self._segments[1][0] <= cutoff:
            self._segments.pop(0)

    @property
    def last(self) -> float | None:
        return self._segments[-1][1] if self._segments else None

    @property
    def first_ts(self) -> float | None:
        return self._segments[0][0] if self._segments else None

    def segments(self, t0: float, t1: float) -> list[tuple[float, float, float, bool]]:
        """Pieces (a, b, u, known) covering [t0, t1] in order; empty when nothing is known
        at all. Before the first record the first value is assumed (unknown)."""
        out: list[tuple[float, float, float, bool]] = []
        if t1 <= t0 or not self._segments:
            return out
        n = len(self._segments)

        def add(a: float, b: float, u: float, known: bool) -> None:
            a, b = max(a, t0), min(b, t1)
            if b > a:
                if out and abs(out[-1][2] - u) < 1e-9 and out[-1][3] == known and abs(out[-1][1] - a) < 1e-9:
                    out[-1] = (out[-1][0], b, u, known)
                else:
                    out.append((a, b, u, known))

        first_ts, first_u, _ = self._segments[0]
        if t0 < first_ts:
            add(t0, first_ts, first_u, False)
        for i, (ts, u, cycle) in enumerate(self._segments):
            nxt = self._segments[i + 1][0] if i + 1 < n else t1
            if nxt <= t0 or ts >= t1:
                continue
            if cycle is None:
                add(ts, nxt, u, True)
            else:
                on_end = ts + u * cycle
                cyc_end = ts + cycle
                add(ts, min(on_end, nxt), 1.0, True)
                add(min(on_end, nxt), min(cyc_end, nxt), 0.0, True)
                joined = (
                    i + 1 < n
                    and self._segments[i + 1][2] is not None
                    and 0.0 < self._segments[i + 1][0] - cyc_end <= RECEIPT_BRIDGE_S
                )
                if joined:
                    add(cyc_end, nxt, 1.0 if u >= 1.0 else 0.0, True)
                else:
                    add(min(cyc_end, nxt), nxt, u, False)
        return out

    def mean(self, t0: float, t1: float) -> float | None:
        """Mean applied power over [t0, t1]; None when nothing is known."""
        if not self._segments:
            return None
        if t1 <= t0:
            return self.last
        segs = self.segments(t0, t1)
        total = sum(u * (b - a) for a, b, u, _k in segs)
        covered = sum(b - a for a, b, _u, _k in segs)
        if covered <= 0:
            return self._segments[0][1]
        return total / covered

    def unknown_s(self, t0: float, t1: float) -> float:
        """Seconds of [t0, t1] whose applied power is not confirmed by a record."""
        if not self._segments:
            return max(0.0, t1 - t0)
        return sum(b - a for a, b, _u, known in self.segments(t0, t1) if not known)

    def integral(self, t0: float, t1: float) -> tuple[float, float]:
        """(sum of u*dt, covered seconds) over [t0, t1]; the trace covers the
        time from its first record on, the last value holding until ``t1``."""
        total = covered = 0.0
        start = t0 if self.first_ts is None else max(t0, self.first_ts)
        for a, b, u, _k in self.segments(start, t1):
            total += u * (b - a)
            covered += b - a
        return total, covered

    def to_dict(self) -> dict:
        # the whole kept window (24 h), so that the 24 h heating time survives a restart;
        # bounded in case of a pathological number of changes
        return {"segments": [[ts, u, c] for ts, u, c in self._segments[-400:]]}

    def load(self, d: dict | None) -> None:
        self._segments = []
        if not d:
            return
        try:
            segs = []
            for row in d.get("segments", []):
                ts, u = float(row[0]), float(row[1])
                c = float(row[2]) if len(row) > 2 and row[2] is not None else None
                segs.append((ts, u, c))
            self._segments = segs
        except (TypeError, ValueError, IndexError):
            self._segments = []


class HourlyExtrema:
    """Min and max of a measured value per clock hour, kept for 24 h (25 buckets)."""

    def __init__(self, keep_s: float = 86400.0) -> None:
        self._buckets: list[list[float]] = []  # [hour_start, min, max]
        self._keep_s = keep_s

    def record(self, ts: float, value: float) -> None:
        hour = ts - ts % 3600.0
        if self._buckets and hour < self._buckets[-1][0]:
            self._buckets = []  # clock went backwards
        if self._buckets and self._buckets[-1][0] == hour:
            b = self._buckets[-1]
            b[1] = min(b[1], value)
            b[2] = max(b[2], value)
        else:
            self._buckets.append([hour, value, value])
        cutoff = ts - self._keep_s - 3600.0
        self._buckets = [b for b in self._buckets if b[0] > cutoff]

    def extrema(self, ts: float, window_s: float = 86400.0) -> tuple[float | None, float | None]:
        """(min, max) over the buckets overlapping [ts - window_s, ts] (hour resolution)."""
        sel = [b for b in self._buckets if b[0] + 3600.0 > ts - window_s]
        if not sel:
            return None, None
        return min(b[1] for b in sel), max(b[2] for b in sel)

    def to_dict(self) -> dict:
        return {"buckets": [list(b) for b in self._buckets]}

    def load(self, d: dict | None) -> None:
        self._buckets = []
        if not d:
            return
        try:
            self._buckets = [[float(h), float(lo), float(hi)] for h, lo, hi in d.get("buckets", [])]
        except (TypeError, ValueError):
            self._buckets = []
