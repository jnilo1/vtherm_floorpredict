"""Service guard for the learning.

The paired forecasts prove that a candidate predicts better; they do not measure the comfort
the room actually gets. This module measures the *observed* service, time-weighted, on the
admissible observations only (heating mode, no shedding, no warm-up or cool-down, no inactive
period, setpoint unchanged since the previous observation; extra publications weigh by the
time they cover, capped), and keeps:

* the service accumulated under the set in command since its activation (``current``);
* a **consolidated reference** of service (``reference``): the service a validated set has
  shown over a long enough, stable window, with the multipliers that produced it. It is the
  return point; it moves only when a validated set has demonstrated at least the same
  service over a longer window, never at each accepted step (several small degradations
  cannot accumulate);
* the rules: a candidate is refused when, over a comparable window, its share of time within
  ±0.3 degC drops by more than 5 points or its overshoot (max(0, air - setpoint)) rises by
  more than 0.10 degC relative to the reference; without a comparable window, nothing is
  proven and the candidate stays provisional (the expiry then returns it); after validation
  the same comparison runs on a rolling window and returns to the reference set when the
  service degrades durably.

Everything is causal: only timestamped observations enter, never a plant trajectory.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict

from .texts import num, tr

BAND_C = 0.3
MAX_WEIGHT_S = 45 * 60.0


@dataclass
class ServiceWindow:
    seconds: float = 0.0
    inband_s: float = 0.0
    overshoot_max: float = 0.0
    n_obs: int = 0
    setpoint: float | None = None
    started_ts: float | None = None
    episodes: int = 0  # informative episodes seen while this window was open

    def add(self, dt: float, err: float) -> None:
        self.seconds += dt
        if abs(err) <= BAND_C:
            self.inband_s += dt
        if err > self.overshoot_max:
            self.overshoot_max = err
        self.n_obs += 1

    @property
    def hours(self) -> float:
        return self.seconds / 3600.0

    @property
    def inband_pct(self) -> float | None:
        return None if self.seconds <= 0 else 100.0 * self.inband_s / self.seconds

    def to_dict(self) -> dict:
        d = asdict(self)
        d["hours"] = round(self.hours, 1)
        d["inband_pct"] = None if self.inband_pct is None else round(self.inband_pct, 1)
        d["overshoot_max"] = round(self.overshoot_max, 3)
        return d

    @classmethod
    def from_dict(cls, d: dict | None) -> "ServiceWindow":
        """Tolerant: a field that is not a finite number keeps its default (the reference itself
        is checked by check_reference(), which drops one that cannot be used)."""
        w = cls()
        if not isinstance(d, dict):
            return w
        for k in ("seconds", "inband_s", "overshoot_max", "n_obs", "setpoint", "started_ts", "episodes"):
            v = d.get(k)
            if v is None or not _finite(v):
                continue
            setattr(w, k, float(v) if k not in ("n_obs", "episodes") else int(v))
        return w


@dataclass(frozen=True)
class ServiceConfig:
    inband_drop_pts: float = 5.0        # refusal / return when the share in band drops by more
    overshoot_rise_c: float = 0.10      # ... or the overshoot rises by more
    min_hours_refuse: float = 12.0      # a candidate may be refused on service from this coverage
    min_hours_accept: float = 24.0      # ... and needs this coverage (and episodes) to be accepted
    min_episodes_accept: int = 2
    reference_min_hours: float = 24.0   # a validated set may become the reference from this coverage
    reference_update_hours: float = 48.0  # ... and replaces an existing one only after this, if not worse
    reference_update_tol_pts: float = 1.0
    reference_update_tol_c: float = 0.02
    rolling_hours: float = 72.0         # post-validation monitoring window
    refusal_new_sequences: int = 4      # new informative sequences before the same direction may be retried


MULTIPLIER_BOUNDS = (0.5, 2.0)          # LearningConfig.bound_lo / bound_hi


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def check_reference(ref) -> str | None:
    """Why a persisted service reference cannot be used, or None when it can: structure, window of strictly positive
    duration, finite values in their bounds,
    multipliers needed for a return. A reference that cannot be compared is never used."""
    if not isinstance(ref, dict):
        return tr("repère qui n'est pas un dictionnaire", "reference that is not a dictionary")
    w = ref.get("window")
    if not isinstance(w, dict):
        return tr("fenêtre absente ou mal formée", "missing or malformed window")
    seconds, inband = w.get("seconds"), w.get("inband_s")
    if not _finite(seconds) or seconds <= 0:
        return tr(f"durée de la fenêtre absente, nulle, négative ou non finie ({seconds!r})", f"window duration missing, zero, negative or not finite ({seconds!r})")
    if not _finite(inband) or not 0.0 <= inband <= seconds + 1e-6:
        return tr(f"durée dans la bande absente ou incohérente ({inband!r} pour {seconds!r} s)", f"time in the band missing or inconsistent ({inband!r} for {seconds!r} s)")
    over = w.get("overshoot_max")
    if not _finite(over) or abs(over) > 20.0:
        return tr(f"dépassement maximal absent ou non fini ({over!r})", f"maximum overshoot missing or not finite ({over!r})")
    sp = w.get("setpoint")
    if sp is not None and (not _finite(sp) or not 0.0 < sp < 40.0):
        return tr(f"consigne du repère hors bornes ({sp!r})", f"setpoint of the reference out of bounds ({sp!r})")
    for k in ("n_obs", "episodes"):
        v = w.get(k, 0)
        if v is not None and (not _finite(v) or v < 0):
            return tr(f"{k} négatif ou non fini ({v!r})", f"{k} negative or not finite ({v!r})")
    start = w.get("started_ts")
    if start is not None and not _finite(start):
        return tr(f"date de début de la fenêtre non finie ou non numérique ({start!r})", f"start date of the window not finite or not a number ({start!r})")
    m = ref.get("multipliers")
    if not isinstance(m, dict):
        return tr("multiplicateurs absents ou mal formés", "missing or malformed multipliers")
    lo, hi = MULTIPLIER_BOUNDS
    for k in ("k_gain", "k_time", "k_rest"):
        v = m.get(k)
        if not _finite(v) or not lo - 1e-9 <= v <= hi + 1e-9:
            return tr(f"multiplicateur {k} absent, non fini ou hors [{lo}, {hi}] ({v!r})", f"multiplier {k} missing, not finite or outside [{lo}, {hi}] ({v!r})")
    since = ref.get("since_ts")
    if since is not None and not _finite(since):
        return tr(f"date du repère non finie ({since!r})", f"date of the reference not finite ({since!r})")
    return None


class ServiceMonitor:
    def __init__(self, cfg: ServiceConfig | None = None) -> None:
        self.cfg = cfg or ServiceConfig()
        self.current = ServiceWindow()          # under the set in command, since its activation
        self.rolling: list[list[float]] = []    # [ts, dt, err] for the post-validation window
        self.reference: dict | None = None      # {"window": {...}, "multipliers": {...}, "since_ts": ...}
        self.last_obs_ts: float | None = None
        self.last_setpoint: float | None = None
        self.service_refusals: list = []        # [direction, ts, sequences_total_then]
        self.last_consolidated_ts: float | None = None
        self.reference_invalid: str | None = None   # why the persisted reference was dropped
        self.reference_dropped = False              # a drop not yet written in the journal

    # -- feeding ---------------------------------------------------------------------------

    def observe(self, obs_ts: float, t_air: float, setpoint: float | None, admissible: bool) -> None:
        """One timestamped observation; the weight is the time since the previous one (capped)."""
        if setpoint is None:
            self.last_obs_ts, self.last_setpoint = obs_ts, None
            return
        dt = 0.0 if self.last_obs_ts is None else max(0.0, min(MAX_WEIGHT_S, obs_ts - self.last_obs_ts))
        same_sp = self.last_setpoint is not None and abs(setpoint - self.last_setpoint) < 1e-6
        self.last_obs_ts, self.last_setpoint = obs_ts, setpoint
        if not admissible or not same_sp or dt <= 0:
            return
        err = t_air - setpoint
        if self.current.setpoint is None:
            self.current.setpoint = setpoint
            self.current.started_ts = obs_ts
        if abs(self.current.setpoint - setpoint) > 1e-6:
            # another setpoint: the window is not comparable any more, restart it
            self.current = ServiceWindow(setpoint=setpoint, started_ts=obs_ts)
        self.current.add(dt, err)
        self.rolling.append([obs_ts, dt, err, setpoint])
        self._prune_rolling(obs_ts)

    def _prune_rolling(self, now: float) -> None:
        cutoff = now - self.cfg.rolling_hours * 3600.0
        while self.rolling and self.rolling[0][0] < cutoff:
            self.rolling.pop(0)

    def episode(self) -> None:
        self.current.episodes += 1

    def restart_current(self, ts: float) -> None:
        self.current = ServiceWindow(started_ts=ts)

    # -- comparisons -------------------------------------------------------------------------

    def _reference_window(self) -> ServiceWindow | None:
        """The reference window, or None (and the reference dropped) if it cannot be compared:
        a reference is never used without a comparable window."""
        ref = self.reference
        if ref is None:
            return None
        why = check_reference(ref)
        if why is not None:
            self._drop_reference(why)
            return None
        return ServiceWindow.from_dict(ref["window"])

    def _drop_reference(self, why: str) -> None:
        self.reference = None
        self.reference_invalid = why
        self.reference_dropped = True
        self.last_consolidated_ts = None        # a new reference may be built by the normal rules

    def _degraded(self, window: ServiceWindow) -> tuple[bool, str]:
        """(degraded, why). Without a comparable reference the answer is never "comparable":
        the reason says "non comparable", which keeps a candidate pending (never accepted)."""
        if self.reference is None:
            return False, tr("pas de repère de service : non comparable", "no service reference: not comparable")
        if window.inband_pct is None or not math.isfinite(window.inband_pct):
            return False, tr("fenêtre observée vide : non comparable", "empty observed window: not comparable")
        rw = self._reference_window()
        if rw is None or rw.inband_pct is None:
            return False, tr("repère de service inutilisable : non comparable", "unusable service reference: not comparable")
        if rw.setpoint is not None and window.setpoint is not None and abs(rw.setpoint - window.setpoint) > 1e-6:
            return False, tr("consigne différente du repère : non comparable", "setpoint different from the reference: not comparable")
        drop = rw.inband_pct - window.inband_pct
        rise = window.overshoot_max - rw.overshoot_max
        if drop > self.cfg.inband_drop_pts:
            return True, tr(f"part dans ±0,3 {window.inband_pct:.0f} % contre {rw.inband_pct:.0f} % au repère (−{drop:.0f} points)", f"share within ±0.3: {window.inband_pct:.0f}% against {rw.inband_pct:.0f}% in the reference (−{drop:.0f} points)")
        if rise > self.cfg.overshoot_rise_c:
            return True, tr(f"dépassement {num(window.overshoot_max)} contre {num(rw.overshoot_max)} au repère ({num(rise, 2, sign=True)} °C)", f"overshoot {num(window.overshoot_max)} against {num(rw.overshoot_max)} in the reference ({num(rise, 2, sign=True)} °C)")
        return False, tr(f"service comparable au repère ({window.inband_pct:.0f} % contre {rw.inband_pct:.0f} %, dépassement {num(window.overshoot_max)} contre {num(rw.overshoot_max)})", f"service similar to the reference ({window.inband_pct:.0f}% against {rw.inband_pct:.0f}%, overshoot {num(window.overshoot_max)} against {num(rw.overshoot_max)})")

    def candidate_verdict(self) -> tuple[str, str]:
        """'refuse' | 'accept' | 'pending' on the service of the set in command (a candidate)."""
        w = self.current
        if self.reference is None:
            return "pending", tr("pas encore de repère de service : bénéfice non démontrable", "no service reference yet: the benefit cannot be shown")
        if w.hours >= self.cfg.min_hours_refuse:
            bad, why = self._degraded(w)
            if bad:
                return "refuse", why
        if w.hours >= self.cfg.min_hours_accept and w.episodes >= self.cfg.min_episodes_accept:
            bad, why = self._degraded(w)
            if bad:
                return "refuse", why
            if tr("non comparable", "not comparable") in why:
                return "pending", why
            return "accept", why
        return "pending", tr(f"service observé {w.hours:.0f} h / {self.cfg.min_hours_accept:.0f} h, {w.episodes} épisode(s) / {self.cfg.min_episodes_accept}", f"service observed {w.hours:.0f} h / {self.cfg.min_hours_accept:.0f} h, {w.episodes} episode(s) / {self.cfg.min_episodes_accept}")

    def rolling_window(self, now: float | None = None) -> ServiceWindow:
        """Rolling service at the current setpoint only (samples keep their own setpoint),
        expired by time at the moment of the check even without new observations."""
        if now is not None:
            self._prune_rolling(now)
        sp = self.last_setpoint
        w = ServiceWindow(setpoint=sp)
        for ts, dt, err, s in self.rolling:
            if sp is not None and abs(s - sp) < 1e-6:
                w.add(dt, err)
        return w

    def validated_verdict(self, now: float | None = None) -> tuple[bool, str]:
        """Post-validation monitoring on the rolling window: True when the service degraded."""
        w = self.rolling_window(now)
        if w.hours < self.cfg.min_hours_accept:
            return False, tr("fenêtre glissante insuffisante à cette consigne", "rolling window too short at this setpoint")
        return self._degraded(w)

    # -- reference ------------------------------------------------------------------------------

    def maybe_consolidate(self, multipliers: dict, ts: float) -> bool:
        """Make the current window the reference when it is long and stable enough and not worse."""
        w = self.current
        if w.inband_pct is None:
            return False
        if self.last_consolidated_ts is not None and ts - self.last_consolidated_ts < 86400.0:
            return False  # at most one consolidation per day
        rw = self._reference_window() if self.reference is not None else None
        if self.reference is None:
            if w.hours >= self.cfg.reference_min_hours and w.episodes >= self.cfg.min_episodes_accept:
                self.reference = {"window": w.to_dict(), "multipliers": dict(multipliers), "since_ts": ts}
                self.last_consolidated_ts = ts
                self.reference_invalid = None
                return True
            return False
        # the reference is an anchor: it is replaced only by a window at least as good on both
        # measures (no renewable tolerance, so that small degradations cannot accumulate)
        if w.hours >= self.cfg.reference_update_hours and w.inband_pct >= rw.inband_pct and w.overshoot_max <= rw.overshoot_max:
            changed = dict(self.reference["multipliers"]) != dict(multipliers)
            self.reference = {"window": w.to_dict(), "multipliers": dict(multipliers), "since_ts": ts}
            self.last_consolidated_ts = ts
            return changed
        return False

    def reset_for_prior(self) -> None:
        """A new prior: every reference tied to multipliers is void (reference, refused
        directions, windows). The history stays in the archive, not as a return point."""
        self.current = ServiceWindow()
        self.rolling = []
        self.reference = None
        self.service_refusals = []
        self.last_consolidated_ts = None

    def refuse_direction(self, direction: str, ts: float, sequences: int) -> None:
        self.service_refusals.append([direction, ts, sequences])
        self.service_refusals = self.service_refusals[-20:]

    def blocked_directions(self, sequences_now: int) -> set:
        """``sequences_now``: the monotone count of informative sequences (``sequences_total``),
        not the number in the rolling buffer."""
        return {d for d, _ts, seq in self.service_refusals if sequences_now - seq < self.cfg.refusal_new_sequences}

    # -- persistence ----------------------------------------------------------------------------

    def to_dict(self) -> dict:
        return {"current": self.current.to_dict(), "rolling": [list(r) for r in self.rolling[-600:]], "reference": self.reference,
                "last_obs_ts": self.last_obs_ts, "last_setpoint": self.last_setpoint, "service_refusals": [list(r) for r in self.service_refusals],
                "last_consolidated_ts": self.last_consolidated_ts}

    def load(self, d: dict | None) -> None:
        if not d:
            return
        try:
            self.current = ServiceWindow.from_dict(d.get("current"))
            self.rolling = [[float(r[0]), float(r[1]), float(r[2]), float(r[3]) if len(r) > 3 and r[3] is not None else float("nan")] for r in d.get("rolling", [])]
            ref = d.get("reference")
            self.reference = None
            if ref is not None:
                why = check_reference(ref)
                if why is None:
                    self.reference = ref
                else:
                    self.reference_invalid = why
                    self.reference_dropped = True
            self.last_obs_ts = d.get("last_obs_ts")
            self.last_setpoint = d.get("last_setpoint")
            self.service_refusals = [list(r) for r in d.get("service_refusals", [])]
            self.last_consolidated_ts = d.get("last_consolidated_ts") if self.reference is not None else None
        except (TypeError, ValueError):
            self.current, self.rolling, self.reference, self.service_refusals = ServiceWindow(), [], None, []

    def pop_reference_drop(self) -> str | None:
        """The reason of a drop not yet journaled (once)."""
        if not self.reference_dropped:
            return None
        self.reference_dropped = False
        return self.reference_invalid

    def diagnostics(self) -> dict:
        return {"current": self.current.to_dict(), "reference": self.reference, "rolling": self.rolling_window(self.last_obs_ts).to_dict(),
                "service_refusals": [list(r) for r in self.service_refusals], "reference_invalid": self.reference_invalid}


def direction_of(old: dict, new: dict) -> str:
    """'k_gain-' / 'k_time+' ...: the multiplier that moved and its sign."""
    for k in ("k_gain", "k_time", "k_rest"):
        if abs(new.get(k, 1.0) - old.get(k, 1.0)) > 1e-9:
            return k + ("+" if new[k] > old[k] else "-")
    return "none"
