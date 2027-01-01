"""Heating limited by the estimated slab: is the setpoint missed while the 27 degC slab cut holds
the heating back? Diagnostic only, it never changes a command.

Three figures over the last 48 h of regulation:
- the time during which the decision in force was a slab cut, and the heating the controller asked
  for before that cut (full-power equivalent);
- the cumulated deficit to the setpoint (degC.h), rather than the time under a fixed temperature,
  which a few hundredths of a degree can change a lot;
- the time these figures rest on.

The estimated slab is a state of an equivalent model, never measured: the diagnostic does not tell
whether the floor is undersized or the estimate is wrong.
"""
from __future__ import annotations

import math

BUCKET_S = 3600.0
WINDOW_S = 48 * 3600.0
MIN_OBSERVED_S = 24 * 3600.0       # nothing is concluded on less
MAX_SAMPLE_S = 900.0               # a longer silence between two calls is not observed time
WARM_UP_S = 6 * 3600.0             # after a raise of the setpoint the deficit is expected
SETPOINT_RAISE_C = 0.1
# start and end of the limitation: mean deficit over the observed time, share of it under a slab
# cut. Chosen on simulated rooms (not measured): a regulated room stays around 0.1 to 0.3 degC
START_DEFICIT_C, END_DEFICIT_C = 0.4, 0.3
START_SHARE, END_SHARE = 0.10, 0.05


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


class SlabLimitMonitor:
    """Hourly sums [start, observed s, deficit degC.s, slab cut s, heating held back s]."""

    def __init__(self) -> None:
        self.buckets: list[list[float]] = []
        self.active_since: float | None = None
        self.ended = False                 # the last limitation ended on observed figures
        self._sample: tuple[float, float, float | None] | None = None   # (ts, deficit, demand held back)
        self._setpoint: float | None = None
        self._warm_until: float | None = None

    def pause(self) -> None:
        """No regulation (off, load shedding, silent sensor, VTherm safety): not observed."""
        self._sample = None

    def observe(self, now: float, t_air: float, setpoint: float, held_back: float | None) -> str | None:
        """One calculation in normal regulation. ``held_back``: on_percent the controller asked
        for when the decision in force is a slab cut, else None. Returns "start" or "end" when the
        limitation begins or ends."""
        if self._setpoint is not None and setpoint > self._setpoint + SETPOINT_RAISE_C:
            self._warm_until = now + WARM_UP_S
        self._setpoint = setpoint
        last = self._sample
        if last is not None and 0.0 < now - last[0] <= MAX_SAMPLE_S:
            self._add(last[0], now - last[0], last[1], last[2])
        if self._warm_until is not None and now < self._warm_until:
            self._sample = None
        else:
            self._warm_until = None
            self._sample = (now, max(0.0, setpoint - t_air), held_back)
        self._prune(now)
        return self._judge(now)

    def _add(self, ts: float, dt: float, deficit: float, held_back: float | None) -> None:
        start = ts - ts % BUCKET_S
        if not self.buckets or self.buckets[-1][0] != start:
            self.buckets.append([start, 0.0, 0.0, 0.0, 0.0])
        b = self.buckets[-1]
        b[1] += dt
        b[2] += deficit * dt
        if held_back is not None:
            b[3] += dt
            b[4] += held_back * dt

    def _prune(self, now: float) -> None:
        self.buckets = [b for b in self.buckets if now - WINDOW_S < b[0] <= now]

    def _sums(self) -> list[float]:
        return [sum(b[i] for b in self.buckets) for i in range(1, 5)]

    def _judge(self, now: float) -> str | None:
        observed, deficit, cut, _held = self._sums()
        if not self.buckets:
            self.active_since = None       # nothing observed for 48 h: no longer known
        if observed < MIN_OBSERVED_S:
            return None
        mean, share = deficit / observed, cut / observed
        if self.active_since is None and mean >= START_DEFICIT_C and share >= START_SHARE:
            self.active_since, self.ended = now, False
            return "start"
        if self.active_since is not None and (mean < END_DEFICIT_C or share < END_SHARE):
            self.active_since, self.ended = None, True
            return "end"
        return None

    def figures(self) -> dict:
        observed, deficit, cut, held = self._sums()
        return {
            "observed_h": round(observed / 3600.0, 1),
            "deficit_c_h": round(deficit / 3600.0, 1),
            "mean_deficit_c": round(deficit / observed, 2) if observed else None,
            "slab_cut_h": round(cut / 3600.0, 1),
            "heating_held_back_h": round(held / 3600.0, 1),
        }

    # -- persistence -------------------------------------------------------

    def to_dict(self) -> dict:
        return {"buckets": [list(b) for b in self.buckets], "active_since": self.active_since,
                "setpoint": self._setpoint, "warm_until": self._warm_until}

    def load(self, data, now: float) -> None:
        """Absent in a state saved before 0.5.3, or incoherent: the observation starts again."""
        if not isinstance(data, dict):
            return
        rows = data.get("buckets")
        rows = rows if isinstance(rows, list) else []
        self.buckets = [[float(v) for v in b] for b in rows
                        if isinstance(b, (list, tuple)) and len(b) == 5 and all(_finite(v) and v >= 0 for v in b)]
        self._prune(now)
        since, setpoint, warm = data.get("active_since"), data.get("setpoint"), data.get("warm_until")
        self.active_since = float(since) if _finite(since) and since <= now and self.buckets else None
        self._setpoint = float(setpoint) if _finite(setpoint) else None
        self._warm_until = float(warm) if _finite(warm) and warm <= now + WARM_UP_S else None
