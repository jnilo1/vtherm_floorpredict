"""Model manager: prior, learned multipliers, candidate in validation and its reference.

Orchestrates the learning around the controller:

* every new observation is assimilated once, at its timestamp, by the commanding
  observer (in the controller) and, while a candidate is in validation, by the
  reference observer of the last validated set, fed with the same observations and
  the same applied-power segments;
* at each decision both models emit frozen forecasts (same slot, same scenario);
  the errors evaluated on the same later observations are paired, only over windows
  whose applied power is fully known and free of exclusions;
* OFF, load shedding and an unknown temperature are inactive periods: pending
  forecasts are cancelled, the period is excluded from the buffer and from the
  episodes;
* a rise of the air that the floor cannot explain (``external_heat.py``) is excluded too, from
  its start to its end; what was counted before it was recognised stays counted;
* a proposal is computed on an immutable snapshot (off the event loop) and applied
  on the loop only if nothing changed meanwhile (generation counter, not heating,
  same conditions); it activates a provisional candidate, validated by the paired
  comparison on enough future episodes, rolled back when worse, on a grave alert,
  on a fallback, or when the validation stays impossible for too long. Learning
  never changes a heating decision.
"""
from __future__ import annotations

from .controller import CUT_FORECAST_GAP_TOL_S, CUT_FORECAST_MAX_ON_S, iso_utc
from .external_heat import ExternalHeatWatch
from .forecasts import ForecastBook, PairedErrors, horizon_key
from .learning import SEQ_IDLE_MAX_S, PRIOR_SOURCE, Learner, LearningConfig, LearningState, Multipliers, restitution_status
from .model import PRIOR_VERSION, DiscreteModel, FloorModelParams
from .observer import STALE_SENSOR_S, ObserverState, StateObserver  # noqa: F401  (STALE_SENSOR_S re-exported)
from .service import ServiceMonitor, direction_of
from .texts import mult, num, rel, tr

# a gap without decision longer than this (stop, restart) ends like an initial warm-up
LONG_GAP_S = 6 * 3600.0
SCENARIO_TOL = 0.05  # realised mean power may differ from the frozen scenario by this much


def _new_episode() -> dict:
    # "id": identity of the tracked episode ("pulse:<start>" or "cut:<cut>"), persisted
    return {"id": None, "cut_ts": None, "idle_obs": [], "idle_vals": [], "idle_done": False, "idle_broken": False, "pulse_ts": None,
            "pulse_obs": 0, "pulse_done": False, "pulse_len_s": None, "excluded": False}


_EPISODE_NUM = ("cut_ts", "pulse_ts", "pulse_len_s")
_EPISODE_BOOL = ("idle_done", "idle_broken", "pulse_done", "excluded")


def _valid_episode(ep, last_event: float | None, last_reading: float) -> dict | None:
    """A persisted episode, checked: types, chronology, no cut nor pulse after ``last_event`` (the
    last event before the stop: both are decisions), no reading after ``last_reading`` (the save).
    Readings later than the last event are normal: the room goes on being measured between two
    decisions. None when the episode cannot be trusted."""
    if not isinstance(ep, dict):
        return None
    out = _new_episode()
    try:
        for k in _EPISODE_NUM:
            v = ep.get(k)
            out[k] = None if v is None else float(v)
        for k in _EPISODE_BOOL:
            out[k] = bool(ep.get(k, False))
        out["pulse_obs"] = int(ep.get("pulse_obs", 0))
        out["idle_obs"] = [float(t) for t in ep.get("idle_obs") or []]
        out["idle_vals"] = [float(v) for v in ep.get("idle_vals") or []]
        out["id"] = None if ep.get("id") is None else str(ep["id"])
    except (TypeError, ValueError):
        return None
    if len(out["idle_obs"]) != len(out["idle_vals"]) or out["idle_obs"] != sorted(out["idle_obs"]):
        return None
    decided = [t for t in (out["cut_ts"], out["pulse_ts"]) if t is not None]
    if last_event is not None and any(t > last_event + 1.0 for t in decided):
        return None
    if any(t > last_reading + 1.0 for t in decided + out["idle_obs"]):
        return None
    if out["cut_ts"] is not None and any(t < out["cut_ts"] for t in out["idle_obs"]):
        return None
    return out


class ModelManager:
    def __init__(self, prior: FloorModelParams, cfg: LearningConfig, controller, prior_source: str = PRIOR_SOURCE) -> None:
        self.prior = prior
        self._base_id: str | None = None
        self.prior_source = prior_source
        self.cfg = cfg
        self.controller = controller
        self.learner = Learner(prior, cfg, controller.config.observer_gain)
        self.book = self._book()
        self.book_ref = self._book()
        self.pairs = PairedErrors()
        self.ref_model: DiscreteModel | None = None
        self.ref_obs: StateObserver | None = None
        self.last_scenario_u: float | None = None
        self.last_decision_ts: float | None = None
        self.last_event_ts: float | None = None   # last decision or inactive notification
        self.inactive_kind: str | None = None
        self.ep = _new_episode()
        # "overshoot": readings above setpoint + 0.5; "dip": 30 min
        # periods under setpoint - 0.5; "*_events": excursions, one per continuous episode
        self.alerts = {"overshoot": 0, "dip": 0, "hard_cut": 0, "fallback": 0, "overshoot_events": 0, "dip_events": 0}
        # excursion in progress per kind: {"id", "start_ts", "max_c", "max_ts", "last_ts", "readings", "setpoint"}
        self.excursions: dict = {"overshoot": None, "dip": None}
        self.warmup_active = True
        self.cooldown_active = False
        self.last_setpoint: float | None = None
        self.dip_since: float | None = None
        self.obs_rejected_future = 0
        self.discarded_results = 0
        # scoring computations that raised: count and last error, for the diagnostics
        self.compute_errors = 0
        self.last_compute_error: dict | None = None
        # bumped at every decision, inactive period, model swap or reset: a proposal computed
        # before the bump is stale and is discarded
        self.generation = 0
        self.events: list[dict] = []
        # rise of the air that the floor does not explain (fire, sun): left out of the learning
        self.external = ExternalHeatWatch()
        # observed service: current window, consolidated reference (return point), rolling window
        self.service = ServiceMonitor()
        self._apply_current(None)

    def _book(self) -> ForecastBook:
        return ForecastBook(self.cfg.horizons_s, self.cfg.tolerance_s, self.cfg.slot_s)

    # -- model sets ---------------------------------------------------------------------

    @property
    def state(self) -> LearningState:
        return self.learner.state

    @property
    def source(self) -> str:
        st = self.state
        if st.provisional is not None:
            return tr("learned:provisoire", "learned:provisional")
        if st.status == "rolled_back":
            return tr("learned:retour", "learned:rolled back") if not st.validated.is_prior() else tr(f"{self.prior_source} (retour)", f"{self.prior_source} (rolled back)")
        if not st.validated.is_prior():
            return tr("learned:validé", "learned:validated")
        return self.prior_source

    def _apply_current(self, obs_state: ObserverState | None) -> None:
        self.controller.swap_model(self.state.current.apply(self.prior), obs_state)
        self.generation += 1

    def _make_ref(self, obs_state: ObserverState | None) -> None:
        self.ref_model = DiscreteModel(self.state.validated.apply(self.prior))
        self.ref_obs = self.controller.new_observer(self.ref_model)
        if obs_state is not None:
            self.ref_obs.state = obs_state

    def set_prior(self, prior: FloorModelParams, source: str) -> None:
        """A new prior (model file reloaded): learning restarts from it."""
        self.prior, self.prior_source = prior, source
        self._base_id = None
        self.learner = Learner(prior, self.cfg, self.controller.config.observer_gain)
        self.book, self.book_ref, self.pairs = self._book(), self._book(), PairedErrors()
        self.ref_model = self.ref_obs = None
        self.service = ServiceMonitor()
        self.external = ExternalHeatWatch()
        self._apply_current(None)

    def reset_learning(self, now: float) -> None:
        self.learner = Learner(self.prior, self.cfg, self.controller.config.observer_gain)
        self.book, self.book_ref, self.pairs = self._book(), self._book(), PairedErrors()
        self.ref_model = self.ref_obs = None
        self.ep = _new_episode()
        self.service = ServiceMonitor()
        self.external = ExternalHeatWatch()
        self._apply_current(None)
        self._event(now, "learning_reset", tr("remise à zéro demandée (service)", "reset requested (service)"))

    def _event(self, ts: float, kind: str, text: str) -> None:
        self.events.append({"ts": ts, "kind": kind, "text": text})
        self.events = self.events[-20:]

    # -- observations ---------------------------------------------------------------------

    def _admissible(self, origin: float, obs_ts: float, u: float) -> bool:
        """A forecast window counts only when the applied power is known over it, no
        inactive/excluded period overlaps it, and the realised mean power matches the
        frozen scenario (a stop requested but a relay kept on by the scheduler, or an
        imposed relay in a replay, makes the forecast non operational)."""
        buf = self.learner.buffer
        if not buf.known_window(origin, obs_ts):
            return False
        mean = buf.mean_known(origin, obs_ts)
        return mean is not None and abs(mean - u) <= SCENARIO_TOL

    def _cut_admissible(self, origin: float, obs_ts: float, u: float) -> bool:
        """Window of a cut forecast (free rise, ``u`` = 0): the applied power is known over all
        of it (continuous coverage by known segments, ``CUT_FORECAST_GAP_TOL_S`` at the
        joints), no inactive/excluded period overlaps it, and the known power is null up to a
        global budget of ``CUT_FORECAST_MAX_ON_S`` of full power over the window (sized by the
        dating of the relay opening, not restricted to its start). The scenario tolerance and
        the 60 s coverage allowance of the learning pairs do not apply."""
        del u
        buf = self.learner.buffer
        if not buf.continuously_known(origin, obs_ts, CUT_FORECAST_GAP_TOL_S) or buf.excluded(origin, obs_ts):
            return False
        return buf.on_seconds_known(origin, obs_ts) <= CUT_FORECAST_MAX_ON_S

    def observe(self, obs_ts: float, t_air: float, t_ext: float, segs: list, now: float, ctx: dict) -> float | None:
        """New sensor observation. ``ctx``: setpoint, heating, shedding, hvac_heat, stale,
        has_outdoor. Returns the innovation of the commanding observer or None if not new."""
        if obs_ts > now + 60.0:
            self.obs_rejected_future += 1
            return None
        u_hold = self.controller.state.on_percent
        inn = self.controller.observe(obs_ts, t_air, t_ext, segs, u_hold)
        if inn is None:
            return None
        # a proposal computed before this observation would activate a candidate that has
        # not assimilated it: the snapshot is stale
        self.generation += 1
        if self.ref_obs is not None:
            if self.ref_obs.state is None:
                self.ref_obs.reset(t_air, obs_ts)
            else:
                self.ref_obs.assimilate(obs_ts, t_air, segs, u_hold, t_ext)
        # buffer first: the admissibility of the forecast windows is read from it
        buf = self.learner.buffer
        previous_ts = buf.obs[-1][0] if buf.obs else None
        buf.add_obs(obs_ts, t_air)
        buf.add_ext(obs_ts, t_ext)
        if segs:
            buf.add_segments(segs)
        if self.inactive_kind is not None and self.last_event_ts is not None:
            buf.exclude(self.last_event_ts, obs_ts, self.inactive_kind)
        self._watch_external_heat(obs_ts, t_air, previous_ts)
        # forecast checks and pairing on admissible windows only
        res_c = self.book.on_observation(obs_ts, t_air, self.controller.model, self._admissible)
        if self.ref_obs is not None:
            res_r = dict(self.book_ref.on_observation(obs_ts, t_air, self.ref_model, self._admissible))
            for key, err in res_c:
                if key in res_r:
                    self.pairs.add(key, err, res_r[key])
        # free-rise forecasts of the last cut: known and null power over the window
        self.controller.verify_cut_forecasts(obs_ts, t_air, self._cut_admissible)
        self.state.degraded_outdoor = not bool(ctx.get("has_outdoor", True))
        self._track_episode(obs_ts, {**ctx, "t_air": t_air})
        self._check_alerts(obs_ts, t_air, ctx)
        admissible = bool(ctx.get("hvac_heat", True)) and not ctx.get("shedding") and not ctx.get("stale") \
            and self.inactive_kind is None and not self.external.active and not self.warmup_active and not self.cooldown_active \
            and self.controller.state.mode == "predictive"
        self.service.observe(obs_ts, t_air, ctx.get("setpoint"), admissible)
        return inn

    def _watch_external_heat(self, obs_ts: float, t_air: float, previous_ts: float | None) -> None:
        """Exclude from the learning a rise that the floor cannot explain, back to its start."""
        w, buf = self.external, self.learner.buffer
        if w.off_ts is None or obs_ts <= w.off_ts:
            return
        # the command is not enough: the safety of VTherm or the backup power may have heated the
        # floor since the cut (a relay kept closed: ``relay_mismatch``). A rise in progress goes on
        # over an unknown period, such as a short restart
        if buf.on_seconds_known(w.off_ts, obs_ts) > CUT_FORECAST_MAX_ON_S or not (
                w.active or buf.continuously_known(w.off_ts, obs_ts, CUT_FORECAST_GAP_TOL_S)):
            self._external_heat_stop(obs_ts)
            return
        start, top = w.start_ts, w.max_c
        status = w.observe(obs_ts, t_air)
        if status is None:
            return
        if status == "started":
            buf.exclude(w.start_ts, obs_ts, "external_heat")
            self.ep["excluded"] = True
            self._event(obs_ts, "external_heat", tr(
                f"montée que le plancher n'explique pas, depuis {iso_utc(w.start_ts)} (air {num(t_air)}, attendu {num(w.level_c)}) : période écartée de l'apprentissage",
                f"rise that the floor does not explain, since {iso_utc(w.start_ts)} (air {num(t_air)}, expected {num(w.level_c)}): period left out of the learning"))
            return
        buf.exclude(obs_ts if previous_ts is None else previous_ts, obs_ts, "external_heat")
        if status == "ended":
            self._external_heat_end(obs_ts, start, top)

    def _external_heat_stop(self, ts: float) -> None:
        """The floor heats, or may have: nothing more can be told about the air."""
        start, top = self.external.start_ts, self.external.max_c
        if self.external.heating():
            self._external_heat_end(ts, start, top)

    def relay_mismatch(self, start: float, end: float) -> None:
        """The relay was seen closed under a 0 % command: the floor heated, by an unknown amount."""
        self.learner.buffer.exclude(start, end, "relay_mismatch")
        self._external_heat_stop(end)

    def _external_heat_end(self, ts: float, start: float, top: float) -> None:
        self._event(ts, "external_heat_end", tr(
            f"fin de la montée que le plancher n'explique pas (début {iso_utc(start)}, maximum {num(top)})",
            f"end of the rise that the floor does not explain (start {iso_utc(start)}, maximum {num(top)})"))

    def _track_episode(self, obs_ts: float, ctx: dict) -> None:
        ep, cfg, buf = self.ep, self.cfg, self.learner.buffer
        if bool(ctx.get("shedding")) or self.controller.state.mode == "fallback" or not ctx.get("hvac_heat", True) or ctx.get("stale"):
            ep["excluded"] = True
        if (not self.controller.state.heating and ep["cut_ts"] is not None and not ep["idle_done"]
                and not ep.get("idle_broken") and obs_ts - ep["cut_ts"] <= SEQ_IDLE_MAX_S and ctx.get("t_air") is not None):
            ep["idle_obs"].append(obs_ts)
            ep["idle_vals"].append(ctx.get("t_air"))
            # same prefix rule as the buffer: qualified at the first observation that
            # completes it, abandoned when a long sensor gap comes first
            status, _t = restitution_status(ep["cut_ts"], list(zip(ep["idle_obs"], ep["idle_vals"])), cfg)
            if status == "broken":
                ep["idle_broken"] = True
            elif status == "qualified":
                pulse_ok = ep["pulse_len_s"] is not None and ep["pulse_len_s"] >= cfg.min_pulse_s
                if not ep["excluded"] and pulse_ok and buf.known_window(ep["cut_ts"] - ep["pulse_len_s"], obs_ts):
                    ep["idle_done"] = True
                    self._episode(obs_ts, "restitution")
                else:
                    # the prefix is complete but its justification is not: no later qualification
                    ep["idle_broken"] = True
        if self.controller.state.heating and ep["pulse_ts"] is not None and not ep["pulse_done"]:
            ep["pulse_obs"] += 1
            if (obs_ts - ep["pulse_ts"] >= cfg.seq_warmup_s and ep["pulse_obs"] >= cfg.seq_warmup_min_obs and not ep["excluded"]
                    and buf.known_window(ep["pulse_ts"], obs_ts)):
                ep["pulse_done"] = True
                self._episode(obs_ts, "warm-up")

    def _episode(self, ts: float, kind: str) -> None:
        """An informative episode of the tracked ``self.ep`` completed. An episode whose pulse
        began before the window it would be credited to (the service window, the activation of
        the candidate) is not credited to it."""
        ep = self.ep
        if kind == "restitution" and ep.get("cut_ts") is not None and ep.get("pulse_len_s") is not None:
            start = ep["cut_ts"] - ep["pulse_len_s"]
        else:
            start = ep.get("pulse_ts")
        win_start = self.service.current.started_ts
        if start is None or win_start is None or start >= win_start - 1e-6:
            self.service.episode()
        st = self.state
        if st.provisional is not None:
            if start is not None and st.activated_ts is not None and start < st.activated_ts - 1e-6:
                self._event(ts, "episode", tr(f"épisode informatif ({kind}) commencé avant l'activation : non crédité à la validation", f"informative episode ({kind}) started before the activation: not counted for the validation"))
                return
            st.episodes_since_activation += 1
            self._event(ts, "episode", tr(f"épisode informatif ({kind}) n° {st.episodes_since_activation} depuis l'activation", f"informative episode ({kind}) no. {st.episodes_since_activation} since the activation"))

    def _check_alerts(self, obs_ts: float, t_air: float, ctx: dict) -> None:
        sp = ctx.get("setpoint")
        if sp is None:
            return
        if self.last_setpoint is None:
            self.warmup_active = True
            if t_air > sp + 0.5:
                self.cooldown_active = True  # first sight: the air is already above the band
        elif sp > self.last_setpoint + 1e-6:
            self.warmup_active = True
        elif sp < self.last_setpoint - 1e-6:
            # setpoint lowered: the air is above by construction, the overshoot alert is
            # re-armed once the air has come back under setpoint + 0.5
            self.cooldown_active = True
        self.last_setpoint = sp
        if self.warmup_active and t_air >= sp - 0.2:
            self.warmup_active = False
        if getattr(self, "cooldown_active", False) and t_air <= sp + 0.5:
            self.cooldown_active = False
        if self.warmup_active or not ctx.get("hvac_heat", True) or ctx.get("shedding"):
            self.dip_since = None
            self._excursion_check_end("dip", obs_ts, t_air, True, sp)
            return
        cs = self.controller.state
        # heater activity is recent when it is on now, or when a pulse ended (or started) in the
        # last six hours: a long warm-up that ended an hour ago counts, a room warmed by the
        # weather or a neighbour days after the last pulse does not
        heater_recent = cs.heating or any(
            t is not None and obs_ts - t <= 6 * 3600.0 for t in (cs.last_off_ts, cs.last_on_ts)
        )
        # one excursion = one alert and one journal entry (start, maximum, end), whatever the
        # number of readings; the readings stay counted apart
        self._excursion_check_end("overshoot", obs_ts, t_air, t_air <= sp + 0.5, sp)
        if t_air > sp + 0.5 and not getattr(self, "cooldown_active", False) and heater_recent:
            # an overshoot is the regulator's doing only if the heater ran recently
            self.alerts["overshoot"] += 1
            text = tr(f"dépassement {num(t_air)} > consigne + 0,5", f"overshoot {num(t_air)} > setpoint + 0.5")
            reading = self._excursion_reading("overshoot", obs_ts, t_air, sp, higher=True)
            if reading == "opened":
                self.alerts["overshoot_events"] += 1
                self._grave(obs_ts, text, excursion="overshoot")
            elif reading == "continued":
                # the journal keeps one entry per excursion, but a candidate activated while the
                # excursion was already open is still refused at the first grave reading under
                # it
                self._grave_under_open_excursion(obs_ts, text, "overshoot")
        self._excursion_check_end("dip", obs_ts, t_air, t_air >= sp - 0.5, sp)
        if t_air < sp - 0.5:
            if self.dip_since is None:
                self.dip_since = obs_ts
            elif obs_ts - self.dip_since > 1800.0:
                self.alerts["dip"] += 1
                self.dip_since = obs_ts
                text = f"air {num(t_air)} sous consigne − 0,5 depuis plus de 30 min"
                if self.excursions.get("dip") is None:
                    self.alerts["dip_events"] += 1
                    self._excursion_reading("dip", obs_ts, t_air, sp, higher=False)
                    self._grave(obs_ts, text, excursion="dip")
                else:
                    # each further 30 min period under the threshold stays a grave reading for a
                    # candidate activated during the dip without a new entry
                    self._grave_under_open_excursion(obs_ts, text, "dip")
            if self.excursions.get("dip") is not None:
                self._excursion_reading("dip", obs_ts, t_air, sp, higher=False)
        else:
            self.dip_since = None

    # -- thermal excursions ---------------------------------------------------------------

    def _excursion_reading(self, kind: str, ts: float, t_air: float, sp: float, higher: bool) -> str | None:
        """One reading in an excursion: "opened" when it opens a new one, "continued" for a new
        reading in the open one, None for a reading already seen."""
        ex = self.excursions.get(kind)
        if ex is None:
            self.excursions[kind] = {"id": f"{kind}:{ts:.0f}", "start_ts": ts, "max_c": t_air, "max_ts": ts,
                                     "last_ts": ts, "readings": 1, "setpoint": sp}
            return "opened"
        if ts <= ex["last_ts"]:
            return None
        ex["last_ts"] = ts
        ex["readings"] += 1
        if (t_air > ex["max_c"]) if higher else (t_air < ex["max_c"]):
            ex["max_c"], ex["max_ts"] = t_air, ts
        self._excursion_journal(kind, ex, None)
        return "continued"

    def _excursion_check_end(self, kind: str, ts: float, t_air: float, back: bool, sp: float | None) -> None:
        """Close the excursion at the first reading back within the threshold (or when the
        setpoint changed, the excursion being measured against another setpoint)."""
        ex = self.excursions.get(kind)
        if ex is None:
            return
        if back or sp is None or abs(sp - ex.get("setpoint", sp)) > 1e-6:
            self._excursion_journal(kind, ex, ts)
            self.excursions[kind] = None

    def _excursion_journal(self, kind: str, ex: dict, end_ts: float | None) -> None:
        """Update in place the journal entry of this excursion (never a new one)."""
        word = tr("dépassement" if kind == "overshoot" else "creux", "overshoot" if kind == "overshoot" else "dip")
        extreme = "max" if kind == "overshoot" else "min"
        text = tr(f"{word} : début {iso_utc(ex['start_ts'])}, {extreme} {num(ex['max_c'])} à {iso_utc(ex['max_ts'])}, "
                  f"fin {iso_utc(end_ts) if end_ts is not None else 'en cours'} ({ex['readings']} relevé(s))",
                  f"{word}: start {iso_utc(ex['start_ts'])}, {extreme} {num(ex['max_c'])} at {iso_utc(ex['max_ts'])}, "
                  f"end {iso_utc(end_ts) if end_ts is not None else 'in progress'} ({ex['readings']} reading(s))")
        for ev in reversed(self.events):
            if ev.get("excursion") == ex["id"]:
                ev["text"] = text
                ev["end_ts"] = end_ts
                ev["extreme_c"] = round(ex["max_c"], 3)
                return

    def _grave_under_open_excursion(self, ts: float, text: str, kind: str) -> None:
        """Grave reading inside an excursion already in the journal: no new thermal entry; a
        provisional candidate (activated after the excursion opened, otherwise it would have
        been refused at its start) is refused. Its refusal entry refers to the excursion
        without being the excursion's entry (that one alone is updated in place)."""
        if self.state.provisional is None:
            return
        ex = self.excursions.get(kind)
        self.rollback(ts, "alerte grave : " + text + (f" (excursion en cours depuis {iso_utc(ex['start_ts'])})" if ex else ""))
        if ex is not None and self.events and self.events[-1]["kind"] == "rolled_back":
            self.events[-1]["during_excursion"] = ex["id"]

    def _grave(self, ts: float, text: str, excursion: str | None = None) -> None:
        if self.state.provisional is not None:
            self.rollback(ts, "alerte grave : " + text)
        else:
            self._event(ts, "alert", text)
        ex = self.excursions.get(excursion) if excursion else None
        if ex is not None:
            if self.events and self.events[-1]["kind"] in ("alert", "rolled_back"):
                self.events[-1]["excursion"] = ex["id"]
                self.events[-1]["end_ts"] = None

    # -- decisions and inactive periods ---------------------------------------------------------

    def on_inactive(self, ts: float, kind: str) -> None:
        """OFF, load shedding or unknown temperature: the heater is forced off outside the
        controller. Pending forecasts no longer hold, the period is excluded, the episode too."""
        buf = self.learner.buffer
        if self.inactive_kind is None:
            # entering: the pending due times are void (scenario replaced by a forced stop)
            self.book.cancel_all()
            self.book_ref.cancel_all()
            self.generation += 1
        self.inactive_kind = kind
        start = self.last_event_ts if self.last_event_ts is not None else ts
        buf.exclude(start, max(ts, start + 1.0), kind)
        self.last_event_ts = ts
        self.last_scenario_u = 0.0
        self.ep["excluded"] = True

    def after_decision(self, ts: float, on_percent: float, reason: str, t_ext: float, setpoint: float, segs: list, ctx: dict) -> None:
        """Called after each controller decision with the segments since the previous one."""
        st = self.controller.state
        buf = self.learner.buffer
        self.generation += 1
        buf.add_setpoint(ts, setpoint)
        if segs:
            buf.add_segments(segs)
        start = self.last_event_ts if self.last_event_ts is not None else self.last_decision_ts
        if start is not None:
            for kind, flag in (("shedding", ctx.get("shedding")), ("fallback", st.mode == "fallback"), ("stale", ctx.get("stale")), ("off", not ctx.get("hvac_heat", True)), (self.inactive_kind, self.inactive_kind is not None)):
                if flag and kind:
                    buf.exclude(start, ts, kind)
        if self.inactive_kind is not None or (start is not None and ts - start > LONG_GAP_S):
            # back from a stop (thermostat off, load shedding, sensor lost, long gap): the room may
            # be below the setpoint by construction; the dip alert is re-armed like an initial
            # warm-up and ends when the air is back within setpoint - 0.2 (cuts and protections
            # stay active, a heater that stays unavailable is not hidden: the recovery is logged)
            self.warmup_active = True
            self.dip_since = None
        self.inactive_kind = None
        if self.ref_obs is not None and self.ref_obs.state is not None:
            self.ref_obs.propagate(ts, segs, st.on_percent if self.last_scenario_u is None else self.last_scenario_u, t_ext)
        # command change -> cancel the affected due times of both books
        if self.last_scenario_u is not None and abs(on_percent - self.last_scenario_u) > 1e-6:
            self.book.on_command_change(ts, on_percent)
            self.book_ref.on_command_change(ts, on_percent)
        self.last_scenario_u = on_percent
        self.last_decision_ts = ts
        self.last_event_ts = ts
        # episode tracking on transitions
        ep = self.ep
        heating = on_percent > 0.0
        if heating:
            self._external_heat_stop(ts)
        elif ep["pulse_ts"] is not None and not ep["excluded"] and st.mode == "predictive" and buf.obs:
            self.external.idle(ts, buf.obs[-1][1], st.last_peak_c)
        else:
            self.external.idle(ts)
        if heating and ep["pulse_ts"] is None:
            self.ep = ep = _new_episode()
            ep["pulse_ts"] = ts
            ep["id"] = f"pulse:{ts:.0f}"
        elif not heating and ep["pulse_ts"] is not None:
            excluded = ep["excluded"]
            pulse_len = ts - ep["pulse_ts"]
            if st.planned_off_ts is not None or (st.last_off_ts is not None and st.last_off_ts < ts):
                pulse_len = max(0.0, (st.last_off_ts or ts) - ep["pulse_ts"])
            self.ep = ep = _new_episode()
            ep.update(cut_ts=ts, pulse_len_s=pulse_len, excluded=excluded, id=f"cut:{ts:.0f}")
        if reason == "hard_cut":
            self.alerts["hard_cut"] += 1
            self._grave(ts, tr("coupure dure", "hard cut"))
        if st.mode == "fallback" and self.state.provisional is not None:
            self.alerts["fallback"] += 1
            self.rollback(ts, tr("passage en repli hystérésis", "switch to the fallback hysteresis"))
        # frozen forecasts of both models, same slot and scenario
        if st.mode == "predictive" and self.controller.observer is not None and self.controller.observer.state is not None and not ctx.get("stale"):
            self.book.emit(ts, self.controller.observer.x, on_percent, t_ext)
            if self.ref_obs is not None and self.ref_obs.state is not None:
                self.book_ref.emit(ts, self.ref_obs.x, on_percent, t_ext)

    # -- learning: prepare (loop) / compute (executor) / finish (loop) --------------------------------

    def _conditions(self, ctx: dict) -> tuple[bool, str]:
        if self.controller.state.heating:
            return False, tr("chauffe en cours", "heating in progress")
        if self.controller.state.mode == "fallback":
            return False, tr("repli hystérésis", "fallback hysteresis")
        if ctx.get("shedding"):
            return False, tr("délestage", "load shedding")
        if ctx.get("stale"):
            return False, tr("sonde ancienne", "old sensor reading")
        if not ctx.get("hvac_heat", True):
            return False, tr("thermostat arrêté", "thermostat off")
        if self.inactive_kind is not None:
            return False, tr(f"période inactive ({self.inactive_kind})", f"inactive period ({self.inactive_kind})")
        return True, "ok"

    def prepare(self, now: float, ctx: dict) -> dict | None:
        """On the loop: validation/expiry checks, then a snapshot for the computation or None."""
        st = self.state
        self.learner.buffer.prune(now)
        # counted at every tick, so that no sequence expires from the buffer uncounted
        self.learner.note_sequences(now)
        if st.provisional is not None:
            verdict = self._check_validation(now)
            if verdict:
                return {"verdict": verdict}
        else:
            # validated set: consolidate the service reference, or return to it when the
            # rolling service degraded
            if self.service.maybe_consolidate(st.validated.to_dict(), now):
                self._event(now, "reference", tr(f"repère de service consolidé : {num(self.service.current.to_dict()['inband_pct'], 1)} % dans ±0,3, dépassement {num(self.service.current.to_dict()['overshoot_max'])}, jeu {mult(st.validated)}", f"service reference consolidated: {num(self.service.current.to_dict()['inband_pct'], 1)}% within ±0.3, overshoot {num(self.service.current.to_dict()['overshoot_max'])}, set {mult(st.validated)}"))
            bad, why = self.service.validated_verdict(now)
            self._journal_reference_drop(now)
            ref = self.service.reference
            if bad and ref is not None and Multipliers.from_dict(ref["multipliers"]) != st.validated:
                self._service_return(now, why)
                return {"verdict": "service_return"}
        ok, why = self._conditions(ctx)
        if not ok:
            return None
        if self.service.reference is None:
            # no consolidated service reference yet: a candidate could not be judged on service,
            # so none is proposed (the prior keeps commanding; the reference comes after 24 h of
            # admissible service and two episodes)
            if st.provisional is None and st.status == "prior":
                st.reason = tr("pas encore de repère de service (24 h de maintien et deux épisodes) : aucune proposition", "no service reference yet (24 h of steady regulation and two episodes): no proposal")
            return None
        ok, why = self.learner.can_propose(now)
        if not ok:
            if st.provisional is None and st.status not in ("validated", "rolled_back"):
                st.reason = why
            return None
        snap = self.learner.snapshot(now)
        blocked = self.service.blocked_directions(st.sequences_total)
        if blocked:
            snap["blocked_directions"] = sorted(blocked)
        snap["generation"] = self.generation
        snap["setpoint"] = ctx.get("setpoint")
        return snap

    def compute(self, snap: dict) -> dict:
        """Pure, off the loop: no shared state is touched."""
        if "verdict" in snap:
            return snap
        result = self.learner.compute(snap)
        result["generation"] = snap["generation"]
        result["setpoint"] = snap.get("setpoint")
        result["previous_proposal_ts"] = snap.get("previous_proposal_ts")
        result["reservation"] = snap.get("reservation")
        return result

    def release(self, snap: dict | None, error: str | None = None) -> bool:
        """On the loop, after a lost computation (``error``: the exception raised by the
        scoring): the daily slot of this snapshot is given back if it is still the one in
        force. The next attempt waits for the next learning tick (30 min), never a rapid loop."""
        reservation = snap.get("reservation") if isinstance(snap, dict) else None
        released = self.learner.release(reservation)
        if error is not None and isinstance(snap, dict) and "verdict" not in snap:
            self.compute_errors += 1
            now = snap.get("now")
            self.last_compute_error = {"ts": now, "text": error[:200], "slot_released": released}
            self.state.reason = tr("calcul de proposition en erreur : ", "error in the computation of a proposal: ") + error[:120] + (tr(" ; créneau rendu", "; slot given back") if released else "")
            self._event(now if now is not None else 0.0, "compute_error", self.state.reason)
        return released

    def finish(self, result: dict | None, now: float, ctx: dict) -> str | None:
        """On the loop: consume the computation; a stale result is discarded."""
        if not result:
            return None
        if "verdict" in result:
            return result["verdict"]
        if result.get("generation") != self.generation:
            self.discarded_results += 1
            # the daily slot is given back (if still this one): the next tick may retry
            self.learner.release(result.get("reservation"))
            self.state.reason = tr("proposition abandonnée : une observation, une décision ou un changement d'état est survenu pendant le calcul", "proposal dropped: an observation, a decision or a change of state came during the computation")
            self._event(now, "discarded", self.state.reason)
            return "discarded"
        ok, why = self._conditions(ctx)
        if not ok or (result.get("setpoint") is not None and ctx.get("setpoint") is not None and abs(result["setpoint"] - ctx["setpoint"]) > 1e-6):
            self.discarded_results += 1
            # an abandoned result does not consume the slot either
            self.learner.release(result.get("reservation"))
            self.state.reason = tr(f"proposition abandonnée : conditions changées ({why if not ok else 'consigne'})", f"proposal dropped: conditions changed ({why if not ok else 'setpoint'})")
            self._event(now, "discarded", self.state.reason)
            return "discarded"
        prop = self.learner.apply(result)
        if prop is None:
            return "kept"
        direction = direction_of(self.state.validated.to_dict(), prop["mult"].to_dict())
        if direction in self.service.blocked_directions(self.state.sequences_total):
            self.state.reason = tr(f"candidat {mult(prop['mult'])} non activé : direction {direction} refusée pour le service, nouvelles séquences requises", f"candidate {mult(prop['mult'])} not activated: direction {direction} refused on service, new sequences required")
            self._event(now, "blocked", self.state.reason)
            return "blocked"
        self.activate(prop, now, ctx)
        return "activated"

    def tick(self, now: float, ctx: dict) -> str | None:
        """Synchronous form (bench, tests); the HA handler splits it around the executor."""
        snap = self.prepare(now, ctx)
        if snap is None:
            return None
        return self.finish(self.compute(snap), now, ctx)

    def activate(self, prop: dict, now: float, ctx: dict) -> None:
        st = self.state
        cand: Multipliers = prop["mult"]
        # reference = the set in command until now, with its live observer state
        ref_state = self.controller.observer.clone_state() if self.controller.observer is not None else None
        self._make_ref(ref_state)
        self.book_ref, self.book = self.book, self._book()
        self.book.last_slot = self.book_ref.last_slot
        self.pairs = PairedErrors()
        # candidate state: from the causal replay, propagated to now with the realised segments
        cand_params = cand.apply(self.prior)
        cand_model = DiscreteModel(cand_params)
        cand_obs = self.controller.new_observer(cand_model)
        cand_state = None
        if prop.get("x") is not None and prop.get("last_ts") is not None and ref_state is not None:
            # the candidate has assimilated the buffer up to prop["last_ts"] (the generation
            # guard guarantees no observation arrived since the snapshot)
            cand_obs.state = ObserverState(x=list(prop["x"]), last_ts=prop["last_ts"], last_obs_ts=prop["last_ts"], checkpoint=list(prop["x"]))
            segs = [tuple(s) for s in self.learner.buffer.segs if s[1] > prop["last_ts"]]
            te = self.learner.buffer.ext_at(now)
            cand_obs.propagate(ref_state.last_ts or now, segs, self.controller.state.on_percent, te if te is not None else cand_obs.x[1] - 10.0)
            cand_state = cand_obs.state
        retry = st.tried_before(cand.key(), st.validated.key())
        if retry:
            st.refusal_entry(cand.key(), st.validated.key())["retries"] += 1
            st.counters["retries"] = st.counters.get("retries", 0) + 1
        st.provisional = cand
        st.status = "provisional"
        st.activated_ts = now
        st.episodes_since_activation = 0
        st.counters["accepted"] += 1
        st.last_adaptation = {"ts": now, "multipliers": cand.to_dict(), "score_before": round(prop["score_before"], 4), "score_after": round(prop["score_after"], 4), "reason": tr("meilleur voisin sur le tampon", "best neighbour on the buffer")}
        st.reason = tr("candidat provisoire en validation sur les prévisions à venir", "provisional candidate under validation on the coming forecasts")
        self.controller.swap_model(cand_params, cand_state)
        self.generation += 1
        self.service.restart_current(now)
        self._event(now, "activated", tr(f"candidat {mult(cand)} activé{' (réessai)' if retry else ''} (tampon {num(prop['score_before'])} → {num(prop['score_after'])} °C{rel(prop['score_after'], prop['score_before'])})", f"candidate {mult(cand)} activated{' (retry)' if retry else ''} (buffer {num(prop['score_before'])} → {num(prop['score_after'])} °C{rel(prop['score_after'], prop['score_before'])})"))

    def _check_validation(self, now: float) -> str | None:
        st, cfg = self.state, self.cfg
        keys = [horizon_key(h) for h in cfg.horizons_s]
        deltas = {k: self.pairs.delta(k) for k in keys}
        met = [self.pairs.n.get(k, 0) >= m for k, m in zip(keys, cfg.validation_min_pairs)]
        skippable = st.episodes_since_activation >= cfg.validation_skip_horizon_episodes
        # the first two horizons are always required; a longer one may be unreachable in a
        # cycling regime (its due times are cancelled by the relights) and is then skipped
        required_ok = all(met[:2]) and all(ok or skippable for ok in met[2:])
        enough = st.episodes_since_activation >= cfg.validation_min_episodes and required_ok
        for k, m in zip(keys, cfg.validation_min_pairs):
            d = deltas[k]
            if d is not None and self.pairs.n.get(k, 0) >= m and d > cfg.validation_tol_c:
                self.rollback(now, tr(f"prévisions à {k} dégradées de {num(d, 2, sign=True)} °C (moyennes appariées, {self.pairs.n[k]} paires)", f"forecasts at {k} degraded by {num(d, 2, sign=True)} °C (paired means, {self.pairs.n[k]} pairs)"))
                return "rolled_back"
        sv, swhy = self.service.candidate_verdict()
        self._journal_reference_drop(now)
        if sv == "refuse":
            direction = direction_of(st.validated.to_dict(), st.provisional.to_dict())
            self.service.refuse_direction(direction, now, st.sequences_total)
            self.rollback(now, tr("service dégradé sous le candidat : ", "service degraded under the candidate: ") + swhy)
            return "rolled_back"
        if enough:
            # proof of improvement at the chosen horizon: an equality does not validate; the
            # observed service must also be comparable to the reference (necessary condition)
            hk = horizon_key(cfg.validation_improve_horizon_s)
            d = deltas.get(hk)
            if d is not None and d <= cfg.validation_improve_c + 1e-9 and sv == "accept":
                self.validate(now)
                return "validated"
            if d is not None and d <= cfg.validation_improve_c + 1e-9 and sv == "pending":
                st.reason = tr("prévisions améliorées mais service non démontré : ", "forecasts improved but service not shown: ") + swhy
                if st.activated_ts is not None and now - st.activated_ts > cfg.validation_expire_s:
                    st.counters["expired"] += 1
                    self.rollback(now, tr("service non démontré après sept jours", "service not shown after seven days"), kind="expiry")
                    st.status = "insufficient"
                    return "expired"
                return None
            st.reason = (
                tr(f"candidat ni validé ni rejeté : écart apparié à {hk} {num(d, 2, sign=True)} °C",
                   f"candidate neither validated nor rejected: paired difference at {hk} {num(d, 2, sign=True)} °C") if d is not None
                else tr(f"candidat en attente de paires à {hk}", f"candidate waiting for pairs at {hk}")
            ) + tr(f" (validation exige ≤ {num(cfg.validation_improve_c, 2, sign=True)}) ; retour au jeu fiable à l'expiration faute de preuve",
                   f" (validation requires ≤ {num(cfg.validation_improve_c, 2, sign=True)}); return to the reliable set at the expiry without proof")
            if st.activated_ts is not None and now - st.activated_ts > cfg.validation_expire_s:
                st.counters["expired"] += 1
                self.rollback(now, tr("amélioration non démontrée après sept jours", "improvement not shown after seven days"), kind="expiry")
                st.status = "insufficient"
                return "expired"
            return None
        if st.activated_ts is not None and now - st.activated_ts > cfg.validation_expire_s:
            st.counters["expired"] += 1
            self.rollback(now, tr("validation impossible après sept jours : données insuffisantes", "validation impossible after seven days: not enough data"), kind="expiry")
            st.status = "insufficient"
            return "expired"
        st.reason = (
            tr(f"validation en cours : {st.episodes_since_activation}/{cfg.validation_min_episodes} épisodes, paires ", f"validation in progress: {st.episodes_since_activation}/{cfg.validation_min_episodes} episodes, pairs ")
            + ", ".join(f"{k} {self.pairs.n.get(k, 0)}/{m}" for k, m in zip(keys, cfg.validation_min_pairs))
        )
        return None

    def _journal_reference_drop(self, now: float) -> None:
        why = self.service.pop_reference_drop()
        if why is not None:
            self._event(now, "reference_invalid",
                        tr(f"repère de service inutilisable, abandonné ({why}) : reconstruit selon les règles "
                           "normales (24 h de maintien et deux épisodes) ; aucun candidat accepté sans repère",
                           f"service reference unusable, dropped ({why}): rebuilt by the normal rules (24 h of steady "
                           "regulation and two episodes); no candidate accepted without a reference"))

    def _service_return(self, now: float, why: str) -> None:
        """Post-validation: the rolling service degraded, return to the consolidated reference."""
        st = self.state
        ref = self.service.reference
        old = st.validated
        st.validated = Multipliers.from_dict(ref["multipliers"])
        direction = direction_of(st.validated.to_dict(), old.to_dict())
        self.service.refuse_direction(direction, now, st.sequences_total)
        st.counters["service_returns"] = st.counters.get("service_returns", 0) + 1
        st.status = "rolled_back"
        st.reason = tr("retour au repère de service : ", "return to the service reference: ") + why
        keep = self.controller.observer.clone_state() if self.controller.observer is not None else None
        self.controller.swap_model(st.validated.apply(self.prior), keep)
        self.book = self._book()
        self.service.restart_current(now)
        self.generation += 1
        self._event(now, "service_return", tr(f"jeu {mult(old)} → repère {mult(st.validated)} : {why}", f"set {mult(old)} → reference {mult(st.validated)}: {why}"))

    def validate(self, now: float) -> None:
        st = self.state
        st.validated = st.provisional
        st.provisional = None
        st.status = "validated"
        st.counters["validated"] += 1
        summ = self.pairs.summary()
        mins = dict(zip([horizon_key(h) for h in self.cfg.horizons_s], self.cfg.validation_min_pairs))
        missing = [k for k in mins if k not in summ or summ[k]["pairs"] < mins[k]]
        st.reason = tr("candidat validé sur les prévisions appariées : ", "candidate validated on the paired forecasts: ") + ", ".join(f"{k} {num(v['delta_c'], 2, sign=True)} ({v['pairs']} paires)" for k, v in summ.items())
        if missing:
            st.reason += tr(" ; horizon(s) non évaluable(s) dans ce régime : ", "; horizon(s) that cannot be evaluated in this regime: ") + ", ".join(missing)
        self.ref_model = self.ref_obs = None
        self.book_ref = self._book()
        self.generation += 1
        st.reason += tr(" ; service : ", "; service: ") + self.service.candidate_verdict()[1]
        self._event(now, "validated", tr(f"jeu {mult(st.validated)} validé", f"set {mult(st.validated)} validated"))

    def rollback(self, now: float, reason: str, kind: str = "degradation") -> None:
        """Return to the last validated set. ``kind``: "degradation" (forecasts or service
        degraded, grave alert, fallback) is a refusal and escalates the retry wait of this
        candidate; "expiry" (no proof within the delay) is a return without escalation."""
        st = self.state
        if st.provisional is None:
            return
        # the refusal counts the sequences known *now*, not those at the last proposal
        self.learner.note_sequences(now)
        h = self.learner.record_refusal(st.provisional, st.validated, now, kind)
        st.counters["rolled_back"] += 1
        if kind == "degradation":
            st.counters["refused"] += 1
            reason += tr(f" (refus n° {h['degradations']} de ce candidat, réessai après {self.learner.refusal_wait(h['degradations'])} nouvelles séquences)", f" (refusal no. {h['degradations']} of this candidate, retry after {self.learner.refusal_wait(h['degradations'])} new sequences)")
        ref_state = self.ref_obs.clone_state() if self.ref_obs is not None else None
        st.provisional = None
        st.status = "rolled_back"
        st.reason = tr("retour au dernier jeu validé : ", "return to the last validated set: ") + reason
        self.controller.swap_model(st.validated.apply(self.prior), ref_state)
        self.book = self.book_ref
        self.book_ref = self._book()
        self.ref_model = self.ref_obs = None
        self.generation += 1
        self.service.restart_current(now)
        self._event(now, "rolled_back", reason)

    # -- persistence -----------------------------------------------------------------------

    @property
    def base_id(self) -> str:
        """Identity of the base the multipliers refer to."""
        if self._base_id is None:
            self._base_id = self.prior.base_id()
        return self._base_id

    def to_dict(self) -> dict:
        return {
            # identity of the base: the saved multipliers, reference and forecasts refer to it
            "base": {"id": self.base_id, "source": self.prior_source},
            "state": self.state.to_dict(),
            "buffer": self.learner.buffer.to_dict(),
            "book": self.book.to_dict(),
            "book_ref": self.book_ref.to_dict(),
            "pairs": self.pairs.to_dict(),
            "ref_observer": None if self.ref_obs is None or self.ref_obs.state is None else self.ref_obs.state.to_dict(),
            "last_scenario_u": self.last_scenario_u,
            "last_decision_ts": self.last_decision_ts,
            "last_event_ts": self.last_event_ts,
            "alerts": dict(self.alerts),
            "excursions": {k: (dict(v) if v else None) for k, v in self.excursions.items()},
            "warmup_active": self.warmup_active,
            "cooldown_active": self.cooldown_active,
            "last_setpoint": self.last_setpoint,
            "events": list(self.events),
            # episode being tracked, with its justifying readings
            "episode": dict(self.ep),
            "discarded_results": self.discarded_results,
            "service": self.service.to_dict(),
            "external_heat": self.external.to_dict(),
        }

    def load(self, d: dict | None, thermal_state_kept: bool, now: float, saved_at: float | None = None) -> None:
        """Restore the learning (always) and the parallel reference (only with the thermal state).
        ``saved_at``: date of the save, the latest a saved reading can be (``now`` when unknown)."""
        if not d:
            return
        self.learner.state = LearningState.from_dict(d.get("state"))
        prior_changed = None
        if self.learner.state.prior_version != PRIOR_VERSION:
            # multipliers are relative to a prior: never reinterpreted against another one
            prior_changed = self.learner.state.prior_version
            self.learner.state = LearningState()
            d = {**d, "book": None, "book_ref": None, "pairs": None, "ref_observer": None}
        self.learner.buffer.load(d.get("buffer"))
        self.book.load(d.get("book"))
        self.book_ref.load(d.get("book_ref"))
        self.pairs.load(d.get("pairs"))
        self.alerts.update({k: int(v) for k, v in (d.get("alerts") or {}).items() if k in self.alerts})
        exc = d.get("excursions") if isinstance(d.get("excursions"), dict) else {}
        for kind in self.excursions:
            ex = exc.get(kind)
            ok = isinstance(ex, dict) and all(isinstance(ex.get(k), (int, float)) for k in ("start_ts", "max_c", "max_ts", "last_ts", "readings"))
            self.excursions[kind] = dict(ex) if ok else None
        self.warmup_active = bool(d.get("warmup_active", True))
        self.cooldown_active = bool(d.get("cooldown_active", False))
        self.last_setpoint = d.get("last_setpoint")
        self.events = list(d.get("events") or [])[-20:]
        if prior_changed is not None:
            self._event(now, "prior_changed", tr(f"a priori {prior_changed} remplacé par {PRIOR_VERSION} : multiplicateurs remis à 1, validation à refaire", f"starting model {prior_changed} replaced by {PRIOR_VERSION}: multipliers back to 1, validation to be done again"))
        self.last_scenario_u = d.get("last_scenario_u")
        self.last_decision_ts = d.get("last_decision_ts")
        self.last_event_ts = d.get("last_event_ts")
        self.discarded_results = int(d.get("discarded_results", 0))
        # after a long stop the level of a rise in progress means nothing any more
        self.external.load(d.get("external_heat") if thermal_state_kept else None)
        if prior_changed is None:
            self.service.load(d.get("service"))
        else:
            self.service.reset_for_prior()
        self._journal_reference_drop(now)
        st = self.state
        if st.grid_version < 2:
            self._grid_transition(now)
        if st.sequence_marks is None and self.service.service_refusals:
            # saved before 0.4.1: the service refusals were stamped with buffer counts too
            st.sequences_total = max([st.sequences_total] + [int(r[2]) for r in self.service.service_refusals if len(r) > 2])
        if st.provisional is not None:
            ref_state = None
            if thermal_state_kept and d.get("ref_observer"):
                try:
                    ref_state = ObserverState.from_dict(d["ref_observer"])
                except (KeyError, ValueError, TypeError):
                    ref_state = None
            self._make_ref(ref_state)
            # same rule as the commanding observer: the restart interrupts its runs
            self.ref_obs.interrupt_runs()
        # the interruption itself is an unknown period: nothing is invented about it. Its
        # length is read here, before ``last_event_ts`` is moved to the restart
        long_gap = self.last_event_ts is None or now - self.last_event_ts > LONG_GAP_S
        last_event_before = self.last_event_ts
        # no service credit across the interruption: the first observation after it has no weight
        self.service.last_obs_ts = None
        if self.last_event_ts is not None and now > self.last_event_ts:
            self.learner.buffer.exclude(self.last_event_ts, now, "restart")
            self.book.expire_before(now)
            self.book_ref.expire_before(now)
        if not thermal_state_kept or long_gap:
            # long stop (beyond six hours, thermal state kept or not): the room may be below
            # the setpoint by construction, the recovery that follows is a warm-up, not a dip
            self.warmup_active = True
            self.dip_since = None
        if not thermal_state_kept:
            # stale thermal state: the pending forecasts cannot be checked, the observers re-anchor
            self.book.cancel_all(reason_count=False)
            self.book_ref.cancel_all(reason_count=False)
            self.last_scenario_u = None
            self.ep = _new_episode()
            self._apply_current(None)
        else:
            self._restore_episode(d.get("episode"), last_event_before, now if saved_at is None else min(saved_at, now), now)
            keep = self.controller.observer.clone_state() if self.controller.observer is not None else None
            self._apply_current(keep)
        self.last_event_ts = now

    def _restore_episode(self, saved, last_event_before: float | None, last_reading: float, now: float) -> None:
        """Episode tracked at the stop. The time Home Assistant was down is an unknown
        period (excluded from the buffer): it never becomes an observed one. An episode already
        counted is restored, so that the same pulse or idle is not counted again after the
        restart; an episode still in progress is interrupted, with the reason in the journal
        (its justification would cross the unknown period); the next pulse opens a new one."""
        ep = _valid_episode(saved, last_event_before, last_reading)
        self.ep = _new_episode()
        if ep is None:
            if saved:
                self._event(now, "episode_dropped", tr("épisode en cours non restauré : données invalides ou incohérentes", "episode in progress not restored: invalid or inconsistent data"))
            return
        gap_min = None if last_event_before is None else (now - last_event_before) / 60.0
        in_progress = (ep["pulse_ts"] is not None and not ep["pulse_done"]) or \
            (ep["cut_ts"] is not None and not ep["idle_done"] and not ep["idle_broken"])
        if in_progress:
            what = tr("chauffe", "heating") if ep["pulse_ts"] is not None else tr("restitution", "heat release")
            self._event(now, "episode_interrupted",
                        tr(f"épisode en cours ({what}, {ep['id']}) interrompu par le redémarrage : période inconnue",
                           f"episode in progress ({what}, {ep['id']}) interrupted by the restart: unknown period")
                        + (tr(f" de {gap_min:.0f} min", f" of {gap_min:.0f} min") if gap_min is not None else "")
                        + tr(" (puissance et relevés non observés)", " (power and readings not observed)"))
            return
        self.ep = ep

    def _grid_transition(self, now: float) -> None:
        """First load of a state saved before 0.4.6 (relative steps of +-10 %): the multipliers
        are kept exactly, a provisional candidate stays provisional (neither validated nor
        erased), refusals keep their keys (a refusal is not remapped onto another candidate; the
        refused directions of the service guard still apply). New proposals take the grid."""
        st, step = self.state, self.cfg.step
        parts = [tr(f"validé {mult(st.validated)}", f"validated {mult(st.validated)}") + (tr(f" hors grille ({', '.join(st.validated.off_grid(step))})", f" off the grid ({', '.join(st.validated.off_grid(step))})") if st.validated.off_grid(step) else "")]
        if st.provisional is not None:
            off = st.provisional.off_grid(step)
            parts.append(tr(f"candidat provisoire {mult(st.provisional)} conservé en validation", f"provisional candidate {mult(st.provisional)} kept under validation") + (tr(f", hors grille ({', '.join(off)})", f", off the grid ({', '.join(off)})") if off else ""))
        st.grid_version = 2
        self._event(now, "grid_transition", tr("voisinage des multiplicateurs : grille 1,1^n (hausse +10 %, baisse −9,09 %) ; ", "neighbourhood of the multipliers: grid 1.1^n (up +10%, down −9.09%); ")
                    + tr(" ; ".join(parts), "; ".join(parts)) + tr(" ; refus conservés sans transposition", "; refusals kept as they are"))

    # -- diagnostics ------------------------------------------------------------------------

    def diagnostics(self) -> dict:
        out = self.learner.diagnostics()
        # Equinox reads a date only from an ISO string
        last = out["last_adaptation"]
        out["last_adaptation"] = {**last, "iso": iso_utc(last.get("ts"))}
        out.update({
            "model_source": self.source,
            "prior_source": self.prior_source,
            "base_id": self.base_id,
            "forecasts_frozen": self.book.summary(),
            "forecasts_reference": self.book_ref.summary() if self.ref_obs is not None else None,
            "validation": {
                "episodes": self.state.episodes_since_activation,
                "paired": self.pairs.summary(),
                "activated_ts": self.state.activated_ts,
            } if self.state.provisional is not None else None,
            "alerts": dict(self.alerts),
            "excursions": {k: (dict(v) if v else None) for k, v in self.excursions.items()},
            "observations_rejected_future": self.obs_rejected_future,
            "proposals_discarded": self.discarded_results,
            "compute_errors": self.compute_errors,
            "last_compute_error": self.last_compute_error,
            "service": self.service.diagnostics(),
            "inactive": self.inactive_kind,
            "external_heat": self.external.active,
            "events": list(self.events[-5:]),
        })
        return out
