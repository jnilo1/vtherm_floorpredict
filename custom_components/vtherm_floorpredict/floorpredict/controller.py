"""Predictive-cut controller for underfloor heating.

Decision at each call (normally once per PWM cycle):
  * heating and predicted free-rise air peak >= setpoint + margin  -> cut
  * idle and T_air <= setpoint - relight_delta and
    time since last cut >= min_off_s                                -> heat,
    unless the free rise still in progress is predicted to bring the air
    back above setpoint - relight_delta ("rising": wait, bounded by
    rising_max_s). The deep-deficit relight obeys the same check.
When the cut is predicted to fall inside the coming cycle, the controller
publishes a fractional ``on_percent`` for that last cycle, chosen (bisection)
so that the predicted peak lands on setpoint + margin: this removes the
overshoot caused by the 15 min decision granularity. Otherwise the output is
all-or-nothing (1.0 / 0.0).
Guards: minimum pulse length, hard cut above setpoint + hard_cut_delta,
fallback to hysteresis when the observer diverges or no model is available.

After each predictive decision the controller also publishes the *next event*
it expects (for the user panel, it does not act on it): the cut while heating
(time at full power until the predicted free-rise peak reaches the target), the
free-rise peak after a cut, or the relight (free decay simulated with the model
down to setpoint - relight_delta, then the minimum off time). These are model
estimates at the decision time, not commitments.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .forecasts import ForecastBook
from .model import IDX_AIR, IDX_SLAB, IDX_WALL, DiscreteModel, FloorModelParams
from .observer import ObserverState, StateObserver

# Free-rise forecasts made at each cut: evaluated on a
# timestamped observation within this tolerance of the due time, the forecast being propagated
# to the observation time (same rule as the frozen forecasts of the learning). Before 0.4.6
# the last reading at the first decision after the due time was compared with the forecast at
# the due time: those statistics are kept apart as ``forecasts_legacy_v1``.
CUT_FORECAST_TOLERANCE_S = 900.0
# a cut forecast is a free rise: the applied power must be known and null over its window.
# The only allowance is the dating of the relay opening: the scheduler receipt of the cut
# arrives a few ms after the decision (bench: at most 55 ms late), so at most 1 s of full
# power (0.24 Wh at 880 W) is accepted, never the 5 power points of the learning pairs
CUT_FORECAST_MAX_ON_S = 1.0
# the window must also be continuously covered by known power segments: an interval without
# any segment is not a known null power. Only a numerical tolerance is kept for the joints of
# the segments (the 60 s coverage allowance of the learning rule does not apply)
CUT_FORECAST_GAP_TOL_S = 0.01
CUT_FORECAST_METHOD = (
    "v2: dated reading within ±15 min of the due time, free-rise forecast (no power since the cut "
    "decision) propagated to the time of the reading; cancelled by a relight or an inactive period"
)


@dataclass(frozen=True)
class ControllerConfig:
    cycle_s: float = 900.0
    margin_c: float = 0.0            # cut when peak >= setpoint + margin
    relight_delta_c: float = 0.1     # relight when air <= setpoint - delta
    min_off_s: float = 3600.0        # minimum time between two pulses
    min_on_s: float = 900.0          # minimum pulse length (one cycle)
    deep_deficit_c: float = 0.5      # air below setpoint - this waives min_off
    relight_peak_check: bool = True  # idle: wait while the predicted free-rise peak >= sp - relight_delta
    rising_max_s: float = 3 * 3600.0  # bound on that wait (a too optimistic model must not cool the room)
    rising_min_gain_c: float = 0.02  # a "rise" is a peak at least this much above the current air
    hard_cut_delta_c: float = 0.3    # always off above setpoint + this
    horizon_s: float = 8 * 3600.0
    predict_step_s: float = 300.0
    observer_gain: float = 0.15
    divergence_err_c: float = 0.5
    divergence_hold_s: float = 3600.0
    recovery_err_c: float = 0.2      # innovation below this to leave fallback
    recovery_hold_s: float = 3600.0
    fallback_lo_c: float = 0.3       # fallback hysteresis: on below sp - lo
    fallback_hi_c: float = 0.2       #                      off above sp + hi
    partial_pulse: bool = True       # fractional last cycle instead of 0/1
    min_partial_s: float = 60.0      # shorter final pulses are dropped (cut now)
    slab_cut_c: float = 27.0         # safeguard: cut when the *estimated* slab reaches this
    forecast_horizons_s: tuple = (3600.0, 7200.0, 14400.0)  # free-rise forecast checks
    relight_horizon_s: float = 12 * 3600.0  # bound of the free-decay simulation for the relight forecast

    def __post_init__(self) -> None:
        if self.cycle_s <= 0 or self.horizon_s <= 0 or self.predict_step_s <= 0:
            raise ValueError("durations must be positive")
        if not 0.0 <= self.observer_gain <= 1.0:
            raise ValueError("observer_gain must be in [0, 1]")


@dataclass
class Decision:
    on_percent: float
    reason: str
    peak_c: float | None
    peak_in_s: float | None
    mode: str  # "predictive" | "fallback"
    held_back: float | None = None  # slab_cut only: on_percent asked for before that safeguard


@dataclass
class ControllerState:
    heating: bool = False
    on_percent: float = 0.0
    last_off_ts: float | None = None
    last_on_ts: float | None = None
    mode: str = "predictive"
    fallback_since: float | None = None
    # why the controller is in fallback: "divergence_confirmed" | "no_model"
    fallback_reason: str | None = None
    recovered_since: float | None = None
    last_reason: str = "init"
    last_peak_c: float | None = None
    last_peak_in_s: float | None = None
    rising_since: float | None = None  # start of a "rising" wait (idle, relight deferred)
    pulse_starts: list[float] = field(default_factory=list)
    # before 0.4.6 (method v1, see CUT_FORECAST_TOLERANCE_S): pending free-rise forecasts
    # [due_ts, horizon_s, predicted_air], dropped at load since 0.4.6, and the statistics,
    # kept frozen. Per horizon (key = "1h", "2h", ...): latest error (measured - predicted),
    # max |error|, and running stats {n, cancelled, sum_err, sum_abs}
    forecasts_pending: list[list[float]] = field(default_factory=list)
    forecast_errors: dict = field(default_factory=dict)
    forecast_abs_max: dict = field(default_factory=dict)
    forecast_stats: dict = field(default_factory=dict)
    forecasts_checked: int = 0
    legacy_pending_dropped: int = 0
    last_target_c: float | None = None  # setpoint + margin at the last decision
    # end of the on-time of a partial last cycle (decision ts + fraction * cycle): the
    # relay opens there, before the next decision records the cut
    planned_off_ts: float | None = None
    # the last pulse was interrupted by a stop imposed outside the controller (thermostat
    # OFF, load shedding), not cut by it: the next decision may resume it
    off_imposed: bool = False
    # context of that interruption: {"off_ts", "setpoint", "config"}; without it the
    # resume is not allowed (state saved before 0.4.6, or incomplete)
    imposed_ctx: dict | None = None
    # forecast of the next event at the last predictive decision (for display only):
    # {"kind": "cut"|"peak"|"relight"|None, "at_ts": epoch or None, "temp_c": ...}
    next_event: dict | None = None
    # relight forecast while idle: {"at_ts": epoch or None, "threshold_c": ...}
    relight_forecast: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ControllerState":
        allowed = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        st = cls(**allowed)
        st.pulse_starts = [float(v) for v in st.pulse_starts]
        # v1 pending checks cannot be evaluated by the v2 method (no frozen state): dropped
        st.legacy_pending_dropped = int(st.legacy_pending_dropped or 0) + len(st.forecasts_pending or [])
        st.forecasts_pending = []
        st.forecast_errors = {str(k): float(v) for k, v in (st.forecast_errors or {}).items()}
        st.forecast_abs_max = {str(k): float(v) for k, v in (st.forecast_abs_max or {}).items()}
        st.forecast_stats = {
            str(k): {kk: float(vv) for kk, vv in dict(v).items()} for k, v in (st.forecast_stats or {}).items()
        }
        if not isinstance(st.next_event, dict):
            st.next_event = None
        if not isinstance(st.relight_forecast, dict):
            st.relight_forecast = None
        if not isinstance(st.imposed_ctx, dict):
            st.imposed_ctx = None
        return st

    def forecast_stat(self, key: str) -> dict:
        return self.forecast_stats.setdefault(key, {"n": 0.0, "cancelled": 0.0, "sum_err": 0.0, "sum_abs": 0.0})

    def clear_forecasts(self) -> None:
        """Forget the v1 cut forecast statistics (base change): pending checks, counts,
        last error and maximum error per horizon. See PredictiveCutController.clear_forecasts."""
        self.forecasts_pending = []
        self.legacy_pending_dropped = 0
        self.forecast_stats = {}
        self.forecast_errors = {}
        self.forecast_abs_max = {}
        self.forecasts_checked = 0


class CutForecasts:
    """Free-rise forecasts of the last cut, frozen at the cut (state, outdoor temperature, model
    parameters, null power) and evaluated on timestamped observations."""

    def __init__(self, horizons_s: tuple, tolerance_s: float = CUT_FORECAST_TOLERANCE_S) -> None:
        # one emission per cut: a 1 s slot never merges two cuts
        self.book = ForecastBook(tuple(horizons_s), tolerance_s, slot_s=1.0, keep_evaluated=50)
        self.params: FloorModelParams | None = None
        self._model: DiscreteModel | None = None

    @property
    def pending(self) -> list:
        return self.book.pending

    def emit(self, ts: float, x: list[float], t_ext: float, params: FloorModelParams, model: DiscreteModel) -> None:
        if not self.book.horizons:
            return
        # a relight cancels the pending ones before any new cut: all pending share one model
        self.book.cancel_all()
        self.book.last_slot = None
        self.book.emit(ts, x, 0.0, t_ext)
        self.params, self._model = params, model

    def on_observation(self, obs_ts: float, t_air: float, admissible=None) -> list:
        if not self.book.pending:
            return []
        if self._model is None and self.params is not None:
            self._model = DiscreteModel(self.params)
        if self._model is None:
            return []
        return self.book.on_observation(obs_ts, t_air, self._model, admissible)

    def cancel_all(self) -> None:
        self.book.cancel_all()

    def expire_before(self, ts: float) -> None:
        self.book.expire_before(ts)

    def evaluated(self) -> int:
        return sum(int(v.get("n", 0)) for v in self.book.stats.values())

    def clear(self) -> None:
        self.book.load(None)
        self.params = self._model = None

    def to_dict(self) -> dict:
        d = self.book.to_dict()
        d.pop("evaluated", None)
        d["params"] = None if self.params is None else self.params.to_dict()
        d["method"] = 2
        return d

    def load(self, d: dict | None) -> None:
        self.clear()
        if not isinstance(d, dict) or d.get("method") != 2:
            return
        # created by 0.4.6 with its maximum: the saved maxima cover all the evaluations
        self.book.load(d, abs_max_complete=True)
        try:
            self.params = FloorModelParams.from_dict(d["params"]) if d.get("params") else None
        except (KeyError, ValueError, TypeError):
            self.params = None
        if self.params is None:
            # pending forecasts cannot be evaluated without the model that made them
            self.book.pending = []


class PredictiveCutController:
    """Stateful controller; all timestamps are Unix seconds (wall clock, ``time.time()`` by
    default in the algorithm; the persistence debounce alone uses a monotonic clock)."""

    def __init__(
        self,
        params: FloorModelParams | None,
        config: ControllerConfig | None = None,
    ) -> None:
        self.config = config or ControllerConfig()
        self.params = params
        self.model = DiscreteModel(params) if params is not None else None
        self.observer = self.new_observer(self.model) if self.model is not None else None
        self.state = ControllerState(mode="predictive" if self.model else "fallback")
        self.cut_forecasts = CutForecasts(self.config.forecast_horizons_s)
        if self.model is None:
            self.state.last_reason = "no_model"
            self.state.fallback_reason = "no_model"

    def new_observer(self, model: DiscreteModel) -> StateObserver:
        cfg = self.config
        return StateObserver(model, cfg.observer_gain, cfg.divergence_err_c, recovery_err_c=cfg.recovery_err_c)

    # -- persistence -------------------------------------------------------

    def save_state(self) -> dict:
        return {
            "controller": self.state.to_dict(),
            "observer": self.observer.state.to_dict()
            if self.observer is not None and self.observer.state is not None
            else None,
            "cut_forecasts": self.cut_forecasts.to_dict(),
        }

    def load_state(self, d: dict | None) -> bool:
        if not d:
            return False
        try:
            self.state = ControllerState.from_dict(d.get("controller") or {})
        except (TypeError, ValueError):
            self.state = ControllerState()
            return False
        if self.observer is not None:
            self.observer.restore(d.get("observer"))
        self.cut_forecasts.load(d.get("cut_forecasts"))
        if self.model is None:
            self.state.mode = "fallback"
            self.state.fallback_reason = "no_model"
        elif self.state.mode == "fallback" and self.state.fallback_reason is None and self.state.fallback_since is not None:
            self.state.fallback_reason = "divergence_confirmed"
        return True

    # -- main entry --------------------------------------------------------

    def stop_imposed(self, ts: float, reason: str) -> bool:
        """The heater is forced off outside the controller (thermostat OFF, load shedding).

        A pulse in progress ends here: the relay opening is dated (at the end of the
        on-time of a partial last cycle if that came first), the heating state is cleared
        and the stop is marked as imposed, so that the next decision may resume the
        interrupted pulse instead of waiting for the end of the previous cycle. Without a
        pulse in progress nothing changes (the dates of the last cut stay). Returns True
        when a pulse was interrupted."""
        st = self.state
        if not st.heating:
            return False
        off = ts
        relay_still_closed = True
        if st.planned_off_ts is not None:
            off = min(ts, st.planned_off_ts)
            relay_still_closed = ts < st.planned_off_ts
        if st.last_on_ts is not None:
            off = max(off, st.last_on_ts)
        st.last_off_ts = off
        st.heating = False
        st.on_percent = 0.0
        st.planned_off_ts = None
        st.rising_since = None
        # a partial last cycle already over: the relay had opened as planned, this is the cut
        st.off_imposed = relay_still_closed
        # the context the resume will be checked against; repeated stop calls do not come here
        # (no pulse in progress), so the real stop time is kept
        st.imposed_ctx = {
            "off_ts": off,
            "setpoint": None if st.last_target_c is None else st.last_target_c - self.config.margin_c,
            "config": self._config_key(),
        } if relay_still_closed else None
        st.last_reason = reason
        return True

    def revoke_resume(self) -> None:
        """Withdraw the resume permission of an interrupted pulse: the next decision takes the
        normal relight path (thresholds, free rise, min_off, deep deficit). Used when the
        dead-sensor policy takes over."""
        st = self.state
        st.off_imposed = False
        st.imposed_ctx = None

    def _config_key(self) -> str:
        return repr(self.config)

    def _resume_allowed(self, ts: float, setpoint: float, sensor_fresh: bool) -> bool:
        """The exceptional resume of a pulse interrupted by an imposed stop: only for an interruption shorter than
        one configured cycle, with a
        fresh measurement, the same setpoint and the same control settings as at the stop.
        When the age or the context cannot be established, the normal relight path applies
        (threshold, free-rise wait, minimum off time)."""
        st, cfg = self.state, self.config
        ctx = st.imposed_ctx
        if not st.off_imposed or not isinstance(ctx, dict) or not sensor_fresh:
            return False
        off_ts, sp = ctx.get("off_ts"), ctx.get("setpoint")
        if off_ts is None or st.last_off_ts is None or abs(off_ts - st.last_off_ts) > 1e-6:
            return False
        if not 0.0 <= ts - off_ts < cfg.cycle_s:
            return False
        if sp is None or abs(sp - setpoint) > 1e-6:
            return False
        return ctx.get("config") == self._config_key()

    def observe(
        self, obs_ts: float, t_air: float, t_ext: float, segs: list | None, u_hold: float | None = None
    ) -> float | None:
        """Assimilate one sensor observation at its own timestamp (once); returns the
        innovation or None when the observation is not new. Decisions stay in ``update``."""
        if self.observer is None:
            return None
        if self.observer.state is None:
            self.observer.reset(t_air, obs_ts)
            return 0.0
        if u_hold is None:
            u_hold = self.state.on_percent
        return self.observer.assimilate(obs_ts, t_air, segs, u_hold, t_ext)

    def swap_model(self, params: FloorModelParams, observer_state: ObserverState | None) -> None:
        """Replace the model used for the predictions, keeping the decision state
        (heating, relay timing, forecasts). The observer takes ``observer_state`` when
        given (state of the candidate from its causal replay, or of the reference kept
        in parallel), otherwise it re-anchors at the next observation."""
        self.params = params
        self.model = DiscreteModel(params)
        self.observer = self.new_observer(self.model)
        if observer_state is not None:
            self.observer.state = observer_state

    def update(
        self,
        ts: float,
        t_air: float,
        t_ext: float,
        setpoint: float,
        u_applied: float | None = None,
        segs: list | None = None,
        sensor_fresh: bool = True,
    ) -> Decision:
        """Advance the observer and take a heating decision.

        Legacy path (``segs`` None): the observer is propagated with ``u_applied`` held
        (power fraction actually delivered since the last call, default the previous
        decision) and corrected on ``t_air`` here. Timestamped path (``segs`` given):
        the observations were assimilated by ``observe`` at their own time; here the
        state is only propagated to ``ts`` through the applied-power segments.
        """
        cfg = self.config
        st = self.state
        if u_applied is None:
            u_applied = st.on_percent

        peak = peak_in = None
        if self.observer is not None:
            if self.observer.state is None:
                self.observer.reset(t_air, ts)
            elif segs is None:
                # legacy path: the reading is dated at the decision by construction
                self.observer.predict(ts, u_applied, t_ext)
                self.observer.correct(ts, t_air)
                self.verify_cut_forecasts(ts, t_air)
            else:
                self.observer.propagate(ts, segs, u_applied, t_ext)
            self._update_mode(ts)
            if st.mode == "predictive":
                peak, peak_in = self.model.free_rise_peak(
                    self.observer.x, t_ext, cfg.horizon_s, cfg.predict_step_s
                )

        resume_ok = self._resume_allowed(ts, setpoint, sensor_fresh)
        if st.mode == "predictive":
            on_percent, reason = self._decide_predictive(ts, t_air, t_ext, setpoint, peak, resume_ok)
        else:
            on_percent, reason = self._decide_fallback(ts, t_air, setpoint, resume_ok)

        # safeguards whatever the mode
        held_back = None
        if on_percent > 0.0 and t_air >= setpoint + cfg.hard_cut_delta_c:
            on_percent, reason = 0.0, "hard_cut"
        if (
            on_percent > 0.0
            and self.observer is not None
            and self.observer.x[IDX_SLAB] >= cfg.slab_cut_c
        ):
            held_back, on_percent, reason = on_percent, 0.0, "slab_cut"

        was_heating = st.heating
        self._commit(ts, on_percent, reason, peak, peak_in)
        st.last_target_c = setpoint + cfg.margin_c
        if on_percent > 0.0 and not was_heating:
            # a relight voids the free-rise forecasts (counted as cancelled)
            self.cut_forecasts.cancel_all()
        if was_heating and on_percent == 0.0 and self.observer is not None and st.mode == "predictive":
            self._schedule_forecasts(ts, t_ext)
        self._forecast_next_event(ts, t_air, t_ext, setpoint, peak, peak_in)
        return Decision(on_percent, reason, peak, peak_in, st.mode, held_back)

    # -- next event (display only) -------------------------------------------

    def _forecast_next_event(
        self, ts: float, t_air: float, t_ext: float, setpoint: float,
        peak: float | None, peak_in: float | None,
    ) -> None:
        """Model estimate of what happens next, published for the user panel.

        It never feeds a decision: the decisions keep being taken at each cycle
        on the corrected state."""
        cfg, st = self.config, self.state
        st.next_event = {"kind": None, "at_ts": None, "temp_c": None}
        st.relight_forecast = None
        if st.mode != "predictive" or self.observer is None or self.observer.state is None:
            return
        target = setpoint + cfg.margin_c
        if st.heating:
            if st.on_percent < 1.0:
                # partial last cycle: the cut is at the end of its on-time
                at = ts + st.on_percent * cfg.cycle_s
            else:
                d = self.time_to_cut_s(t_ext, target)
                at = None if d is None else ts + d
                if at is not None and st.last_on_ts is not None:
                    at = max(at, st.last_on_ts + cfg.min_on_s)
            st.next_event = {"kind": "cut", "at_ts": at, "temp_c": target}
            return
        threshold = setpoint - cfg.relight_delta_c
        rising = (
            peak is not None and peak_in is not None and peak_in > 0.0
            and peak - t_air >= cfg.rising_min_gain_c
        )
        # the relight rule waits for the end of a rise only when that rise reaches the threshold
        wait_s = peak_in if rising and peak >= threshold else 0.0
        relight_at = self._relight_time(ts, t_ext, setpoint, wait_s)
        st.relight_forecast = {"at_ts": relight_at, "threshold_c": threshold}
        if rising:
            st.next_event = {"kind": "peak", "at_ts": ts + peak_in, "temp_c": peak}
        else:
            st.next_event = {"kind": "relight", "at_ts": relight_at, "temp_c": threshold}

    def time_to_cut_s(self, t_ext: float, target: float) -> float | None:
        """Seconds of full power from the current estimate until the predicted
        free-rise peak reaches ``target`` (linear interpolation between model
        steps); 0 when it already does, None beyond ``horizon_s``."""
        cfg = self.config
        z = list(self.observer.x)
        pk, _ = self.model.free_rise_peak(z, t_ext, cfg.horizon_s, cfg.predict_step_s)
        if pk >= target:
            return 0.0
        t, step = 0.0, cfg.predict_step_s
        while t < cfg.horizon_s:
            z = self.model.step(z, 1.0, t_ext, step)
            nxt, _ = self.model.free_rise_peak(z, t_ext, cfg.horizon_s, step)
            if nxt >= target:
                frac = (target - pk) / (nxt - pk) if nxt > pk else 1.0
                return t + step * min(1.0, max(0.0, frac))
            pk = nxt
            t += step
        return None

    def _relight_time(self, ts: float, t_ext: float, setpoint: float, rise_s: float) -> float | None:
        """Epoch at which the relight rule is expected to fire, None beyond
        ``relight_horizon_s``: free decay simulated with the heater off until
        the air is at or below setpoint - relight_delta after the free rise,
        then the minimum off time (waived in deep deficit), and the bound of
        the rising wait."""
        cfg, st = self.config, self.state
        threshold = setpoint - cfg.relight_delta_c
        z = list(self.observer.x)
        t, step = 0.0, cfg.predict_step_s
        while not (t >= rise_s and z[IDX_AIR] <= threshold):
            if t >= cfg.relight_horizon_s:
                return None
            z = self.model.step(z, 0.0, t_ext, step)
            t += step
        at = ts + t
        if st.rising_since is not None and rise_s > 0.0:
            at = min(at, max(ts, st.rising_since + cfg.rising_max_s))
        if st.last_off_ts is not None and z[IDX_AIR] > setpoint - cfg.deep_deficit_c:
            at = max(at, st.last_off_ts + cfg.min_off_s)
        return at

    # -- forecast verification ---------------------------------------------

    def _schedule_forecasts(self, ts: float, t_ext: float) -> None:
        """At a cut, freeze the free-rise forecast (state, outdoor temperature, model, null
        power) for its checks at each horizon. Horizons count from the decision that records
        the cut, as before 0.4.6."""
        self.cut_forecasts.emit(ts, list(self.observer.x), t_ext, self.params, self.model)

    def verify_cut_forecasts(self, obs_ts: float, t_air: float, admissible=None) -> list:
        """Evaluate the due cut forecasts on one timestamped observation: a due time is
        evaluated by the first observation within ``CUT_FORECAST_TOLERANCE_S`` of it, the
        forecast propagated to that observation's time; past the tolerance without one it is
        counted as not evaluable. ``admissible(origin, obs_ts, u)`` may refuse the window
        (unknown or different applied power, exclusion). No interpolation, no effect on the
        decisions."""
        return self.cut_forecasts.on_observation(obs_ts, t_air, admissible)

    def cancel_cut_forecasts(self) -> None:
        """Inactive period (thermostat off, load shedding, temperature lost): void."""
        self.cut_forecasts.cancel_all()

    def clear_forecasts(self) -> None:
        """Base change: forget the cut forecasts of both methods and their statistics."""
        self.state.clear_forecasts()
        self.cut_forecasts.clear()

    def forecast_summary(self) -> dict:
        """Per horizon (method v2): evaluated, cancelled, not evaluable, mean bias, mean
        absolute error, maximum absolute error and last error (degC)."""
        return self.cut_forecasts.book.summary()

    def legacy_forecast_summary(self) -> dict | None:
        """Statistics of the v1 method (before 0.4.6), frozen; None when there are none."""
        if not self.state.forecast_stats:
            return None
        out = {}
        for key, stat in sorted(self.state.forecast_stats.items()):
            n = int(stat["n"])
            out[key] = {
                "evaluated": n,
                "cancelled": int(stat["cancelled"]),
                "bias_c": round(stat["sum_err"] / n, 3) if n else None,
                "mae_c": round(stat["sum_abs"] / n, 3) if n else None,
                "abs_max_c": round(self.state.forecast_abs_max.get(key, 0.0), 3) if n else None,
                "last_c": round(self.state.forecast_errors[key], 3) if key in self.state.forecast_errors else None,
            }
        return out

    # -- internals ---------------------------------------------------------

    def _update_mode(self, ts: float) -> None:
        """Fallback on a *confirmed* divergence, back to predictive on a confirmed recovery:
        both are runs of new observations (see observer.py). A decision without new
        observation, or the reset of the observer at the fallback, proves nothing."""
        cfg, st, obs = self.config, self.state, self.observer
        if st.mode == "predictive":
            if obs.divergence_confirmed(cfg.divergence_hold_s):
                st.mode = "fallback"
                st.fallback_since = ts
                st.fallback_reason = "divergence_confirmed"
                st.recovered_since = None
                # re-anchor the unmeasured states: the current estimate is wrong
                obs.reset(obs.x[IDX_AIR], ts)
        elif obs.recovery_confirmed(cfg.recovery_hold_s):
            st.mode = "predictive"
            st.fallback_since = None
            st.fallback_reason = None
            st.recovered_since = None

    def interrupt_persistence(self) -> None:
        """Inactive period: the divergence and recovery runs restart at the next observation."""
        if self.observer is not None:
            self.observer.interrupt_runs()

    def pending_deadline(self, ts: float, tolerance_s: float) -> float | None:
        """End of the minimum duration that constrains the decision taken at ``ts``, when it
        falls within ``tolerance_s`` after ``ts``.

        While heating at full power the minimum on time (``min_on_s`` from the pulse start)
        decides whether the cut or the partial last cycle may be taken; while idle the minimum
        off time (``min_off_s`` from the cut) decides whether the relight may be taken. A
        decision a fraction of a second before such a deadline would hold the current state
        for a whole cycle: the caller defers it to the deadline instead. Only the predictive
        rules have these durations; None otherwise."""
        st, cfg = self.state, self.config
        if self.model is None or st.mode != "predictive":
            return None
        if st.heating:
            if st.on_percent < 1.0 or st.last_on_ts is None:
                return None  # a partial last cycle does not depend on the minimum on time
            deadline = st.last_on_ts + cfg.min_on_s
        else:
            if st.last_off_ts is None:
                return None
            deadline = st.last_off_ts + cfg.min_off_s
        return deadline if ts < deadline <= ts + tolerance_s else None

    def _min_on_elapsed(self, ts: float) -> bool:
        st = self.state
        return st.last_on_ts is None or ts - st.last_on_ts >= self.config.min_on_s

    def _min_off_elapsed(self, ts: float) -> bool:
        st = self.state
        return st.last_off_ts is None or ts - st.last_off_ts >= self.config.min_off_s

    def _decide_predictive(
        self, ts: float, t_air: float, t_ext: float, setpoint: float, peak: float | None,
        resume_ok: bool = False,
    ) -> tuple[float, str]:
        cfg, st = self.config, self.state
        target = setpoint + cfg.margin_c
        if st.heating:
            if peak is not None and peak >= target:
                if self._min_on_elapsed(ts):
                    return 0.0, "cut_peak"
                return 1.0, "min_on_hold"
            if cfg.partial_pulse and self._min_on_elapsed(ts) and st.on_percent >= 1.0:
                frac = self._final_pulse_fraction(t_ext, target)
                if frac is not None:
                    if frac * cfg.cycle_s < cfg.min_partial_s:
                        return 0.0, "cut_peak"
                    return frac, "cut_partial"
            if st.on_percent < 1.0:
                # a partial cycle was the planned last one: finish the pulse
                return 0.0, "cut_peak"
            return 1.0, "heating"
        # idle
        if resume_ok and peak is not None:
            # continuation of a pulse interrupted by an imposed stop shorter than one cycle:
            # the end-of-heating rule it was running on decides (cut, final fraction or full
            # cycle), not the relight rule. This is the only exception to min_off.
            return self._resume_decision(t_ext, target, peak)
        if t_air <= setpoint - cfg.relight_delta_c:
            if self._rising(ts, t_air, setpoint, peak):
                return 0.0, "rising"
            if self._min_off_elapsed(ts):
                return 1.0, "relight"
            if t_air <= setpoint - cfg.deep_deficit_c:
                return 1.0, "relight_deficit"
            return 0.0, "min_off_hold"
        return 0.0, "idle"

    def _resume_decision(self, t_ext: float, target: float, peak: float) -> tuple[float, str]:
        """Predictive end of heating applied to the interrupted pulse: nothing when the
        predicted free-rise peak already reaches the target, a final fraction when one cycle
        would overshoot, otherwise one more full cycle (new start date, min_on applies)."""
        cfg = self.config
        if peak >= target:
            return 0.0, "resume_not_needed"
        if cfg.partial_pulse:
            frac = self._final_pulse_fraction(t_ext, target)
            if frac is not None:
                if frac * cfg.cycle_s < cfg.min_partial_s:
                    return 0.0, "resume_not_needed"
                return frac, "resume_partial"
        return 1.0, "resume"

    def _rising(self, ts: float, t_air: float, setpoint: float, peak: float | None) -> bool:
        """True while the free rise in progress is predicted to reach the relight
        threshold by itself: relighting now would only add to the coming peak.
        A rise means a peak at least ``rising_min_gain_c`` above the current air:
        an air sitting exactly on the threshold while falling (peak == air, test room
        03/11 23:17 and 04:17) is not one. The wait is bounded by ``rising_max_s``
        and cleared otherwise."""
        cfg, st = self.config, self.state
        if (
            not cfg.relight_peak_check
            or peak is None
            or peak < setpoint - cfg.relight_delta_c
            or peak - t_air < cfg.rising_min_gain_c
        ):
            st.rising_since = None
            return False
        if st.rising_since is None:
            st.rising_since = ts
        if ts - st.rising_since >= cfg.rising_max_s:
            return False
        return True

    def _final_pulse_fraction(self, t_ext: float, target: float) -> float | None:
        """Fraction of the coming cycle at full power whose predicted peak hits
        ``target``; None when a full cycle still leaves the peak below target."""
        cfg = self.config
        x = self.observer.x
        full, _ = self.model.peak_after_pulse(x, t_ext, 1.0, cfg.cycle_s, cfg.horizon_s, cfg.predict_step_s)
        if full < target:
            return None
        lo, hi = 0.0, 1.0
        for _ in range(12):
            mid = 0.5 * (lo + hi)
            pk, _ = self.model.peak_after_pulse(x, t_ext, 1.0, mid * cfg.cycle_s, cfg.horizon_s, cfg.predict_step_s)
            if pk >= target:
                hi = mid
            else:
                lo = mid
        return lo

    def _decide_fallback(self, ts: float, t_air: float, setpoint: float, resume_ok: bool = False) -> tuple[float, str]:
        cfg, st = self.config, self.state
        if st.heating:
            if t_air >= setpoint + cfg.fallback_hi_c:
                return 0.0, "fallback_cut"
            return 1.0, "fallback_heating"
        if resume_ok and t_air < setpoint + cfg.fallback_hi_c:
            return 1.0, "fallback_resume"
        if t_air <= setpoint - cfg.fallback_lo_c:
            return 1.0, "fallback_relight"
        return 0.0, "fallback_idle"

    def _commit(
        self, ts: float, on_percent: float, reason: str, peak: float | None, peak_in: float | None
    ) -> None:
        st = self.state
        heating = on_percent > 0.0
        if heating:
            st.rising_since = None
        if heating and not st.heating:
            st.last_on_ts = ts
            st.pulse_starts.append(ts)
            cutoff = ts - 86400.0
            st.pulse_starts = [t for t in st.pulse_starts if t >= cutoff]
        elif st.heating and not heating:
            # the relay opened at the end of the on-time of a partial last cycle,
            # not at this decision: date the cut there (min off, forecasts, panel)
            off = ts
            if st.planned_off_ts is not None:
                off = min(ts, st.planned_off_ts)
                if st.last_on_ts is not None:
                    off = max(off, st.last_on_ts)
            st.last_off_ts = off
        if heating and on_percent < 1.0:
            st.planned_off_ts = ts + on_percent * self.config.cycle_s
        else:
            st.planned_off_ts = None
        st.heating = heating
        st.on_percent = on_percent
        # the first decision after an imposed stop settles it: resumed, or over (a cut)
        st.off_imposed = False
        st.imposed_ctx = None
        st.last_reason = reason
        st.last_peak_c = peak
        st.last_peak_in_s = peak_in

    # -- diagnostics -------------------------------------------------------

    @staticmethod
    def _event_view(ev: dict | None, ts: float) -> dict:
        ev = ev or {}
        at = ev.get("at_ts")
        temp = ev.get("temp_c")
        return {
            "kind": ev.get("kind"),
            "at_iso": iso_utc(at),
            "in_min": None if at is None else round((at - ts) / 60.0, 1),
            "temp_c": None if temp is None else round(temp, 2),
        }

    @staticmethod
    def _relight_view(rf: dict | None, ts: float) -> dict | None:
        if rf is None:
            return None
        at = rf.get("at_ts")
        thr = rf.get("threshold_c")
        return {
            "at_iso": iso_utc(at),
            "in_min": None if at is None else round((at - ts) / 60.0, 1),
            "threshold_c": None if thr is None else round(thr, 2),
        }

    def pulses_last_24h(self, ts: float) -> int:
        return sum(1 for t in self.state.pulse_starts if t >= ts - 86400.0)

    def diagnostics(self, ts: float) -> dict:
        st = self.state
        peak_margin = (
            None if st.last_peak_c is None or st.last_target_c is None
            else round(st.last_peak_c - st.last_target_c, 3)
        )
        out = {
            "mode": st.mode,
            "fallback_reason": st.fallback_reason if st.mode == "fallback" else None,
            "heating": st.heating,
            "on_percent": st.on_percent,
            "last_reason": st.last_reason,
            "predicted_peak_c": None if st.last_peak_c is None else round(st.last_peak_c, 3),
            "predicted_peak_in_min": None
            if st.last_peak_in_s is None
            else round(st.last_peak_in_s / 60.0, 1),
            "pulses_24h": self.pulses_last_24h(ts),
            "forecasts": self.forecast_summary(),
            "forecasts_method": CUT_FORECAST_METHOD,
            "forecasts_checked": self.cut_forecasts.evaluated(),
            "forecasts_pending": len(self.cut_forecasts.pending),
            # statistics of the method used before 0.4.6, not comparable with the above
            "forecasts_legacy_v1": None if self.legacy_forecast_summary() is None and not st.legacy_pending_dropped else {
                "horizons": self.legacy_forecast_summary(),
                "checked": st.forecasts_checked,
                "pending_dropped": st.legacy_pending_dropped,
            },
            "last_on_ts": st.last_on_ts,
            "last_off_ts": st.last_off_ts,
            "rising_since": st.rising_since,
            "last_on_iso": iso_utc(st.last_on_ts),
            "last_off_iso": iso_utc(st.last_off_ts),
            "rising_since_iso": iso_utc(st.rising_since),
            "peak_target_c": None if st.last_target_c is None else round(st.last_target_c, 3),
            "peak_margin_c": peak_margin,
            "next_event": self._event_view(st.next_event, ts),
            "relight_forecast": self._relight_view(st.relight_forecast, ts),
            "model": "loaded" if self.model is not None else "missing",
        }
        if self.observer is not None and self.observer.state is not None:
            x = self.observer.x
            ob = self.observer.state
            out.update(
                {
                    "t_slab_est_c": round(x[IDX_SLAB], 3),
                    "t_air_est_c": round(x[IDX_AIR], 3),
                    "t_wall_est_c": round(x[IDX_WALL], 3),
                    "innovation_c": round(ob.innovation, 3),
                    # observer bookkeeping since the last reset: number of corrections,
                    # sum of innovations, and the energy the corrections moved into the
                    # states per node (kWh, negative when the model ran too hot). These
                    # feed the balance E_elec + E_corr = E_losses + dE_stored.
                    "corrections": ob.corrections,
                    "innovation_sum_c": round(ob.innovation_sum, 3),
                    "correction_energy_kwh": {k: round(v, 3) for k, v in ob.correction_energy_kwh.items()},
                    # runs of observations behind the fallback and the recovery
                    "divergence": {
                        "observations": ob.diverged_obs,
                        "since_iso": iso_utc(ob.diverged_since),
                        "last_iso": iso_utc(ob.diverged_last_ts),
                        "span_min": round(self.observer.diverged_for_s() / 60.0, 1),
                        "confirmed": self.observer.divergence_confirmed(self.config.divergence_hold_s),
                    },
                    "recovery": {
                        "observations": ob.coherent_obs,
                        "since_iso": iso_utc(ob.coherent_since),
                        "confirmed": self.observer.recovery_confirmed(self.config.recovery_hold_s),
                    } if st.mode == "fallback" else None,
                }
            )
        return out


def iso_utc(ts: float | None) -> str | None:
    """Epoch seconds as an offset-aware ISO string (UTC), None when unknown."""
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None
