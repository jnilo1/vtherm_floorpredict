"""State observer for the 3R3C model.

Between two ticks the model is propagated with the power actually applied
(piecewise, from the scheduler receipts); at each new sensor observation the
air state is reset to the measurement (gain 1) and the two unmeasured states
(slab, walls) are nudged in the same direction with a small gain. Each
observation is assimilated once, at its own timestamp: an observation that
arrives after the state has already been propagated past it is handled by
rewinding to the checkpoint kept at the previous assimilation (exact in the
linear model). The innovation history feeds a divergence detector used by the
controller to fall back to plain hysteresis.

Divergence and recovery are properties of the observations, not of the elapsed time: a run of consecutive new
observations whose innovation stays above
(divergence) or within (recovery) the threshold, interrupted by an observation on the other
side, by an interval longer than ``STALE_SENSOR_S`` between two of them (the sensor freshness
policy) or by an inactive period. The run is confirmed when it holds at least two
observations and covers the hold duration from its first to its last observation. The
absence of a measurement confirms nothing; a reset of the observer starts empty runs.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import IDX_AIR, IDX_SLAB, IDX_WALL, N_STATES, DiscreteModel

# a sensor older than this is stale (freshness policy of the learning and of the persistence
# proofs; VTherm's own safety delay is separate)
STALE_SENSOR_S = 90 * 60.0
INIT_SLAB_OFFSET = 1.5
INIT_WALL_OFFSET = -3.0

Segment = tuple[float, float, float, bool]  # (from_ts, to_ts, u, known)


@dataclass
class ObserverState:
    x: list[float]
    last_ts: float | None = None
    innovation: float = 0.0
    diverged_since: float | None = None
    corrections: int = 0
    innovation_sum: float = 0.0
    # energy moved into each state by the corrections (kWh), per node
    correction_energy_kwh: dict = field(default_factory=lambda: {"slab": 0.0, "air": 0.0, "wall": 0.0})
    # timestamp of the last assimilated observation, and the state right after that
    # assimilation (checkpoint used to rewind for a late observation)
    last_obs_ts: float | None = None
    checkpoint: list[float] | None = None
    # observations refused: already assimilated / out of order, or too old to rewind
    obs_ignored: int = 0
    unknown_input_s: float = 0.0
    # divergence run (|innovation| > divergence threshold): observations, last one
    diverged_obs: int = 0
    diverged_last_ts: float | None = None
    # recovery run (|innovation| <= recovery threshold)
    coherent_since: float | None = None
    coherent_last_ts: float | None = None
    coherent_obs: int = 0

    def to_dict(self) -> dict:
        return {
            "x": list(self.x),
            "last_ts": self.last_ts,
            "innovation": self.innovation,
            "diverged_since": self.diverged_since,
            "corrections": self.corrections,
            "innovation_sum": self.innovation_sum,
            "correction_energy_kwh": dict(self.correction_energy_kwh),
            "last_obs_ts": self.last_obs_ts,
            "checkpoint": None if self.checkpoint is None else list(self.checkpoint),
            "obs_ignored": self.obs_ignored,
            "unknown_input_s": self.unknown_input_s,
            "diverged_obs": self.diverged_obs,
            "diverged_last_ts": self.diverged_last_ts,
            "coherent_since": self.coherent_since,
            "coherent_last_ts": self.coherent_last_ts,
            "coherent_obs": self.coherent_obs,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ObserverState":
        x = [float(v) for v in d["x"]]
        if len(x) != N_STATES:
            raise ValueError("bad state length")
        cp = d.get("checkpoint")
        diverged_since = d.get("diverged_since")
        if "diverged_obs" in d:
            div_obs, div_last = int(d.get("diverged_obs") or 0), d.get("diverged_last_ts")
        else:
            # saved before 0.4.6: a run start without its count is one observation, never a proof
            div_obs, div_last = (1, diverged_since) if diverged_since is not None else (0, None)
        return cls(
            x=x,
            last_ts=d.get("last_ts"),
            innovation=float(d.get("innovation", 0.0)),
            diverged_since=diverged_since,
            corrections=int(d.get("corrections", 0)),
            innovation_sum=float(d.get("innovation_sum", 0.0)),
            correction_energy_kwh={
                k: float((d.get("correction_energy_kwh") or {}).get(k, 0.0)) for k in ("slab", "air", "wall")
            },
            last_obs_ts=d.get("last_obs_ts"),
            checkpoint=None if not cp else [float(v) for v in cp],
            obs_ignored=int(d.get("obs_ignored", 0)),
            unknown_input_s=float(d.get("unknown_input_s", 0.0)),
            diverged_obs=div_obs,
            diverged_last_ts=div_last,
            coherent_since=d.get("coherent_since"),
            coherent_last_ts=d.get("coherent_last_ts"),
            coherent_obs=int(d.get("coherent_obs") or 0),
        )


class StateObserver:
    """Predict/correct observer. Timestamps are Unix seconds (wall clock)."""

    def __init__(
        self,
        model: DiscreteModel,
        gain_unmeasured: float = 0.15,
        divergence_err_c: float = 0.5,
        max_step_s: float = 1800.0,
        recovery_err_c: float = 0.2,
        continuity_s: float = STALE_SENSOR_S,
    ) -> None:
        self.model = model
        self.gain = gain_unmeasured
        self.divergence_err_c = divergence_err_c
        self.recovery_err_c = recovery_err_c
        self.continuity_s = continuity_s
        self.max_step_s = max_step_s
        self.state: ObserverState | None = None

    # -- lifecycle ---------------------------------------------------------

    def reset(self, t_air: float, ts: float) -> ObserverState:
        x = [0.0] * N_STATES
        x[IDX_SLAB] = t_air + INIT_SLAB_OFFSET
        x[IDX_AIR] = t_air
        x[IDX_WALL] = t_air + INIT_WALL_OFFSET
        self.state = ObserverState(x=x, last_ts=ts, last_obs_ts=ts, checkpoint=list(x))
        return self.state

    def restore(self, d: dict | None) -> bool:
        if not d:
            return False
        try:
            self.state = ObserverState.from_dict(d)
        except (KeyError, ValueError, TypeError):
            self.state = None
            return False
        return True

    def clone_state(self) -> ObserverState | None:
        return None if self.state is None else ObserverState.from_dict(self.state.to_dict())

    @property
    def x(self) -> list[float]:
        if self.state is None:
            raise RuntimeError("observer not initialised")
        return self.state.x

    # -- propagation ---------------------------------------------------------

    def _advance(self, x: list[float], t0: float, t1: float, u: float, t_ext: float) -> list[float]:
        dt = t1 - t0
        while dt > 1e-9:
            step = min(dt, self.max_step_s)
            x = self.model.step(x, u, t_ext, step)
            dt -= step
        return x

    def _run(self, x: list[float], t0: float, t1: float, segs: list[Segment] | None, u_hold: float, t_ext: float) -> tuple[list[float], float]:
        """Propagate x from t0 to t1 through ``segs`` (``u_hold`` where no segment applies).
        Returns (state, seconds with unknown input)."""
        if t1 <= t0:
            return x, 0.0
        unknown = 0.0
        t = t0
        if segs:
            for a, b, u, known in segs:
                a, b = max(a, t0), min(b, t1)
                if b <= a:
                    continue
                if a > t:
                    x = self._advance(x, t, a, u_hold, t_ext)
                    unknown += a - t
                x = self._advance(x, a, b, u, t_ext)
                if not known:
                    unknown += b - a
                t = b
        if t < t1:
            x = self._advance(x, t, t1, u_hold, t_ext)
            if segs is not None:
                unknown += t1 - t
        return x, unknown

    def predict(self, ts: float, u_applied: float, t_ext: float) -> None:
        """Propagate from the last tick to ``ts`` with ``u_applied`` held (legacy path)."""
        self.propagate(ts, None, u_applied, t_ext)

    def propagate(self, ts: float, segs: list[Segment] | None, u_hold: float, t_ext: float) -> None:
        """Propagate from the last tick to ``ts`` through the applied-power segments."""
        st = self.state
        if st is None:
            raise RuntimeError("observer not initialised")
        if st.last_ts is None:
            st.last_ts = ts
            return
        if ts <= st.last_ts:
            # clock went backwards (restart): no-op on the state, keep the new time
            st.last_ts = ts
            return
        t0 = st.last_ts
        # Long gaps (restart) are capped: the information is lost anyway and
        # the next observation re-anchors the air state.
        if ts - t0 > self.max_step_s * 8:
            t0 = ts - self.max_step_s * 8
            st.unknown_input_s += t0 - st.last_ts
        st.x, unk = self._run(st.x, t0, ts, segs, u_hold, t_ext)
        st.unknown_input_s += unk
        st.last_ts = ts

    def peek(self, ts: float, segs: list[Segment] | None, u_hold: float, t_ext: float) -> list[float] | None:
        """State estimated at ``ts`` through the applied-power segments, without changing the
        observer (same propagation and gap cap as ``propagate``). None before initialisation."""
        st = self.state
        if st is None or st.x is None:
            return None
        if st.last_ts is None or ts <= st.last_ts:
            return list(st.x)
        t0 = max(st.last_ts, ts - self.max_step_s * 8)
        x, _unk = self._run(list(st.x), t0, ts, segs, u_hold, t_ext)
        return x

    # -- assimilation -----------------------------------------------------------

    def assimilate(
        self,
        obs_ts: float,
        t_air: float,
        segs: list[Segment] | None,
        u_hold: float,
        t_ext: float,
    ) -> float | None:
        """Assimilate one observation at its own timestamp, once.

        Returns the innovation, or None when the observation is not new (same or
        older timestamp than the last assimilated one) or too old to rewind to.
        If the state is already past ``obs_ts``, the observer rewinds to the
        checkpoint of the previous assimilation, corrects at ``obs_ts`` and
        re-propagates to its previous time with the same segments.
        """
        st = self.state
        if st is None:
            raise RuntimeError("observer not initialised")
        if st.last_obs_ts is not None and obs_ts <= st.last_obs_ts:
            st.obs_ignored += 1
            return None
        if st.last_ts is None:
            st.last_ts = obs_ts
        if obs_ts >= st.last_ts:
            self.propagate(obs_ts, segs, u_hold, t_ext)
            err = self.correct(obs_ts, t_air)
            return err
        # late observation: rewind to the checkpoint if it precedes the observation
        if st.checkpoint is None or st.last_obs_ts is None or st.last_obs_ts > obs_ts:
            st.obs_ignored += 1
            return None
        now_ts = st.last_ts
        x, unk = self._run(list(st.checkpoint), st.last_obs_ts, obs_ts, segs, u_hold, t_ext)
        st.x, st.last_ts = x, obs_ts
        err = self.correct(obs_ts, t_air)
        st.x, _ = self._run(st.x, obs_ts, now_ts, segs, u_hold, t_ext)
        st.last_ts = now_ts
        st.unknown_input_s += unk
        return err

    def correct(self, ts: float, t_air: float) -> float:
        """Re-anchor on the measured air temperature; returns the innovation."""
        st = self.state
        if st is None:
            raise RuntimeError("observer not initialised")
        err = t_air - st.x[IDX_AIR]
        st.x[IDX_SLAB] += self.gain * err
        st.x[IDX_WALL] += self.gain * err
        st.x[IDX_AIR] = t_air
        st.innovation = err
        st.innovation_sum += err
        st.corrections += 1
        st.last_obs_ts = ts
        st.checkpoint = list(st.x)
        p = self.model.params
        k = 1.0 / 3600.0  # kJ -> kWh
        st.correction_energy_kwh["slab"] += self.gain * err * p.C_s * k
        st.correction_energy_kwh["air"] += err * p.C_a * k
        st.correction_energy_kwh["wall"] += self.gain * err * p.C_w * k
        self._update_runs(ts, err)
        return err

    def _update_runs(self, ts: float, err: float) -> None:
        st = self.state
        if abs(err) > self.divergence_err_c:
            if st.diverged_since is None or st.diverged_last_ts is None or ts - st.diverged_last_ts > self.continuity_s:
                st.diverged_since, st.diverged_obs = ts, 1
            else:
                st.diverged_obs += 1
            st.diverged_last_ts = ts
        else:
            # an observation that restores the coherence ends the divergence run
            st.diverged_since, st.diverged_obs, st.diverged_last_ts = None, 0, None
        if abs(err) <= self.recovery_err_c:
            if st.coherent_since is None or st.coherent_last_ts is None or ts - st.coherent_last_ts > self.continuity_s:
                st.coherent_since, st.coherent_obs = ts, 1
            else:
                st.coherent_obs += 1
            st.coherent_last_ts = ts
        else:
            st.coherent_since, st.coherent_obs, st.coherent_last_ts = None, 0, None

    def interrupt_runs(self) -> None:
        """An inactive period (thermostat off, load shedding, temperature lost) interrupts the
        proof of persistence of both runs: the next observation starts new ones."""
        st = self.state
        if st is None:
            return
        st.diverged_since, st.diverged_obs, st.diverged_last_ts = None, 0, None
        st.coherent_since, st.coherent_obs, st.coherent_last_ts = None, 0, None

    def diverged_for_s(self, ts: float | None = None) -> float:
        """Span of the divergence run between its first and last observations (seconds); 0
        while it holds fewer than two observations. ``ts`` is ignored: the time elapsed since
        the last observation is not evidence."""
        del ts
        st = self.state
        if st is None or st.diverged_since is None or st.diverged_obs < 2 or st.diverged_last_ts is None:
            return 0.0
        return max(0.0, st.diverged_last_ts - st.diverged_since)

    def divergence_confirmed(self, hold_s: float) -> bool:
        st = self.state
        return st is not None and st.diverged_obs >= 2 and self.diverged_for_s() >= hold_s

    def recovery_confirmed(self, hold_s: float) -> bool:
        st = self.state
        if st is None or st.coherent_since is None or st.coherent_last_ts is None or st.coherent_obs < 2:
            return False
        return st.coherent_last_ts - st.coherent_since >= hold_s
