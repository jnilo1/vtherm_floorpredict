"""FloorPredict algorithm object as seen by Versatile Thermostat.

VTherm expects ``thermostat.prop_algorithm`` to expose ``on_percent`` and
``calculate(...)``. This wrapper decides when the predictive controller is
actually consulted (once per cycle, or immediately on forced calls, setpoint
changes and the hard-cut condition) and feeds it the power really applied
between two decisions. It is HA-free so that it can be replayed offline.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable

from .adaptive import ModelManager
from .backup import BackupPolicy
from .observer import STALE_SENSOR_S
from .controller import ControllerConfig, Decision, PredictiveCutController, iso_utc
from .limit import SlabLimitMonitor
from .learning import PRIOR_SOURCE, LearningConfig
from .model import IDX_SLAB, PRIOR_VERSION, DiscreteModel, FloorModelParams
from .texts import num, tr
from .version import PLUGIN_VERSION
from .power_trace import AppliedPowerTrace, HourlyExtrema

_LOGGER = logging.getLogger(__name__)

HVAC_HEAT = "heat"
HVAC_OFF = "off"
STATE_SCHEMA_VERSION = 1
# A periodic decision is accepted up to this long before the end of the cycle (scheduler
# jitter). A decision that would fall within this window before the end of a minimum on or off
# time is deferred to that end instead: taken early it would
# hold the current state for a whole cycle. Maximum effect of the window: a decision taken at
# most 1 s late, i.e. at most 1 s of the previous command (0.24 Wh at 880 W).
DECISION_EARLY_S = 1.0
# VTherm calls the algorithm twice on every state change (HVAC mode, setpoint, preset, end of
# load shedding): ``recalculate()``, then ``async_control_heating(force=True)``, in the same
# loop iteration. A second call this close to the last decision, with exactly the same inputs,
# is the same evaluation: it returns that decision instead of deciding again (seen with the real VTherm: the second
# decision used to cut a partial pulse that had just
# started, so a resumed partial pulse never closed the relay). The date of the value is one of
# the inputs: both calls must read it the same way (``measurement_probe``. If only the handler's call refreshed it, a
# sensor write not yet taken by VTherm, same value, would make the second call a new evaluation).
REPEATED_CALL_S = 1.0
# The scheduler repeats the cycle in force at its end without calling the algorithm. After a
# partial cycle commanded by FloorPredict, the decision recording the cut must precede that
# automatic restart, otherwise the partial pulse is repeated (seen with the real VTherm: off the phase of the
# periodic calls, the relay closed again until the next
# 120 s recalculation). The handler calls the algorithm this long before the end of a partial
# cycle (the cycle starts at its decision or a few ms after, so it ends no sooner than the
# decision + one cycle), but never before 1 s after the end of the heated fraction; the call is
# accepted as a decision. 10 s of lead absorb a late callback of the Home Assistant loop; cutting a few seconds
# before the end
# of a cycle whose relay is already open changes nothing for the heating.
PARTIAL_END_LEAD_S = 10.0
# A decision taken while a minimum on (or off) time still runs, ending within the cycle, holds the
# current state; without another call it would be re-evaluated only at the next boundary, up to
# one cycle later (seen with the real VTherm: the cycle-long periodic call
# of VTherm decides as a boundary from half a cycle after the last decision; after a pulse started
# off its phase it met min_on and the pulse lasted up to ~19 min longer at full power). The
# algorithm asks to be called again at the end of that minimum duration (``reevaluation_ts``).
# Dead sensor. VTherm's safety mode replaces the
# target by the technical setpoint of its 'safety' preset (7 degC for instance) and imposes its
# safety power only while the algorithm's demand stays >= safety_min_on_percent. Taken as a
# setpoint, that target made FloorPredict cut, VTherm leave the safety, FloorPredict relight on its model:
# the safety toggled and the relay ran 27.5 % of the time instead of 10 %. Two explicit rules:
# - while VTherm's safety is active (indoor or outdoor sensor too old), FloorPredict takes no decision
#   (the technical setpoint is not a thermal demand): its demand stays as it was and VTherm imposes
#   its power, which FloorPredict records as applied;
# - beyond DEAD_SENSOR_DEFAULT_S without indoor measurement (VTherm's safety_delay_min when the
#   handler knows it), the sensor is dead: FloorPredict stops deciding on its model (no relight on the
#   model alone) and commands the safety power itself (VTherm's safety_default_on_percent, 0 when
#   unknown), the period is excluded from the learning, and the first new measurement brings back
#   the normal decisions. Its demand then stays under safety_min_on_percent: no toggling.
DEAD_SENSOR_DEFAULT_S = 3 * 3600.0
BACKUP_TEXT = {
    "mild": ("sonde muette, hors-gel et temps doux", "silent sensor, frost protection and mild weather"),
    "cold": ("sonde muette, extérieur sous le seuil", "silent sensor, outdoor below the threshold"),
    "outdoor_unknown": ("sonde muette, température extérieure inconnue ou trop ancienne",
                        "silent sensor, outdoor temperature unknown or too old"),
    "history_short": ("sonde muette, historique extérieur trop court", "silent sensor, outdoor history too short"),
    "not_frost": ("sonde muette, hors-gel non demandé", "silent sensor, frost protection not requested"),
    "option_off": ("sonde muette", "silent sensor"),
}
# A saved state older than this is stale: the estimated slab/wall temperatures
# no longer mean anything, the observer restarts from its initial guess.
STATE_MAX_AGE_S = 24 * 3600.0


class FloorPredictAlgorithm:
    """Predictive-cut regulator wrapped for the VTherm proportional interface."""

    def __init__(
        self,
        name: str,
        cycle_min: float,
        params: FloorModelParams | None,
        config: ControllerConfig | None = None,
        clock: Callable[[], float] = time.time,
        learning: LearningConfig | None = None,
        prior_source: str = PRIOR_SOURCE,
    ) -> None:
        self.name = name
        self.cycle_s = float(cycle_min) * 60.0
        cfg = config or ControllerConfig(cycle_s=self.cycle_s, min_on_s=self.cycle_s)
        self.config = cfg
        self._clock = clock
        self.params = params
        self.controller = PredictiveCutController(params, cfg)
        self.trace = AppliedPowerTrace()
        self.air_extrema = HourlyExtrema()
        # epoch of the indoor value: the last write of the temperature entity holding the value
        # VTherm passes, set by the HA handler; dates the observations, the freshness and
        # measurement_age_min. None with a known contact: the date of the value is unknown
        # (``value_date_source`` "unknown"): no observation, no resume, stale
        self.last_measurement_ts: float | None = None
        # set by the HA handler: "entity" | "vtherm" | "unknown" | "legacy"; None: nothing declared
        # (HA-free use). "unknown" forbids any observation and makes the value stale, whatever the
        # contact; "legacy"/None without any date: the historical path, dated now
        self.value_date_source: str | None = None
        # republication of the cached value at start: None (no restored state, or done),
        # (None, None) armed at load, (republished date, date of the last observation saved)
        self._republish: tuple | None = None
        # epoch of the last contact of the indoor sensor (VTherm's last_temperature_measure,
        # advanced by every message when its last seen option is set), set by the HA handler;
        # for the dead-sensor policy. See ``contact_ts``.
        self.last_contact_ts: float | None = None
        self._on_percent: float | None = None
        self._last_decision_ts: float | None = None
        self._last_setpoint: float | None = None
        self._last_decision: Decision | None = None
        self._last_u_applied: float | None = None
        self._last_inputs: dict = {}
        # an imposed stop (OFF, load shedding) happened: decide again at the first call
        # back in heat instead of waiting for the end of the previous cycle
        self._resume_pending = False
        # epoch to which a decision was deferred (end of a minimum duration less than
        # DECISION_EARLY_S away when it was due), None when nothing is deferred
        self._deferred_until: float | None = None
        # inputs of the last decision (setpoint, temperatures, mode, shedding, measurement time)
        self._decision_key: tuple | None = None
        # VTherm safety and dead sensor: set by the HA handler from VTherm's safety manager
        self.safety_probe: Callable[[], bool] | None = None
        # set by the HA handler: refreshes the contact date and the date of the value from Home
        # Assistant. Called at the start of every calculation, so that VTherm's direct call
        # (recalculate()) and the handler's call of one state change see the same dates: the
        # date of the value is part of the key of a repeated call (``REPEATED_CALL_S``)
        self.measurement_probe: Callable[[], None] | None = None
        self.dead_sensor_after_s: float = DEAD_SENSOR_DEFAULT_S
        self.dead_sensor_power: float = 0.0
        # power commanded while the sensor is silent: dead_sensor_power, or 0 when the option of
        # ``backup.py`` allows it; the outdoor history is kept whatever the state of the room
        self.backup = BackupPolicy()
        self.frost_requested: bool = False      # set by the HA handler at every calculation
        self.backup_reason: str | None = None   # of the last dead-sensor command
        self._sensor_dead = False
        self._safety_hold = False
        # the degraded episode (dead-sensor policy) for the alert: start, last usable
        # measurement, end
        self.degraded_since: float | None = None
        self.degraded_last_measurement: float | None = None
        self.degraded_last_value: float | None = None
        self.degraded_ended: float | None = None
        # date of the value at the start of the episode, and what ended it: "measurement"
        # (a value dated after the start) or "contact" (only a contact of the device)
        self.degraded_value_ts: float | None = None
        self.degraded_end_kind: str | None = None
        # value of the last assimilated measurement, and the restart hold of a degraded episode: after a restart,
        # VTherm dates its
        # measurement to its own start; that date is not a new measurement
        self._last_measured_value: float | None = None
        self._restart_hold: dict | None = None
        # relay guard (relay left closed after a 0 % command): status set by the HA handler
        self.relay_guard: dict = {"state": "idle", "corrections": 0}
        # setpoint missed while the slab cut holds the heating back: diagnostic only (limit.py)
        self.slab_limit = SlabLimitMonitor()
        # floor area the starting model was scaled with (set by the HA handler), None: power alone
        self.room_area_m2: float | None = None
        self.decisions = 0
        self._model_source = "none" if params is None else "configured"
        self._last_obs_ts: float | None = None
        self._last_learning_tick: float | None = None
        self.learning_interval_s = 1800.0
        # learning manager (prior + bounded multipliers, candidate and reference in parallel)
        self.manager: ModelManager | None = None
        # learning.enabled=False keeps the timestamped assimilation, the frozen forecasts and the
        # diagnostics but never proposes an adaptation (bench control, or a user opting out).
        # Only learning=None means no manager; without a model yet, the manager is created at
        # the first valid model
        self.learning_config = learning
        if learning is not None and params is not None:
            self.manager = ModelManager(params, learning, self.controller, prior_source)

    @property
    def model_source(self) -> str:
        return self.manager.source if self.manager is not None else self._model_source

    @model_source.setter
    def model_source(self, value: str) -> None:
        if self.manager is not None:
            self.manager.prior_source = value
        self._model_source = value

    @property
    def effective_params(self) -> FloorModelParams | None:
        return self.controller.params

    # -- VTherm facing ---------------------------------------------------

    @property
    def on_percent(self) -> float | None:
        return self._on_percent

    @property
    def calculated_on_percent(self) -> float:
        """Output before any VTherm override (safety manager, attributes); 0 when unknown."""
        return 0.0 if self._on_percent is None else self._on_percent

    def update_parameters(self, *args, **kwargs) -> None:
        """TPI-specific hook called by some VTherm services: FloorPredict has no TPI coefficients."""
        del args, kwargs

    @property
    def mode(self) -> str:
        return self.controller.state.mode

    def set_model(self, params: FloorModelParams | None, source: str) -> None:
        """Swap the thermal model, keeping the controller timing state."""
        saved = self.controller.save_state()
        self._decision_key = None
        self.slab_limit = SlabLimitMonitor()   # its figures rest on the former estimate
        self.params = params
        self.controller = PredictiveCutController(params, self.config)
        self.controller.load_state({"controller": saved["controller"], "observer": None})
        if params is not None and self.controller.state.mode == "fallback" and saved["controller"].get("mode") == "fallback":
            # a fresh model deserves a fresh chance
            self.controller.state.mode = "predictive"
            self.controller.state.fallback_reason = None
        self._model_source = source
        if self.manager is not None:
            if params is None:
                self.manager = None
            else:
                # the file becomes the prior: learning restarts from it
                self.manager.controller = self.controller
                self.manager.set_prior(params, source)
        elif params is not None and self.learning_config is not None:
            # first valid model after a start without one (no power configured): learn from it
            self.manager = ModelManager(params, self.learning_config, self.controller, source)
        self._last_decision_ts = None  # decide again at the next call

    def calculate(
        self,
        target_temp: float | None,
        current_temp: float | None,
        ext_current_temp: float | None,
        slope: float | None = None,
        hvac_mode=None,
        power_shedding: bool = False,
        off_reason=None,
        cycle_boundary: bool = False,
        force: bool = False,
        **_: object,
    ) -> float | None:
        """Refresh ``on_percent``; returns it. Signature compatible with VTherm's recalculate()."""
        del slope, off_reason
        if self.measurement_probe is not None:
            self.measurement_probe()
        now = self._clock()
        out = self._calculate(now, target_temp, current_temp, ext_current_temp, hvac_mode, power_shedding, cycle_boundary, force)
        self._watch_slab_limit(now, current_temp, target_temp)
        return out

    def _watch_slab_limit(self, now: float, current: float | None, target: float | None) -> None:
        """Feed the diagnostic of a heating limited by the estimated slab; no effect on the command."""
        inputs = self._last_inputs
        if (current is None or target is None or inputs["hvac_mode"] != HVAC_HEAT or inputs["power_shedding"]
                or self._sensor_dead or self._safety_hold or self._value_stale(now)):
            self.slab_limit.pause()
            return
        d = self._last_decision
        change = self.slab_limit.observe(now, float(current), float(target), d.held_back if d is not None else None)
        if change is None or self.manager is None:
            return
        f = self.slab_limit.figures()
        deficit, cut, seen = num(f["mean_deficit_c"] or 0.0), num(f["slab_cut_h"], 1), num(f["observed_h"], 1)
        text = (tr(f"consigne non atteinte (déficit moyen {deficit} °C) et chauffe coupée {cut} h par la dalle estimée, "
                   f"sur {seen} h observées",
                   f"setpoint not reached (mean deficit {deficit} °C) and heating cut for {cut} h by the estimated slab, "
                   f"over {seen} h observed") if change == "start"
                else tr(f"fin de la limitation par la dalle estimée (déficit moyen {deficit} °C, {cut} h de coupure)",
                        f"no longer limited by the estimated slab (mean deficit {deficit} °C, {cut} h of cut)"))
        self.manager._event(now, f"slab_limited_{change}", text)  # pylint: disable=protected-access

    def _calculate(self, now: float, target_temp, current_temp, ext_current_temp, hvac_mode,
                   power_shedding: bool, cycle_boundary: bool, force: bool) -> float | None:
        mode = str(hvac_mode) if hvac_mode is not None else HVAC_OFF
        self._last_inputs = {
            "target": target_temp,
            "current": current_temp,
            "ext": ext_current_temp,
            "hvac_mode": mode,
            "power_shedding": bool(power_shedding),
        }
        if current_temp is None:
            # unknown temperature: VTherm keeps the switch state when None (the controller
            # keeps its heating state too), unless the thermostat is OFF: the handler then
            # opens the relay, a stop the controller must know
            if mode != HVAC_HEAT:
                self._impose_stop(now, "off")
            self.controller.interrupt_persistence()
            self.controller.cancel_cut_forecasts()
            self._on_percent = None
            if self.manager is not None:
                self.manager.on_inactive(now, "no_temperature")
            return None
        self.air_extrema.record(now, float(current_temp))
        if mode != HVAC_HEAT or target_temp is None:
            self._impose_stop(now, "off")
            self._on_percent = 0.0
            if self.manager is not None:
                self.manager.on_inactive(now, "off")
            return 0.0
        if power_shedding:
            self._impose_stop(now, "shedding")
            self._on_percent = 0.0
            if self.manager is not None:
                self.manager.on_inactive(now, "shedding")
            return 0.0
        if self._dead_sensor(now) or self._restart_hold_applies(current_temp):
            # explicit policy for a dead sensor: the safety power, no decision on the model
            if not self._sensor_dead:
                self._sensor_dead = True
                self.degraded_since, self.degraded_last_measurement = now, self.contact_ts
                self.degraded_last_value = self._last_measured_value
                self.degraded_value_ts = self.last_measurement_ts
                self.degraded_ended = None
                self.degraded_end_kind = None
                if self.manager is not None:
                    self.manager._event(now, "degraded_start",  # pylint: disable=protected-access
                                        tr(f"absence de mesure de température récente (dernière le "
                                           f"{iso_utc(self.contact_ts)}) : chauffage en mode dégradé, "
                                           f"puissance de secours {100.0 * self.dead_sensor_power:.0f} %",
                                           f"no recent temperature reading (last one on {iso_utc(self.contact_ts)}): "
                                           f"heating in degraded mode, backup power {100.0 * self.dead_sensor_power:.0f}%"))
                self._impose_stop(now, "sensor_dead")
                # a pulse interrupted by the policy is not resumed when the sensor comes back,
                # however soon: the return takes the normal relight path
                self.controller.revoke_resume()
                _LOGGER.warning(
                    "%s - FloorPredict: no indoor measurement for more than %.0f min, dead sensor: safety power %.0f %%",
                    self.name, self.dead_sensor_after_s / 60.0, 100.0 * self.dead_sensor_power,
                )
            if self.manager is not None:
                self.manager.on_inactive(now, "sensor_dead")
            self._on_percent = self._backup_power(now)
            return self._on_percent
        if self._sensor_dead:
            # a new measurement: the next decision is the normal one (relight path, not a resume;
            # the permission is withdrawn again here in case a stop was imposed meanwhile)
            self._sensor_dead = False
            self.backup_reason = None
            self.controller.revoke_resume()
            self.degraded_ended = now
            value_back = self.last_measurement_ts is not None and (
                self.degraded_value_ts is None or self.last_measurement_ts > self.degraded_value_ts)
            self.degraded_end_kind = "measurement" if value_back else "contact"
            back = (tr(f"mesure de température revenue ({iso_utc(self.last_measurement_ts)})", f"temperature reading back ({iso_utc(self.last_measurement_ts)})") if value_back
                    else tr(f"contact de l'appareil rétabli ({iso_utc(self.contact_ts)}), sans nouvelle température", f"contact with the device back ({iso_utc(self.contact_ts)}), without a new temperature"))
            if self.manager is not None:
                self.manager._event(now, "degraded_end",  # pylint: disable=protected-access
                                    tr(f"{back} : fin du mode dégradé commencé le {iso_utc(self.degraded_since)}", f"{back}: end of the degraded mode started on {iso_utc(self.degraded_since)}"))
            _LOGGER.info("%s - FloorPredict: indoor measurement back, end of the dead-sensor policy", self.name)

        t_ext = ext_current_temp if ext_current_temp is not None else self._fallback_ext(current_temp)
        ctx = self._context(now, target_temp, power_shedding, ext_current_temp is not None, mode)
        if self.manager is not None:
            self._assimilate(now, float(current_temp), float(t_ext), ctx)
        decide = self._should_decide(now, current_temp, target_temp, cycle_boundary, force)
        # VTherm safety: its target is the technical setpoint of the 'safety' preset, not a
        # thermal demand; no decision, VTherm imposes its power
        self._safety_hold = bool(self.safety_probe()) if self.safety_probe is not None else False
        if self._safety_hold:
            decide = False
        key = (target_temp, current_temp, ext_current_temp, mode, bool(power_shedding), self.last_measurement_ts)
        if decide and self._repeated_call(now, key):
            decide = False
        if decide and not self._safety_trigger(current_temp, target_temp) and not self._slab_guard_due(now, float(t_ext)):
            deadline = self.controller.pending_deadline(now, DECISION_EARLY_S)
            if deadline is not None:
                # the minimum duration ends in less than DECISION_EARLY_S: decide at its end,
                # not now (the current command goes on until then)
                self._deferred_until = deadline
                decide = False
        if decide:
            self._deferred_until = None
            u_applied = self._applied_since_last_decision(now)
            segs = None
            if self.manager is not None and self.controller.observer is not None and self.controller.observer.state is not None:
                last = self.controller.observer.state.last_ts
                segs = self.trace.segments(last, now) if last is not None else []
            # a resume after an imposed stop needs a fresh measurement of known age
            fresh = self.last_measurement_ts is not None and not ctx["stale"]
            d = self.controller.update(now, float(current_temp), float(t_ext), float(target_temp), u_applied, segs=segs,
                                       sensor_fresh=fresh)
            self._last_u_applied = u_applied
            self._last_decision = d
            prev_ts = self._last_decision_ts
            self._last_decision_ts = now
            self._decision_key = key
            self._resume_pending = False
            self._last_setpoint = target_temp
            self._on_percent = d.on_percent
            self.decisions += 1
            if self.manager is not None:
                dsegs = self.trace.segments(prev_ts, now) if prev_ts is not None else []
                self.manager.after_decision(now, d.on_percent, d.reason, float(t_ext), float(target_temp), dsegs, ctx)
            _LOGGER.debug(
                "%s - FloorPredict decision: on_percent=%.3f reason=%s mode=%s peak=%s u_applied=%s",
                self.name, d.on_percent, d.reason, d.mode,
                None if d.peak_c is None else round(d.peak_c, 3), u_applied,
            )
        elif self._on_percent is None:
            self._on_percent = 0.0
        return self._on_percent

    def _restart_hold_applies(self, current_temp: float) -> bool:
        """A degraded episode restored at a restart goes on until a usable measurement: a
        measurement time later than the first one seen after the restart (VTherm dates its
        measurement to its own start), or a value different from the last usable measurement (a
        measurement taken while Home Assistant was down). The start timestamp alone never ends it."""
        hold = self._restart_hold
        if hold is None:
            return False
        ts = self.contact_ts
        if ts is None:
            return True
        if hold.get("first_ts") is None:
            hold["first_ts"] = ts
        last_value = hold.get("last_value")
        changed = last_value is None or abs(float(current_temp) - float(last_value)) > 0.005
        if ts > hold["first_ts"] or changed:
            self._restart_hold = None
            return False
        return True

    def note_relay_mismatch(self, start: float, end: float, text: str) -> None:
        """The relay was seen closed while the applied power recorded from the receipts was 0 %: the window is
        excluded from the learning, nothing is invented about the energy."""
        if self.manager is not None:
            self.manager.learner.buffer.exclude(start, max(end, start + 1.0), "relay_mismatch")
            self.manager._event(end, "relay_mismatch", text)  # pylint: disable=protected-access

    def note_relay_event(self, ts: float, kind: str, text: str) -> None:
        if self.manager is not None:
            self.manager._event(ts, kind, text)  # pylint: disable=protected-access

    def _dead_sensor(self, now: float) -> bool:
        """No contact of the indoor sensor for more than ``dead_sensor_after_s`` (on the
        contact date: a plateau of a sensor that keeps sending is not a dead sensor
        when VTherm's last seen option is set)."""
        contact = self.contact_ts
        if contact is None or not self.dead_sensor_after_s:
            return False
        return now - contact > self.dead_sensor_after_s

    def set_value_date(self, ts: float | None, source: str, value: float | None = None) -> None:
        """Date of the indoor value VTherm passes, from the HA handler; None: unknown.

        After a restart the sensor republishes its cached value with a new date. The first value
        dated after the restored state, when it equals the last observation saved and is dated
        later, is that republication: it keeps the observation's date (no artificial observation,
        true age). A different value is a reading taken meanwhile."""
        rp = self._republish
        if rp is not None and ts is not None and value is not None:
            if rp[0] is None:
                last_ts, last_value = self._last_obs_ts, self._last_measured_value
                if last_ts is not None and last_value is not None and abs(value - last_value) <= 1e-9 and ts > last_ts:
                    self._republish = (ts, last_ts)
                    ts = last_ts
                else:
                    self._republish = None
            elif ts == rp[0]:
                ts = rp[1]
            else:
                self._republish = None
        self.last_measurement_ts = ts
        self.value_date_source = source

    @property
    def value_date_unknown(self) -> bool:
        """No date is established for the value in use: declared unknown by the handler
        (whatever the contact), or a contact known without a value
        date. Never assimilated, always stale; the dead-sensor policy stays on the contact."""
        if self.value_date_source == "unknown":
            return True
        return self.last_measurement_ts is None and self.last_contact_ts is not None

    def _value_stale(self, now: float) -> bool:
        """The value is older than the freshness limit, or its date is unknown."""
        if self.value_date_unknown:
            return True
        return self.last_measurement_ts is not None and now - self.last_measurement_ts > STALE_SENSOR_S

    @property
    def contact_ts(self) -> float | None:
        """Last contact of the indoor sensor: VTherm's date, never older than the value date
        (equal to it without the last seen option, or when the handler gives only one)."""
        dates = [t for t in (self.last_contact_ts, self.last_measurement_ts) if t is not None]
        return max(dates) if dates else None

    @property
    def dead_sensor_command(self) -> float:
        """Power commanded by the dead-sensor policy (OFF and load shedding still stop the heating)."""
        return 0.0 if self.backup_reason == "mild" else max(0.0, min(1.0, float(self.dead_sensor_power)))

    def _backup_power(self, now: float) -> float:
        """Power of the dead-sensor policy now; a change of its reason that changes the power is
        written in the journal."""
        reason, before = self.backup.reason(now, self.frost_requested), self.backup_reason
        self.backup_reason = reason
        power = self.dead_sensor_command
        if self.manager is not None and (reason == "mild") != (before == "mild"):
            self.manager._event(now, "backup_power", tr(*BACKUP_TEXT[reason])  # pylint: disable=protected-access
                                + f" : puissance de secours {100.0 * power:.0f} %")
        return power

    def _repeated_call(self, now: float, key: tuple) -> bool:
        """Second call of the same evaluation (see ``REPEATED_CALL_S``)."""
        return (
            self._decision_key is not None
            and key == self._decision_key
            and self._last_decision_ts is not None
            and 0.0 <= now - self._last_decision_ts <= REPEATED_CALL_S
        )

    def _impose_stop(self, now: float, reason: str) -> None:
        """The relay is opened outside the controller: a pulse in progress ends now
        (dates, heating state, pulse count stay true) and the next call in heat decides."""
        self._decision_key = None
        self.controller.stop_imposed(now, reason)
        self.controller.interrupt_persistence()
        self.controller.cancel_cut_forecasts()
        self._resume_pending = True
        self._deferred_until = None

    def _context(self, now: float, target: float, shedding: bool, has_outdoor: bool, mode: str = HVAC_HEAT) -> dict:
        return {
            "setpoint": target,
            "shedding": bool(shedding),
            "hvac_heat": mode == HVAC_HEAT,
            "has_outdoor": has_outdoor,
            "stale": self._value_stale(now),
            "heating": self.controller.state.heating,
        }

    def _assimilate(self, now: float, t_air: float, t_ext: float, ctx: dict) -> None:
        """Feed the new observation (VTherm's measurement time) once, at its timestamp."""
        if self.value_date_unknown:
            # no date established for the value: nothing to observe
            return
        obs_ts = self.last_measurement_ts
        if obs_ts is None:
            # no provenance declared and no date at all: the value is dated now (historical path)
            obs_ts = now
        if self._last_obs_ts is not None and obs_ts <= self._last_obs_ts:
            return
        obs = self.controller.observer
        if obs is None:
            return
        if obs.state is None or obs.state.last_ts is None:
            segs: list = []
        else:
            t0 = obs.state.last_obs_ts if obs.state.last_obs_ts is not None else obs.state.last_ts
            segs = self.trace.segments(min(t0, obs_ts), max(obs.state.last_ts, obs_ts))
        inn = self.manager.observe(obs_ts, t_air, t_ext, segs, now, ctx)
        if inn is not None:
            self._last_obs_ts = obs_ts
            self._last_measured_value = float(t_air)

    def learning_due(self, now: float | None = None) -> bool:
        if self.manager is None:
            return False
        now = self._clock() if now is None else now
        return self._last_learning_tick is None or now - self._last_learning_tick >= self.learning_interval_s

    def _learning_ctx(self, now: float) -> dict:
        inputs = self._last_inputs or {}
        return self._context(now, inputs.get("target"), bool(inputs.get("power_shedding")), inputs.get("ext") is not None, inputs.get("hvac_mode", HVAC_HEAT))

    def learning_prepare(self) -> dict | None:
        """On the event loop: validation checks and an immutable snapshot for the scoring."""
        if self.manager is None:
            return None
        now = self._clock()
        self._last_learning_tick = now
        return self.manager.prepare(now, self._learning_ctx(now))

    def learning_compute(self, snap: dict) -> dict:
        """CPU-bound, pure: run it in an executor."""
        return self.manager.compute(snap)

    def learning_apply(self, result: dict | None) -> str | None:
        """Back on the event loop: a result computed before any new decision is applied, else discarded."""
        if self.manager is None:
            return None
        now = self._clock()
        return self.manager.finish(result, now, self._learning_ctx(now))

    def learning_release(self, snap: dict | None, error: str | None = None) -> bool:
        """Back on the event loop after a computation lost to an exception: give its daily slot
        back. A snapshot of another manager or an older reservation changes nothing."""
        if self.manager is None:
            return False
        return self.manager.release(snap, error)

    def learning_tick(self, now: float | None = None) -> str | None:
        """Synchronous form (tests, benches): prepare, compute, apply in one call."""
        if self.manager is None:
            return None
        if now is not None:
            saved, self._clock = self._clock, (lambda: now)
        try:
            snap = self.learning_prepare()
            return self.learning_apply(self.learning_compute(snap)) if snap is not None else None
        finally:
            if now is not None:
                self._clock = saved

    def reset_learning(self) -> None:
        self._decision_key = None
        if self.manager is not None:
            self.manager.reset_learning(self._clock())

    def _fallback_ext(self, current_temp: float) -> float:
        # no outdoor sensor: assume a mild deficit so the free-rise prediction stays conservative
        return current_temp - 10.0

    @property
    def next_decision_ts(self) -> float | None:
        """Epoch of a deferred decision (end of a minimum duration), None when none is pending:
        the HA handler makes sure the algorithm is called again at that time."""
        return self._deferred_until

    def seconds_until_next_decision(self) -> float | None:
        if self._deferred_until is None:
            return None
        return max(0.0, self._deferred_until - self._clock())

    @property
    def reevaluation_ts(self) -> float | None:
        """End of the minimum on (full power) or off time that held the last decision, when it
        falls within one cycle after it; None otherwise. Derived from the controller state and
        the last decision time, so it survives a restart."""
        if self._last_decision_ts is None:
            return None
        return self.controller.pending_deadline(self._last_decision_ts, self.cycle_s)

    @property
    def partial_end_call_ts(self) -> float | None:
        """Epoch at which the algorithm must be called before the end of the partial cycle in
        force (``PARTIAL_END_LEAD_S`` before it), None when no partial cycle commanded by
        FloorPredict is in progress."""
        if self._last_decision_ts is None or self._on_percent is None or not self.controller.state.heating:
            return None
        if not 0.0 < self._on_percent < 1.0:
            return None
        end = self._last_decision_ts + self.cycle_s
        planned = self.controller.state.planned_off_ts
        at = end - PARTIAL_END_LEAD_S
        if planned is not None:
            at = max(at, planned + 1.0)
        return min(at, end - 0.5)

    @property
    def sensor_dead(self) -> bool:
        """The dead-sensor policy applies (degraded mode)."""
        return self._sensor_dead

    @property
    def partial_end_lead_s(self) -> float | None:
        """Effective lead of the end-of-partial call before the end of the partial cycle (s).
        PARTIAL_END_LEAD_S nominally; less when the heated fraction ends later than that (the call
        waits for its end + 1 s), down to 0.5 s for a fraction ending in the last second of the
        cycle (the call then cuts at most the last 0.5 s of heating). A late callback repeats the
        partial pulse only beyond this effective lead."""
        at = self.partial_end_call_ts
        if at is None or self._last_decision_ts is None:
            return None
        return self._last_decision_ts + self.cycle_s - at

    @property
    def next_call_ts(self) -> float | None:
        """Earliest epoch at which the HA handler must call the algorithm: a deferred decision
        (point 1), the end of a partial cycle or the end of the minimum duration that held the
        last decision; None when none is pending. While VTherm's safety holds the decisions or
        the dead-sensor policy applies, none is published: no decision could consume it, and a due
        time left in the past would be re-armed by the handler again and again. The past due times make the first
        normal call decide."""
        if self._safety_hold or self._sensor_dead:
            return None
        due = [t for t in (self._deferred_until, self.partial_end_call_ts, self.reevaluation_ts) if t is not None]
        return min(due) if due else None

    def seconds_until_next_call(self) -> float | None:
        ts = self.next_call_ts
        return None if ts is None else max(0.0, ts - self._clock())

    def _should_decide(self, now: float, current: float, target: float, cycle_boundary: bool, force: bool) -> bool:
        if force or self._resume_pending or self._last_decision_ts is None:
            return True
        if self._deferred_until is not None and now >= self._deferred_until:
            return True
        reevaluation = self.reevaluation_ts
        if reevaluation is not None and now >= reevaluation:
            return True
        partial_end = self.partial_end_call_ts
        if partial_end is not None and now >= partial_end:
            return True
        if self._last_setpoint is not None and abs(target - self._last_setpoint) > 1e-6:
            return True
        if now - self._last_decision_ts >= self.cycle_s - DECISION_EARLY_S:
            return True
        if cycle_boundary and now - self._last_decision_ts >= 0.5 * self.cycle_s:
            return True
        return self._safety_trigger(current, target)

    def _safety_trigger(self, current: float, target: float) -> bool:
        """Mid-cycle safety: the hard cut and the fallback cut are applied immediately, never
        deferred."""
        if self._on_percent and current >= target + self.config.hard_cut_delta_c:
            return True
        return bool(
            self._on_percent
            and self.controller.state.mode == "fallback"
            and current >= target + self.config.fallback_hi_c
        )

    def _slab_guard_due(self, now: float, t_ext: float) -> bool:
        """The slab safeguard of the controller would cut at this decision: the slab estimated
        *now* (observer propagated to this instant through the applied power, without changing
        it) reaches ``slab_cut_c``. Such a decision is never deferred:
        the protections keep their priority over the deadline. Estimated slab, not a surface
        measurement."""
        if not self._on_percent:
            return False
        obs = self.controller.observer
        if obs is None or obs.state is None:
            return False
        last = obs.state.last_ts
        segs = self.trace.segments(last, now) if last is not None else None
        x = obs.peek(now, segs, float(self._on_percent), t_ext)
        return x is not None and x[IDX_SLAB] >= self.config.slab_cut_c

    def _applied_since_last_decision(self, now: float) -> float | None:
        if self._last_decision_ts is None:
            return None
        u = self.trace.mean(self._last_decision_ts, now)
        if u is None:
            return self._on_percent
        return u

    # -- actuator feedback ---------------------------------------------

    def on_command_receipt(self, receipt) -> None:
        """Scheduler receipt (vtherm_api AppliedCommandReceipt)."""
        applied = getattr(receipt, "applied_on_percent", None)
        if applied is None:
            return
        mode = str(getattr(receipt, "hvac_mode", HVAC_HEAT))
        cycle = getattr(receipt, "cycle_duration_sec", None)
        try:
            cycle = float(cycle) if cycle is not None else None
        except (TypeError, ValueError):
            cycle = None
        self.trace.record(self._clock(), applied if mode == HVAC_HEAT else 0.0, cycle)

    def update_realized_power(self, realized_percent: float) -> None:
        """VTherm clamped or overrode the output (safety, max_on_percent)."""
        self.trace.record(self._clock(), realized_percent)

    def notify_off(self) -> None:
        self.trace.record(self._clock(), 0.0)

    # -- services ------------------------------------------------------------

    def reset(self) -> None:
        self.controller = PredictiveCutController(self.params, self.config)
        if self.manager is not None:
            self.manager.controller = self.controller
            self.manager._apply_current(None)
        self._last_obs_ts = None
        self._on_percent = None
        self._last_decision_ts = None
        self._last_decision = None
        self._resume_pending = False
        self._deferred_until = None
        self._decision_key = None
        self.slab_limit = SlabLimitMonitor()
        self.decisions = 0

    # -- persistence -------------------------------------------------------

    def save_state(self) -> dict:
        return {
            "version": STATE_SCHEMA_VERSION,
            "saved_at": self._clock(),
            "controller": self.controller.save_state(),
            "trace": self.trace.to_dict(),
            "air_extrema": self.air_extrema.to_dict(),
            "last_decision_ts": self._last_decision_ts,
            "last_setpoint": self._last_setpoint,
            "on_percent": self._on_percent,
            "decisions": self.decisions,
            "resume_pending": self._resume_pending,
            "last_obs_ts": self._last_obs_ts,
            "last_measured_value": self._last_measured_value,
            "outdoor_history": self.backup.to_dict(),
            "slab_limit": self.slab_limit.to_dict(),
            # degraded episode in force (dead-sensor policy): restored at the next start
            "degraded": {
                "since": self.degraded_since,
                "last_measurement": self.degraded_last_measurement,
                "last_value": self.degraded_last_value,
                "value_ts": self.degraded_value_ts,
            } if self._sensor_dead else None,
            # learning: multipliers, buffer, frozen forecasts; kept whatever the stop duration
            "learning": self.manager.to_dict() if self.manager is not None else None,
        }

    def _base_change(self, learning: dict, attestation: dict | None) -> tuple[str | None, str | None]:
        """Compare the base the saved learning refers to with the current one.

        Returns ``(change, attested)``: ``change`` is None when the saved learning applies
        to the current base, else a description; ``attested`` describes an adoption of the
        current identity by an explicit attestation for a state saved without identity."""
        current = self.manager.base_id
        saved = (learning.get("base") or {}).get("id")
        if saved == current:
            return None, None
        if saved is None:
            att = attestation if isinstance(attestation, dict) else {}
            saved_prior = (learning.get("state") or {}).get("prior_version")
            if att.get("prior_version") and att.get("prior_version") == saved_prior and att.get("base_id") == current:
                return None, tr(f"identité {current} attestée pour un état sans identité ({att.get('evidence') or 'sans justification'})", f"identity {current} attested for a state without identity ({att.get('evidence') or 'no justification'})")
            return tr("identité absente", "identity missing"), None
        return f"{saved}", None

    @staticmethod
    def _learning_kept_across_base_change(learning: dict) -> dict:
        """Raw measurements and the monotone sequence count survive a base change; the
        multipliers, reference, refusals and forecasts referred to the old base."""
        st = learning.get("state") or {}
        total = st.get("sequences_total", st.get("sequences_seen", 0))
        return {
            "state": {"prior_version": PRIOR_VERSION, "sequences_total": int(total or 0),
                      "sequence_marks": st.get("sequence_marks")},
            "buffer": learning.get("buffer"),
            "events": learning.get("events"),
        }

    @staticmethod
    def _learning_taken_over(learning: dict) -> dict:
        """Learning of a state taken over from FloorPI, the plugin under its former name, whose
        base identity is the current one: same seven parameters, same power, same multiplier
        convention. The name FloorPI gave to that prior is then only a label: it is rewritten and
        the learning is kept. Without the takeover mark a different label still resets."""
        st = learning.get("state")
        if not isinstance(st, dict) or not st.get("prior_version") or st.get("prior_version") == PRIOR_VERSION:
            return learning
        return {**learning, "state": {**st, "prior_version": PRIOR_VERSION}}

    def load_state(self, data: dict | None, attestation: dict | None = None) -> bool:
        """Restore a saved state. ``attestation``: explicit attestation of the base identity
        for a state saved before 0.4.3 (``legacy-base-v11.json``), or None."""
        if not data or data.get("version") != STATE_SCHEMA_VERSION:
            return False
        self._decision_key = None
        saved_at = data.get("saved_at")
        now = self._clock()
        learning = data.get("learning")
        change = attested = None
        if self.manager is not None and isinstance(learning, dict) and learning:
            change, attested = self._base_change(learning, attestation)
            if change is not None:
                learning = self._learning_kept_across_base_change(learning)
            elif attested is None and isinstance(data.get("imported_from"), dict):
                learning = self._learning_taken_over(learning)
        stale = not isinstance(saved_at, (int, float)) or now - saved_at > STATE_MAX_AGE_S
        # a degraded episode is a fault, not a thermal estimate: restored whatever the age of the
        # thermal state; stale slab and wall estimates are still dropped below
        self._restore_degraded(data.get("degraded"))
        self.backup.load(data.get("outdoor_history"), now)
        if change is None:
            self.slab_limit.load(data.get("slab_limit"), now)
        if stale or change is not None:
            if stale:
                _LOGGER.info("%s - FloorPredict saved state is stale or undated, starting fresh (learning kept)", self.name)
            if self.manager is not None:
                self.manager.load(learning, thermal_state_kept=False, now=now)
                self._note_base(now, change, attested)
            if stale:
                return False
            # base change: the controller timing is kept, the observer restarts from the
            # reading and every pending forecast (learning and controller) is dropped
            ok = self.controller.load_state({"controller": (data.get("controller") or {}).get("controller"), "observer": None})
            self.controller.clear_forecasts()
            self._last_obs_ts = None
        else:
            ok = self.controller.load_state(data.get("controller"))
            # the restart is an unknown period (excluded from the learning buffer): the proof
            # of divergence or recovery never joins readings from both sides of it; the
            # estimated temperatures and the mode are kept
            self.controller.interrupt_persistence()
            self._last_obs_ts = data.get("last_obs_ts")
            if self.manager is not None:
                self.manager.load(learning, thermal_state_kept=True, now=now, saved_at=saved_at)
                self._note_base(now, None, attested)
        st = self.controller.state
        if self.params is not None and st.mode == "fallback" and st.fallback_since is None:
            # fallback inherited from a run without model, not from a divergence
            st.mode = "predictive"
            st.fallback_reason = None
        # due times that fell inside the interruption cannot be checked
        self.controller.cut_forecasts.expire_before(now)
        self.trace.load(data.get("trace"))
        self.air_extrema.load(data.get("air_extrema"))
        self._last_decision_ts = data.get("last_decision_ts")
        self._last_setpoint = data.get("last_setpoint")
        self._on_percent = data.get("on_percent")
        self.decisions = int(data.get("decisions", 0))
        self._resume_pending = bool(data.get("resume_pending", False))
        value = data.get("last_measured_value")
        self._last_measured_value = float(value) if isinstance(value, (int, float)) else None
        self._republish = (None, None) if self._last_obs_ts is not None and self._last_measured_value is not None else None
        # a restart longer than a cycle: decide again right away
        if self._last_decision_ts is not None and self._clock() - self._last_decision_ts > self.cycle_s:
            self._last_decision_ts = None
        if change is not None:
            self._last_decision_ts = None
        return ok

    def _restore_degraded(self, degraded) -> None:
        """A degraded episode was in force at the save: it goes on until a usable measurement
        (restart hold); VTherm's start stamp alone never ends it."""
        if not isinstance(degraded, dict) or not isinstance(degraded.get("since"), (int, float)):
            return
        self._sensor_dead = True
        self.degraded_since = float(degraded["since"])
        lm, lv = degraded.get("last_measurement"), degraded.get("last_value")
        self.degraded_last_measurement = float(lm) if isinstance(lm, (int, float)) else None
        self.degraded_last_value = float(lv) if isinstance(lv, (int, float)) else None
        vt = degraded.get("value_ts")
        self.degraded_value_ts = float(vt) if isinstance(vt, (int, float)) else self.degraded_last_measurement
        self.degraded_ended = None
        self.degraded_end_kind = None
        self._restart_hold = {"last_value": self.degraded_last_value, "first_ts": None}
        if self._last_measured_value is None and self.degraded_last_value is not None:
            self._last_measured_value = self.degraded_last_value

    def _note_base(self, now: float, change: str | None, attested: str | None) -> None:
        m = self.manager
        if change is not None:
            text = tr(f"base du modèle changée ({change} → {m.base_id}) : multiplicateurs remis à 1, repère, refus et prévisions effacés, observateur réinitialisé ; mesures brutes conservées", f"base of the model changed ({change} → {m.base_id}): multipliers back to 1, reference, refusals and forecasts cleared, observer restarted; raw measurements kept")
            m._event(now, "base_changed", text)
            _LOGGER.warning("%s - FloorPredict %s", self.name, text)
        elif attested is not None:
            m._event(now, "base_attested", attested)
            _LOGGER.info("%s - FloorPredict %s", self.name, attested)

    # -- diagnostics ---------------------------------------------------------

    def _usage_diagnostics(self, now: float) -> dict:
        """Values of the user panel that the dashboard engine cannot compute."""
        on_s, covered_s = self.trace.integral(now - 86400.0, now)
        air_min, air_max = self.air_extrema.extrema(now)
        out = {
            # full-power equivalent heating time over the last 24 h (applied power, scheduler receipts)
            "heating_hours_24h": round(on_s / 3600.0, 2) if covered_s > 0 else None,
            "heating_ratio_24h": round(on_s / covered_s, 3) if covered_s > 0 else None,
            "heating_window_h": round(covered_s / 3600.0, 1),
            "air_min_24h_c": air_min,
            "air_max_24h_c": air_max,
            "last_measurement_iso": iso_utc(self.last_measurement_ts),
            "measurement_age_min": None
            if self.last_measurement_ts is None
            else round(max(0.0, now - self.last_measurement_ts) / 60.0, 1),
            # last contact of the sensor: later than the value on a plateau only with
            # VTherm's last seen option
            "last_contact_iso": iso_utc(self.contact_ts),
            "contact_age_min": None if self.contact_ts is None else round(max(0.0, now - self.contact_ts) / 60.0, 1),
        }
        inputs = self._last_inputs
        if inputs and (inputs.get("hvac_mode") != HVAC_HEAT or inputs.get("power_shedding")):
            # the controller is not consulted: its last forecasts no longer apply
            out["next_event"] = {"kind": None, "at_iso": None, "in_min": None, "temp_c": None}
            out["relight_forecast"] = None
        return out

    def diagnostics(self) -> dict:
        now = self._clock()
        out = dict(self.controller.diagnostics(now))
        d = self._last_decision
        out.update(
            {
                "on_percent": self._on_percent,
                "decisions": self.decisions,
                "last_decision_age_min": None
                if self._last_decision_ts is None
                else round((now - self._last_decision_ts) / 60.0, 1),
                "last_decision_reason": d.reason if d else None,
                # a decision deferred to the end of a minimum on/off time
                "deferred_decision_iso": iso_utc(self._deferred_until),
                "partial_end_call_iso": iso_utc(self.partial_end_call_ts),
                "partial_end_lead_s": None if self.partial_end_lead_s is None else round(self.partial_end_lead_s, 3),
                "reevaluation_iso": iso_utc(self.reevaluation_ts),
                "sensor_dead": self._sensor_dead,
                "dead_sensor_after_min": round(self.dead_sensor_after_s / 60.0, 1) if self.dead_sensor_after_s else None,
                "dead_sensor_power": self.dead_sensor_power,
                "backup_reason": self.backup_reason if self._sensor_dead else None,
                "backup_mild_cut": self.backup.config.mild_cut,
                "outdoor_mild_since_iso": iso_utc(self.backup.mild_since),
                "outdoor_last_iso": iso_utc(self.backup.last_ts),
                "vtherm_safety_hold": self._safety_hold,
                "degraded_since_iso": iso_utc(self.degraded_since) if self._sensor_dead else None,
                "degraded_last_measurement_iso": iso_utc(self.degraded_last_measurement) if self._sensor_dead else None,
                "degraded_ended_iso": iso_utc(self.degraded_ended),
                "degraded_restart_hold": self._restart_hold is not None,
                "relay_guard": dict(self.relay_guard),
                "slab_limited": self.slab_limit.active_since is not None,
                "slab_limited_since_iso": iso_utc(self.slab_limit.active_since),
                "slab_limit": self.slab_limit.figures(),
                "room_area_m2": self.room_area_m2,
                # on_percent of the latest cycle command received from the scheduler
                # (the power being applied now, not the mean over the last decision interval)
                "applied_power_current_cycle": self.trace.last,
                # mean power actually applied between the two last decisions (observer input)
                "applied_power_mean_last_interval": self._last_u_applied,
                # the indoor sensor is older than the freshness limit (distinct from a confirmed
                # divergence of the model, see fallback_reason / divergence)
                "sensor_stale": self._value_stale(now),
                "value_date_source": self.value_date_source,
                "model_source": self.model_source,
                "plugin_version": PLUGIN_VERSION,
                "inputs": dict(self._last_inputs),
            }
        )
        out.update(self._usage_diagnostics(now))
        if self.manager is not None:
            out["learning"] = self.manager.diagnostics()
            out["declared_power_w"] = self.params.power_w if self.params is not None else None
        p = self.effective_params
        if p is not None:
            out["model"] = {
                "power_w": p.power_w,
                "C_s": round(p.C_s, 1), "C_a": round(p.C_a, 1), "C_w": round(p.C_w, 1),
                "G_sa": round(p.G_sa, 2), "G_aw": round(p.G_aw, 2), "G_ae": round(p.G_ae, 2), "G_we": round(p.G_we, 2),
                "tau_h": [round(t, 1) for t in DiscreteModel(p).time_constants_h()],
            }
        else:
            out["model"] = None
        return out
