"""Frozen forecasts and their verification against later observations.

A forecast is emitted at most once per time slot from the current state estimate
of one model. It freezes at emission its origin, the state, the power scenario
(the command in force, held), the outdoor temperature (held) and its due times.
Nothing posterior is used to build it. A command change invalidates the due
times after it (counted as cancelled). A due time is evaluable when an
observation exists within ``tolerance_s``; the forecast is then propagated to
the *actual* observation time and the error is observation - forecast.
Otherwise it is counted as not evaluable. Two books fed with the same
observations share the same (slot, horizon) keys, which pairs their errors.

The maximum absolute error is reported only over the same evaluations as
the count, the bias and the mean error: each
horizon counts the evaluations it covers (``abs_max_n``). A statistic saved by
0.4.6 started its maximum at the update while its count runs from the activation;
its coverage is unknown and ``abs_max_c`` stays absent (None), never 0.0, until
the book is replaced. A statistic with no evaluation yet starts complete.
"""
from __future__ import annotations

from .model import IDX_AIR, DiscreteModel

HORIZONS_S = (3600.0, 7200.0, 14400.0)


def horizon_key(h_s: float) -> str:
    return f"{h_s / 3600.0:g}h"


class ForecastBook:
    def __init__(
        self,
        horizons_s: tuple = HORIZONS_S,
        tolerance_s: float = 900.0,
        slot_s: float = 1800.0,
        keep_evaluated: int = 400,
    ) -> None:
        self.horizons = tuple(float(h) for h in horizons_s)
        self.tolerance_s = tolerance_s
        self.slot_s = slot_s
        self.keep_evaluated = keep_evaluated
        # pending: [origin_ts, slot, x0 (3 floats), u, t_ext, due, h]
        self.pending: list[list] = []
        self.last_slot: float | None = None
        self.stats: dict[str, dict] = {}
        # evaluated errors by key "slot:h" (for pairing with another book)
        self.evaluated: dict[str, float] = {}
        self.last_errors: dict[str, float] = {}

    # -- bookkeeping -------------------------------------------------------------

    def stat(self, key: str) -> dict:
        return self.stats.setdefault(
            key, {"n": 0.0, "sum_abs": 0.0, "sum_err": 0.0, "cancelled": 0.0, "unevaluable": 0.0, "abs_max": 0.0, "abs_max_n": 0.0}
        )

    def slot_of(self, ts: float) -> float:
        return ts - ts % self.slot_s

    def emit(self, ts: float, x: list[float], u: float, t_ext: float) -> bool:
        """Emit the forecasts of the current slot; False when the slot already has them."""
        slot = self.slot_of(ts)
        if self.last_slot is not None and slot <= self.last_slot:
            return False
        self.last_slot = slot
        for h in self.horizons:
            self.pending.append([ts, slot, list(x), float(u), float(t_ext), ts + h, h])
        return True

    def on_command_change(self, ts: float, new_u: float) -> int:
        """Cancel the due times after ``ts`` whose scenario differs from the new command."""
        keep, cancelled = [], 0
        for p in self.pending:
            if p[5] > ts and abs(p[3] - new_u) > 1e-6:
                self.stat(horizon_key(p[6]))["cancelled"] += 1
                cancelled += 1
            else:
                keep.append(p)
        self.pending = keep
        return cancelled

    def cancel_all(self, reason_count: bool = True) -> None:
        for p in self.pending:
            if reason_count:
                self.stat(horizon_key(p[6]))["cancelled"] += 1
        self.pending = []

    def on_observation(self, obs_ts: float, t_air: float, model: DiscreteModel, admissible=None) -> list[tuple[str, float]]:
        """Evaluate the due forecasts against an observation; expire the missed ones.
        ``admissible(origin_ts, obs_ts, u)`` may refuse a window (applied power not fully
        known, exclusion, or realised power different from the frozen scenario ``u``):
        the due time is then counted as not evaluable.
        Returns the list of (key "slot:h", error) evaluated now."""
        out: list[tuple[str, float]] = []
        keep: list[list] = []
        for p in self.pending:
            origin, slot, x0, u, t_ext, due, h = p
            if abs(obs_ts - due) <= self.tolerance_s:
                if admissible is not None and not admissible(origin, obs_ts, u):
                    self.stat(horizon_key(h))["unevaluable"] += 1
                    continue
                z = model.step(x0, u, t_ext, obs_ts - origin) if obs_ts > origin else list(x0)
                err = t_air - z[IDX_AIR]
                key = horizon_key(h)
                st = self.stat(key)
                st["n"] += 1
                st["sum_abs"] += abs(err)
                st["sum_err"] += err
                st["abs_max"] = max(st.get("abs_max", 0.0), abs(err))
                if "abs_max_n" in st:  # absent: coverage unknown (saved by 0.4.6), stays so
                    st["abs_max_n"] += 1
                self.last_errors[key] = err
                pair_key = f"{slot:.0f}:{h:.0f}"
                self.evaluated[pair_key] = err
                if len(self.evaluated) > self.keep_evaluated:
                    for k in list(self.evaluated)[: len(self.evaluated) - self.keep_evaluated]:
                        del self.evaluated[k]
                out.append((pair_key, err))
            elif obs_ts > due + self.tolerance_s:
                self.stat(horizon_key(h))["unevaluable"] += 1
            else:
                keep.append(p)
        self.pending = keep
        return out

    def expire_before(self, ts: float) -> None:
        """After an interruption: the due times that fell inside it cannot be checked."""
        keep = []
        for p in self.pending:
            if p[5] + self.tolerance_s < ts:
                self.stat(horizon_key(p[6]))["unevaluable"] += 1
            else:
                keep.append(p)
        self.pending = keep

    # -- views -------------------------------------------------------------------

    def summary(self) -> dict:
        out = {}
        for h in self.horizons:
            key = horizon_key(h)
            st = self.stat(key)
            n = int(st["n"])
            covered = st.get("abs_max_n")
            complete = n > 0 and covered is not None and int(covered) == n
            out[key] = {
                "evaluated": n,
                "cancelled": int(st["cancelled"]),
                "unevaluable": int(st["unevaluable"]),
                "bias_c": round(st["sum_err"] / n, 3) if n else None,
                "mae_c": round(st["sum_abs"] / n, 3) if n else None,
                # same evaluations as bias_c and mae_c, otherwise absent (section 6.9)
                "abs_max_c": round(st.get("abs_max", 0.0), 3) if complete else None,
                # evaluations covered by the maximum; None = unknown (statistic saved by 0.4.6)
                "abs_max_evaluated": int(covered) if covered is not None else None,
                "last_c": round(self.last_errors[key], 3) if key in self.last_errors else None,
            }
        return out

    def to_dict(self) -> dict:
        return {
            "pending": [list(p[:2]) + [list(p[2])] + list(p[3:]) for p in self.pending],
            "last_slot": self.last_slot,
            "stats": {k: dict(v) for k, v in self.stats.items()},
            "evaluated": dict(self.evaluated),
            "last_errors": dict(self.last_errors),
        }

    def load(self, d: dict | None, abs_max_complete: bool = False) -> None:
        """``abs_max_complete``: the saved statistics without ``abs_max_n`` tracked their
        maximum over all their evaluations (a book created by 0.4.6, such as the cut
        forecasts); otherwise their coverage is unknown, unless they have no evaluation."""
        self.pending, self.stats, self.evaluated, self.last_errors, self.last_slot = [], {}, {}, {}, None
        if not d:
            return
        try:
            self.pending = [
                [float(p[0]), float(p[1]), [float(v) for v in p[2]], float(p[3]), float(p[4]), float(p[5]), float(p[6])]
                for p in d.get("pending", [])
            ]
            self.last_slot = d.get("last_slot")
            self.stats = {str(k): {kk: float(vv) for kk, vv in dict(v).items()} for k, v in (d.get("stats") or {}).items()}
            self.evaluated = {str(k): float(v) for k, v in (d.get("evaluated") or {}).items()}
            self.last_errors = {str(k): float(v) for k, v in (d.get("last_errors") or {}).items()}
        except (TypeError, ValueError, IndexError):
            self.pending, self.stats, self.evaluated, self.last_errors, self.last_slot = [], {}, {}, {}, None
            return
        for st in self.stats.values():
            st.setdefault("n", 0.0)
            if "abs_max_n" in st:
                continue
            if st["n"] == 0 or (abs_max_complete and "abs_max" in st):
                st["abs_max"] = st.get("abs_max", 0.0) if st["n"] else 0.0
                st["abs_max_n"] = st["n"]


class PairedErrors:
    """Paired comparison of two books' errors on the same (slot, horizon) keys."""

    def __init__(self) -> None:
        self.n: dict[str, int] = {}
        self.sum_abs_a: dict[str, float] = {}
        self.sum_abs_b: dict[str, float] = {}
        self.seen: set[str] = set()

    def add(self, key: str, err_a: float, err_b: float) -> None:
        if key in self.seen:
            return
        self.seen.add(key)
        h = key.split(":")[1]
        hk = horizon_key(float(h))
        self.n[hk] = self.n.get(hk, 0) + 1
        self.sum_abs_a[hk] = self.sum_abs_a.get(hk, 0.0) + abs(err_a)
        self.sum_abs_b[hk] = self.sum_abs_b.get(hk, 0.0) + abs(err_b)

    def delta(self, hk: str) -> float | None:
        """Mean |err_a| - mean |err_b| at this horizon (positive: a is worse)."""
        n = self.n.get(hk, 0)
        if n == 0:
            return None
        return (self.sum_abs_a[hk] - self.sum_abs_b[hk]) / n

    def summary(self) -> dict:
        return {
            hk: {"pairs": n, "mae_candidate_c": round(self.sum_abs_a[hk] / n, 3), "mae_reference_c": round(self.sum_abs_b[hk] / n, 3), "delta_c": round(self.delta(hk), 3)}
            for hk, n in self.n.items()
        }

    def to_dict(self) -> dict:
        return {"n": dict(self.n), "a": dict(self.sum_abs_a), "b": dict(self.sum_abs_b), "seen": sorted(self.seen)[-400:]}

    def load(self, d: dict | None) -> None:
        self.n, self.sum_abs_a, self.sum_abs_b, self.seen = {}, {}, {}, set()
        if not d:
            return
        try:
            self.n = {str(k): int(v) for k, v in (d.get("n") or {}).items()}
            self.sum_abs_a = {str(k): float(v) for k, v in (d.get("a") or {}).items()}
            self.sum_abs_b = {str(k): float(v) for k, v in (d.get("b") or {}).items()}
            self.seen = {str(k) for k in d.get("seen", [])}
        except (TypeError, ValueError):
            self.n, self.sum_abs_a, self.sum_abs_b, self.seen = {}, {}, {}, set()
