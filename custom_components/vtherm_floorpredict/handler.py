# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
# pylint: disable=line-too-long
"""FloorPredict algorithm handler: the only code that touches the VTherm runtime."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.components import persistent_notification
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    CONF_BACKUP_MILD_CUT,
    CONF_BACKUP_OUTDOOR_DURATION_H,
    CONF_BACKUP_OUTDOOR_MAX_AGE_H,
    CONF_BACKUP_OUTDOOR_MIN_C,
    CONF_HARD_CUT_DELTA_C,
    CONF_MARGIN_C,
    CONF_MIN_OFF_MIN,
    CONF_MINIMAL_ACTIVATION_DELAY,
    CONF_MINIMAL_DEACTIVATION_DELAY,
    CONF_MODEL_FILE,
    CONF_PARTIAL_PULSE,
    CONF_POWER_W,
    CONF_RELIGHT_DELTA_C,
    CONF_ROOM_AREA_M2,
    CONF_TARGET_VTHERM,
    DEFAULT_OPTIONS,
    DIAGNOSTIC_SENSOR_UNIQUE_ID_PREFIX,
    DOMAIN,
    EVENT_FLOORPREDICT,
    MODEL_DIR,
    RECALC_INTERVAL_SEC,
    SIGNAL_FLOORPREDICT_TARGET_UPDATED,
    VT_DOMAIN,
    diag_update_signal,
)
from . import vtherm_access
from .floorpredict.algo import FloorPredictAlgorithm
from .floorpredict.backup import BackupConfig, BackupPolicy
from .floorpredict.learning import LearningConfig
from .floorpredict.controller import ControllerConfig
from .floorpredict.model import PRIOR_VERSION, FloorModelParams
from .floorpredict.texts import set_language, tr
from .hvac_mode import HVAC_HEAT, HVAC_OFF
from .messages import Messages
from .state_store import FloorPredictStateStore, former_storage_key, legacy_storage_key, uid_storage_key

if TYPE_CHECKING:
    from vtherm_api.interfaces import InterfaceThermostatRuntime

_LOGGER = logging.getLogger(__name__)


# A model file holds a few parameters (about 1 kB); the attestation file one entry per
# thermostat. Larger files are refused before parsing; the current model
# is then kept. The path policy is unchanged: an absolute path stays a documented feature.
MAX_JSON_FILE_BYTES = 64 * 1024


def _read_json_bounded(path: str) -> object:
    """Blocking, bounded read of a JSON file: ValueError if larger than MAX_JSON_FILE_BYTES."""
    with open(path, "rb") as f:
        raw = f.read(MAX_JSON_FILE_BYTES + 1)
    if len(raw) > MAX_JSON_FILE_BYTES:
        raise ValueError(f"file larger than {MAX_JSON_FILE_BYTES} bytes, refused before parsing")
    return json.loads(raw.decode("utf-8"))


def _read_model_file(path: str) -> dict | None:
    """Blocking read of the model JSON (run in the executor)."""
    if not os.path.isfile(path):
        return None
    data = _read_json_bounded(path)
    if not isinstance(data, dict):
        raise ValueError("the model file is not a JSON object")
    return data


# Explicit attestation of the base identity of states saved before 0.4.3.
# The hyphen keeps it apart from any model file name derived from a thermostat name.
LEGACY_ATTESTATION_FILE = "legacy-base-v11.json"


def _read_attestation(path: str, unique_id: str | None) -> dict | None:
    """Blocking read of this thermostat's entry in the attestation file (executor)."""
    if not unique_id or not os.path.isfile(path):
        return None
    try:
        data = _read_json_bounded(path)
    except (OSError, ValueError) as err:
        _LOGGER.error("FloorPredict attestation file %s unreadable: %s", path, err)
        return None
    entry = data.get(str(unique_id)) if isinstance(data, dict) else None
    return entry if isinstance(entry, dict) else None


# the deferred call is made this long after the deadline, so that the algorithm clock (wall
# time) is past it when the loop timer (monotonic) fires
DEFERRED_DECISION_MARGIN_S = 0.05

# Alert of the degraded mode (dead-sensor policy): one local persistent notification per thermostat, identified and
# updated, created when
# the policy starts (after the delay already retained, no other delay) and updated when a usable
# measurement comes back. It never changes the command or the learning.
# While it lasts: a priority alert as soon as the outdoor temperature falls under the threshold of the
# backup settings (armed again DEGRADED_COLD_REARM_C above it), and a daily reminder.
DEGRADED_REMINDER_S = 24 * 3600.0
DEGRADED_COLD_REARM_C = 1.0
FROST_PRESET = "frost"
# power per m2 of room outside of which the area or the power is worth checking (warning only: the
# area is used anyway). Wide on purpose, a judgment and not a standard.
USUAL_DENSITY_W_M2 = (30.0, 200.0)


# Relay guard:
# VTherm 10.6.2 skips the turn_off of a 0 % cycle started while the turn_on of a cycle restart is
# still in flight, and the relay may stay closed for a whole cycle while the receipt says 0 %.
# After every effective 0 % demand (scheduler, OFF, load shedding), the relay is checked at these
# delays after the demand (bounded follow-up, no loop), corrected at most RELAY_GUARD_MAX_OFF
# times, and an unconfirmed stop is notified. The closing commands really sent to each relay are
# recorded (service calls seen on the bus); an "off" state older than the last of them is no proof
# of the stop, whatever its age: the closing may still land.
RELAY_GUARD_CHECKS_S = (5.0, 15.0, 30.0)
RELAY_GUARD_MAX_OFF = 2
RELAY_GUARD_COMMAND_WAIT_S = 5.0   # longest wait of a scheduler command behind a guard command
RELAY_GUARD_MAX_RECONCILE = 3      # re-applications of the latest demand after a late guard command


def _duration(seconds: float) -> str:
    minutes = max(0, int(round(seconds / 60.0)))
    return f"{minutes // 60} h {minutes % 60:02d} min"


def _duration_s(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds} s" if seconds < 120 else f"{seconds // 60} min {seconds % 60:02d} s"


def _vtherm_device_power_w(entry_infos: dict) -> float:
    """Nominal power from the VTherm entry (``device_power`` + ``power_unit``), 0 when absent."""
    try:
        power = float(entry_infos.get("device_power") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if str(entry_infos.get("power_unit", "w")).lower() == "kw":
        power *= 1000.0
    return power if power > 0 else 0.0


class FloorPredictHandler:
    """Lifecycle, scheduler binding and control loop of one FloorPredict thermostat."""

    _command_seq = 0      # class default: also defined for an instance built without __init__

    def __init__(self, thermostat: "InterfaceThermostatRuntime") -> None:
        self._thermostat = thermostat
        self._store: FloorPredictStateStore | None = None
        self._recalc_timer_remove = None
        self._deferred_remove = None
        self._deferred_ts: float | None = None
        self._fired_ts: float | None = None   # due time of the last one-shot call made
        self._slab_alerted = False            # the limitation in force was notified
        self._degraded_alerted = False        # the start alert of the current degraded episode was sent
        self._degraded_cold_alerted = False   # the cold alert was sent and is not armed again yet
        self._degraded_notified_ts = 0.0      # last alert of the episode, for the daily reminder
        self._outdoor_remove = None
        # (value, date) of the last indoor value read on the temperature entity and passed by VTherm: its date is
        # kept while VTherm keeps that value and the entity cannot be read
        self._dated_value: tuple[float, float] | None = None
        # relay guard: command generation, closing commands sent to each relay (service calls), follow-up
        # in progress, guard command in progress (scheduler commands of control_heating wait for it)
        self._command_gen = 0
        self._relay_on_cmd: dict[str, float] = {}
        self._commands_remove = None
        self._guard_busy: asyncio.Future | None = None
        self._guard_task: asyncio.Task | None = None
        self._command_seq = 0     # scheduler commands sent by control_heating (counted before sending)
        self._guard: dict | None = None
        self._guard_remove = None
        self._guard_alerted = False
        self._removed = False
        self._receipt_remove = None
        self._last_on_percent: float | None = None
        self._config: dict = dict(DEFAULT_OPTIONS)
        self._model_path: str | None = None
        self._power_w: float = 0.0

    # -- lifecycle -------------------------------------------------------

    def init_algorithm(self) -> None:
        t = self._thermostat
        set_language(getattr(t.hass.config, "language", None))
        self._config, _ = self._resolve_effective_config()
        cfg = self._config
        legacy_slug = slugify(t.name)
        if t.unique_id:
            self._store = FloorPredictStateStore(
                t.hass, uid_storage_key(t.unique_id), legacy_storage_key(legacy_slug),
                lambda: self._legacy_name_unambiguous(legacy_slug),
                former_key=former_storage_key(t.unique_id),
            )
        else:  # pragma: no cover - VTherm always gives a unique_id
            _LOGGER.warning("%s - no unique_id: FloorPredict state stored under the name", t)
            self._store = FloorPredictStateStore(t.hass, legacy_storage_key(legacy_slug))

        # 0 in the plugin options means "keep the VTherm (central) value"
        vt_infos = t.entry_infos or {}
        minimal_activation_delay = int(cfg[CONF_MINIMAL_ACTIVATION_DELAY] or vt_infos.get(CONF_MINIMAL_ACTIVATION_DELAY) or 0)
        minimal_deactivation_delay = int(cfg[CONF_MINIMAL_DEACTIVATION_DELAY] or vt_infos.get(CONF_MINIMAL_DEACTIVATION_DELAY) or 0)
        t.minimal_activation_delay = minimal_activation_delay
        t.minimal_deactivation_delay = minimal_deactivation_delay
        self._synchronize_scheduler_timing(minimal_activation_delay, minimal_deactivation_delay)

        cycle_s = float(t.cycle_min) * 60.0
        controller_cfg = ControllerConfig(
            cycle_s=cycle_s,
            min_on_s=cycle_s,
            margin_c=float(cfg[CONF_MARGIN_C]),
            relight_delta_c=float(cfg[CONF_RELIGHT_DELTA_C]),
            min_off_s=float(cfg[CONF_MIN_OFF_MIN]) * 60.0,
            hard_cut_delta_c=float(cfg[CONF_HARD_CUT_DELTA_C]),
            partial_pulse=bool(cfg[CONF_PARTIAL_PULSE]),
        )
        self._power_w = float(cfg.get(CONF_POWER_W) or 0.0)
        if self._power_w <= 0:
            # 0 = use the device power declared in the VTherm configuration
            self._power_w = _vtherm_device_power_w(vt_infos)
        model_file = str(cfg.get(CONF_MODEL_FILE) or "").strip()
        self._model_path = model_file if os.path.isabs(model_file) else t.hass.config.path(
            MODEL_DIR, model_file or f"{slugify(t.name)}.json"
        )
        area = self._room_area_m2(cfg)
        params = FloorModelParams.default_for_power(self._power_w, area) if self._power_w > 0 else None
        algo = FloorPredictAlgorithm(t.name, t.cycle_min, params, controller_cfg, learning=LearningConfig())
        # the date of the value is unknown until this handler has read it: VTherm calls the
        # algorithm directly (thermostat_prop.recalculate) at its start, at every temperature change
        # and state update, possibly before control_heating; without a declared provenance such a
        # call took the historical path and observed the current value dated at the call
        algo.set_value_date(None, "unknown")
        if params is None:
            algo.model_source = "none"
        else:
            algo.room_area_m2 = area
        algo.backup = BackupPolicy(BackupConfig(
            mild_cut=bool(cfg[CONF_BACKUP_MILD_CUT]),
            outdoor_min_c=float(cfg[CONF_BACKUP_OUTDOOR_MIN_C]),
            outdoor_duration_s=float(cfg[CONF_BACKUP_OUTDOOR_DURATION_H]) * 3600.0,
            outdoor_max_age_s=float(cfg[CONF_BACKUP_OUTDOOR_MAX_AGE_H]) * 3600.0,
        ))
        t.prop_algorithm = algo
        # the dates of the indoor sensor are read by the algorithm itself at each calculation, in
        # both call paths (VTherm's recalculate() and this handler)
        def _probe() -> None:
            self._note_measurement(algo)
            self._note_outdoor(algo)

        algo.measurement_probe = _probe
        # VTherm safety and dead sensor: the safety state is read live by the algorithm in both
        # call paths (VTherm's recalculate() and this handler); the delay and power are refreshed
        # at each control call
        safety_manager = getattr(t, "safety_manager", None)
        if safety_manager is not None:
            algo.safety_probe = lambda: bool(getattr(safety_manager, "is_safety_detected", False))
        self._apply_safety_settings(algo)
        _LOGGER.info(
            "%s - FloorPredict initialised (cycle %s min, power %.0f W, model file %s)",
            t, t.cycle_min, self._power_w, self._model_path,
        )
        async_dispatcher_send(t.hass, SIGNAL_FLOORPREDICT_TARGET_UPDATED, t.unique_id)

    def _room_area_m2(self, cfg: dict) -> float | None:
        """Floor area of this room, None when unknown."""
        area = float(cfg.get(CONF_ROOM_AREA_M2) or 0.0)
        if area <= 0:
            return None
        if self._power_w > 0:
            density, (lo, hi) = self._power_w / area, USUAL_DENSITY_W_M2
            if not lo <= density <= hi:
                _LOGGER.warning("%s - FloorPredict: %.0f W for %.1f m2 is %.0f W/m2, an unusual value: check the "
                                "floor area of the room and the heating power", self._thermostat, self._power_w, area, density)
        return area

    def _resolve_effective_config(self) -> tuple[dict, object | None]:
        """Merge defaults, the VTherm entry, the global entry and the dedicated entry."""
        t = self._thermostat
        config = dict(DEFAULT_OPTIONS)
        config.update(t.entry_infos or {})
        plugin_entries = t.hass.config_entries.async_entries(DOMAIN, include_disabled=False)
        matching = next((e for e in plugin_entries if e.data.get(CONF_TARGET_VTHERM) == t.unique_id), None)
        global_entry = next((e for e in plugin_entries if e.unique_id == DOMAIN), None)
        for entry in (global_entry, matching):
            if entry is not None:
                config.update(entry.data)
                config.update(entry.options)
            if entry is global_entry:
                config[CONF_ROOM_AREA_M2] = 0      # an area belongs to one room, never to the common settings
        return config, matching or global_entry

    def _legacy_name_unambiguous(self, slug: str) -> bool:
        """A pre-0.4.3 state saved under a name slug is attributed to this thermostat only
        when exactly one configured Versatile Thermostat, disabled ones included, gives that
        slug (the central configuration excluded)."""
        entries = self._thermostat.hass.config_entries.async_entries(VT_DOMAIN, include_disabled=True)
        names = [
            (e.data or {}).get("name") or e.title
            for e in entries
            if (e.data or {}).get("thermostat_type") != "thermostat_central_config"
        ]
        return sum(1 for n in names if n and slugify(str(n)) == slug) == 1

    async def async_added_to_hass(self) -> None:
        """Load the model file, then the persisted state."""
        t = self._thermostat
        self._subscribe_relay_commands()
        self._subscribe_outdoor()
        await self._async_load_model()
        if self._store and t.prop_algorithm:
            try:
                data = await self._store.async_load()
                attestation = None
                if data and isinstance(data.get("learning"), dict) and not (data["learning"].get("base") or {}).get("id"):
                    attestation = await t.hass.async_add_executor_job(
                        _read_attestation, t.hass.config.path(MODEL_DIR, LEGACY_ATTESTATION_FILE), t.unique_id)
                if data and t.prop_algorithm.load_state(data, attestation=attestation):
                    _LOGGER.debug("%s - FloorPredict state loaded", t)
            except Exception as err:  # pragma: no cover - defensive
                _LOGGER.error("%s - Failed to load FloorPredict state: %s", t, err)
        # the signal of init_algorithm() comes from the entity's constructor, before the climate
        # entity is in the registry: a thermostat created with the global defaults then got no
        # diagnostic sensor until the next reload of FloorPredict. Sent again now that it is there.
        if t.hass is not None and getattr(t, "unique_id", None):
            async_dispatcher_send(t.hass, SIGNAL_FLOORPREDICT_TARGET_UPDATED, t.unique_id)

    async def _async_load_model(self) -> bool:
        """Read the 3R3C JSON; returns True when a file model is active."""
        t = self._thermostat
        algo = t.prop_algorithm
        if algo is None or self._model_path is None:
            return False
        try:
            data = await t.hass.async_add_executor_job(_read_model_file, self._model_path)
        except (OSError, ValueError) as err:
            _LOGGER.error("%s - FloorPredict model file %s unreadable: %s", t, self._model_path, err)
            data = None
        if data is None:
            _LOGGER.info(
                "%s - FloorPredict model file %s not found: %s",
                t, self._model_path,
                f"using the product prior {PRIOR_VERSION} scaled to the nominal power" if algo.params is not None else "no model, hysteresis fallback",
            )
            return False
        try:
            params = FloorModelParams.from_dict(data, power_w=self._power_w if self._power_w > 0 else None)
        except (KeyError, ValueError, TypeError) as err:
            _LOGGER.error("%s - FloorPredict model file %s invalid: %s", t, self._model_path, err)
            return False
        algo.room_area_m2 = None      # the file describes the room by itself
        algo.set_model(params, f"file:{os.path.basename(self._model_path)}")
        _LOGGER.info("%s - FloorPredict model loaded from %s: %s", t, self._model_path, params.to_dict())
        return True

    async def async_startup(self) -> None:
        await self.on_state_changed(True)

    def remove(self) -> None:
        t = self._thermostat
        if self._store and t.prop_algorithm:
            try:
                t.hass.async_create_task(self._store.save_now(t.prop_algorithm))
            except Exception as err:  # pragma: no cover - defensive
                _LOGGER.error("%s - Failed to save FloorPredict state: %s", t, err)
        self._stop_recalc_timer()
        self._cancel_deferred()
        self._cancel_relay_guard("removed")
        self._removed = True
        self._remove_receipt_callback()
        if self._commands_remove is not None:
            self._commands_remove()
            self._commands_remove = None
        if self._outdoor_remove is not None:
            self._outdoor_remove()
            self._outdoor_remove = None

    # -- scheduler -------------------------------------------------------

    def on_scheduler_ready(self, scheduler) -> None:
        algo = self._thermostat.prop_algorithm
        if algo is None:
            return
        self._synchronize_scheduler_timing(
            self._thermostat.minimal_activation_delay,
            self._thermostat.minimal_deactivation_delay,
            scheduler=scheduler,
        )
        self._subscribe_relay_commands()
        self._remove_receipt_callback()
        self._receipt_remove = scheduler.register_command_receipt_callback(self._on_command_receipt)

    async def _on_command_receipt(self, receipt) -> None:
        algo = self._thermostat.prop_algorithm
        if algo is not None:
            algo.on_command_receipt(receipt)

    def _subscribe_relay_commands(self) -> None:
        """Record the closing commands really sent to the relays (by VTherm or anyone): the time of
        the service call, not of a receipt (a cycle may start its on part later, or not at all)."""
        if self._commands_remove is not None or self._removed:
            return
        hass = getattr(self._thermostat, "hass", None)
        if hass is None or not hasattr(hass, "bus"):
            return

        @callback
        def _on_service(event) -> None:
            data = event.data
            ids = (data.get("service_data") or {}).get("entity_id")
            ids = [ids] if isinstance(ids, str) else list(ids or [])
            relays = [i for i in ids if i in self._underlying_ids()]
            if not relays:
                return
            inverse = bool((self._thermostat.entry_infos or {}).get("inverse_switch_command"))
            service = data.get("service")
            if service == "turn_off" and not inverse or service == "turn_on" and inverse:
                return                                   # an opening command
            # a closing, or a command of another kind (vswitch): a possible closing
            now = dt_util.utcnow().timestamp()
            for eid in relays:
                self._relay_on_cmd[eid] = now

        self._commands_remove = hass.bus.async_listen(EVENT_CALL_SERVICE, _on_service)

    def _remove_receipt_callback(self) -> None:
        if self._receipt_remove is not None:
            self._receipt_remove()
            self._receipt_remove = None

    def _synchronize_scheduler_timing(self, min_act: int, min_deact: int, *, scheduler=None) -> None:
        scheduler = scheduler if scheduler is not None else self._thermostat.cycle_scheduler
        if scheduler is None:
            return
        scheduler.min_activation_delay = int(min_act)
        scheduler.min_deactivation_delay = int(min_deact)

    def should_publish_intermediate(self) -> bool:
        return True

    # -- control loop ----------------------------------------------------

    async def control_heating(self, timestamp=None, force=False) -> None:
        t = self._thermostat
        algo: FloorPredictAlgorithm | None = t.prop_algorithm
        if algo is None:
            return
        set_language(getattr(t.hass.config, "language", None))     # it can be changed without a restart
        scheduler = t.cycle_scheduler
        cycle_boundary = timestamp is not None or force or scheduler is None or not scheduler.is_cycle_running
        safety = bool(getattr(getattr(t, "safety_manager", None), "is_safety_detected", False))
        self._apply_safety_settings(algo)
        algo.calculate(
            target_temp=t.target_temperature,
            current_temp=t.current_temperature,
            ext_current_temp=t.current_outdoor_temperature,
            slope=t.last_temperature_slope,
            hvac_mode=t.vtherm_hvac_mode,
            power_shedding=t.is_overpowering_detected,
            cycle_boundary=cycle_boundary,
            force=force,
        )
        self._schedule_deferred(algo)
        self._update_degraded_alert(algo)
        self._update_slab_alert(algo)

        await self._wait_guard_command()
        if str(t.vtherm_hvac_mode) == HVAC_OFF:
            vtherm_access.set_off_cycle_times(t, t.cycle_min * 60)
            algo.notify_off()
            was = self._last_on_percent
            self._command_seq += 1
            if t.is_device_active or was is None or was > 0.0 or force:
                # the stop of a heating demand turns the relays off unconditionally: a closing
                # still in flight (is_device_active false until the relay reports it) would
                # otherwise stay closed for the whole OFF period; turn_off is idempotent
                await t.async_underlying_entity_turn_off()
            elif scheduler and scheduler.is_cycle_running:
                await scheduler.cancel_cycle()
            self._last_on_percent = 0.0
            if was is None or was > 0.0 or force:
                self._new_command(0.0)
        elif (on_percent := t.on_percent) is None:
            _LOGGER.info("%s - on_percent unknown (no temperature), keeping the switch state", t)
        elif scheduler is not None:
            changed = self._last_on_percent is None or abs(on_percent - self._last_on_percent) > 1e-3
            self._last_on_percent = on_percent
            if safety or abs(on_percent - (algo.on_percent or 0.0)) > 1e-6:
                algo.update_realized_power(on_percent)
            # A changed decision (cut, relight, partial pulse) restarts the PWM
            # cycle now: the decision is the cycle.
            self._command_seq += 1
            await scheduler.start_cycle(t.vtherm_hvac_mode, on_percent, force or changed)
            if force or changed:
                self._new_command(on_percent)

        if algo.learning_due():
            # snapshot on the loop, pure scoring in the executor, result applied back on the
            # loop only if no decision or state change happened meanwhile
            snap = None
            try:
                snap = algo.learning_prepare()
                result = await t.hass.async_add_executor_job(algo.learning_compute, snap) if snap is not None else None
                event = algo.learning_apply(result)
            except Exception as err:  # noqa: BLE001 - learning must never break the control loop
                _LOGGER.exception("%s - FloorPredict learning tick failed: %s", t, err)
                # the daily slot of a lost computation is given back; the retry waits for the
                # next learning tick
                try:
                    algo.learning_release(snap, f"{type(err).__name__}: {err}")
                except Exception:  # noqa: BLE001 - pragma: no cover - defensive
                    _LOGGER.exception("%s - FloorPredict learning slot release failed", t)
                event = None
            if event:
                _LOGGER.info("%s - FloorPredict learning: %s (%s)", t, event, algo.model_source)
        if self._store:
            self._store.schedule_save(algo)
        async_dispatcher_send(t.hass, diag_update_signal(t.unique_id))

    def _apply_safety_settings(self, algo: FloorPredictAlgorithm) -> None:
        """Dead-sensor policy from VTherm's safety settings (safety_delay_min, then
        safety_default_on_percent); the algorithm's defaults (3 h, 0 %) when VTherm has none."""
        t = self._thermostat
        safety_manager = getattr(t, "safety_manager", None)
        infos = t.entry_infos or {}
        delay = getattr(safety_manager, "safety_delay_min", None) or infos.get("safety_delay_min")
        power = getattr(safety_manager, "safety_default_on_percent", None)
        if power is None:
            power = infos.get("safety_default_on_percent")
        try:
            if delay:
                algo.dead_sensor_after_s = float(delay) * 60.0
            if power is not None:
                algo.dead_sensor_power = max(0.0, min(1.0, float(power)))
        except (TypeError, ValueError):
            pass

    # -- relay guard ---------------------------------------------------------------

    async def _wait_guard_command(self) -> None:
        """A guard command (turn_off, 0 % restart) in progress ends before a new scheduler command
        of control_heating: the last legitimate demand is the final one. A call nested
        in the guard command itself (VTherm callbacks during its turn_off) does not wait, which
        would deadlock: the guard checks again after its await and stands down. Bounded anyway."""
        busy = self._guard_busy
        if busy is None or busy.done():
            return
        if self._guard_task is not None and asyncio.current_task() is self._guard_task:
            return
        try:
            await asyncio.wait_for(asyncio.shield(busy), RELAY_GUARD_COMMAND_WAIT_S)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            # the guard command is not cancelled (VTherm's cleanup is not ours to cut short); the
            # new command goes on, and the guard, when it ends, re-applies the latest demand
            # (_reconcile_after_guard). No later call waits for this late command again.
            _LOGGER.warning("%s - FloorPredict: guard command still in progress after %.0f s; the latest "
                            "demand will be re-applied when it ends", self._thermostat, RELAY_GUARD_COMMAND_WAIT_S)
            if self._guard_busy is busy:
                self._guard_busy = None

    def _new_command(self, on_percent: float) -> None:
        """A new effective demand reached the scheduler: any follow-up of an older demand is
        void; a 0 % demand starts its own follow-up. A 0 % demand repeated while the follow-up of
        a 0 % demand runs (no heating in between) is the same demand: the follow-up goes on, it is
        never restarted (no endless postponement)."""
        self._command_seq += 1        # a new demand was sent (seen by a guard command in progress)
        if on_percent <= 0.0 and self._guard is not None:
            return
        self._command_gen += 1
        if on_percent <= 0.0:
            self._start_relay_guard()
        else:
            self._cancel_relay_guard("new demand")

    def _underlying_ids(self) -> list[str]:
        infos = self._thermostat.entry_infos or {}
        if infos.get("thermostat_type") not in (None, "thermostat_over_switch"):
            return []
        ids = infos.get("underlying_entity_ids") or []
        return [i for i in ids if isinstance(i, str)]

    def _set_guard_status(self, state: str, **extra) -> None:
        algo = self._thermostat.prop_algorithm
        if algo is None:
            return
        previous = getattr(algo, "relay_guard", {}) or {}
        # the counters survive; the details are those of the current state only
        status = {k: previous[k] for k in ("corrections", "last_mismatch_iso") if k in previous}
        status.setdefault("corrections", 0)
        status.update(state=state, at_iso=dt_util.utcnow().isoformat(), **extra)
        algo.relay_guard = status

    def _start_relay_guard(self) -> None:
        if not self._underlying_ids() or self._removed:
            return
        self._cancel_relay_guard(None)
        now = dt_util.utcnow().timestamp()
        self._guard = {"gen": self._command_gen, "t0": now, "t_off": None, "check": 0, "attempts": 0,
                       "mismatch_since": None, "seen_on": set()}
        self._set_guard_status("following")
        self._arm_relay_guard()

    def _arm_relay_guard(self) -> None:
        g = self._guard
        if g is None or self._removed:
            return
        delay = RELAY_GUARD_CHECKS_S[g["check"]] - (RELAY_GUARD_CHECKS_S[g["check"] - 1] if g["check"] else 0.0)
        gen = g["gen"]

        async def _check(now) -> None:
            del now
            self._guard_remove = None
            await self._relay_guard_check(gen)

        self._guard_remove = async_call_later(self._thermostat.hass, delay, _check)

    def _cancel_relay_guard(self, why: str | None) -> None:
        if self._guard_remove is not None:
            self._guard_remove()
            self._guard_remove = None
        if self._guard is not None and why is not None:
            self._set_guard_status("cancelled", reason=why)
        self._guard = None

    def _relay_status(self, g: dict) -> str:
        """'on' (a relay closed), 'off' (every relay open, confirmed) or 'unconfirmed'."""
        t = self._thermostat
        inverse = bool((t.entry_infos or {}).get("inverse_switch_command"))
        seen_on: set = g["seen_on"]
        result = "off"
        for eid in self._underlying_ids():
            st = t.hass.states.get(eid)
            if st is None or st.state not in ("on", "off"):
                result = "unconfirmed"                  # unknown or unavailable: never off
                continue
            if (st.state == "on") != inverse:
                seen_on.add(eid)
                return "on"
            # an open state is a proof only if more recent than what may still change it: the last
            # closing command sent to this relay, whatever its age, and our turn_off for a relay
            # seen closed. Up to the last check: then unconfirmed, with the alert. With several
            # relays this is conservative for a relay the closing may not have reached.
            refs = [self._relay_on_cmd.get(eid)]
            if eid in seen_on:
                refs.append(g["t_off"] or g["t0"])
            refs = [r for r in refs if r is not None]
            if refs and st.last_changed.timestamp() < max(refs) - 1e-3:
                result = "unconfirmed"
        return result

    def _guard_current(self, g: dict | None, gen: int) -> bool:
        """The follow-up ``g`` of generation ``gen`` is still the one in force (instance alive, no
        newer demand, not cancelled or replaced)."""
        return (not self._removed and g is not None and self._guard is g
                and g["gen"] == gen and gen == self._command_gen)

    def _heating_demanded(self) -> bool:
        t = self._thermostat
        demand = t.on_percent
        return str(t.vtherm_hvac_mode) == HVAC_HEAT and demand is not None and demand > 0.0

    async def _relay_guard_check(self, gen: int) -> None:
        g = self._guard
        t = self._thermostat
        if not self._guard_current(g, gen):
            return
        if self._heating_demanded():
            # a new legitimate heating or an imposed safety power: never cut it
            self._cancel_relay_guard("non-zero demand")
            return
        algo = t.prop_algorithm
        now = dt_util.utcnow().timestamp()
        status = self._relay_status(g)
        if status == "on":
            if g["mismatch_since"] is None:
                g["mismatch_since"] = now
                _LOGGER.warning("%s - FloorPredict: relay still closed %.0f s after a 0 %% demand", t, now - g["t0"])
            if g["attempts"] < RELAY_GUARD_MAX_OFF:
                g["attempts"] += 1
                g["t_off"] = now
                if algo is not None:
                    algo.relay_guard["corrections"] = int(algo.relay_guard.get("corrections", 0)) + 1
                    algo.relay_guard["last_mismatch_iso"] = dt_util.utc_from_timestamp(g["mismatch_since"]).isoformat()
                await self._guard_turn_off(g, gen)
                # the awaits may have let a new demand in; this follow-up then stops here,
                # without touching the scheduler, the diagnostic or a timer of the new one
                if not self._guard_current(g, gen):
                    return
                if self._heating_demanded():
                    self._cancel_relay_guard("non-zero demand")
                    return
                now = dt_util.utcnow().timestamp()
        elif status == "off":
            if g["mismatch_since"] is not None and algo is not None:
                algo.note_relay_mismatch(g["t0"], now, tr(
                    f"relais resté fermé après une demande de 0 % ({now - g['t0']:.0f} s), ouvert par FloorPredict ({g['attempts']} commande(s))",
                    f"relay still closed after a 0% demand ({now - g['t0']:.0f} s), opened by FloorPredict ({g['attempts']} command(s))"))
            self._set_guard_status("confirmed", after_s=round(now - g["t0"], 1))
            self._guard = None
            if self._guard_alerted:
                self._guard_alerted = False
                msg = self._messages()
                persistent_notification.async_create(
                    t.hass, msg("relay_confirmed", name=t.name, at=msg.date(now)),
                    title=msg("relay_confirmed_title"), notification_id=self._relay_notification_id())
            return
        g["check"] += 1
        if g["check"] < len(RELAY_GUARD_CHECKS_S):
            self._arm_relay_guard()
            return
        # end of the follow-up without confirmation: visible, never declared off
        elapsed = now - g["t0"]
        if g["mismatch_since"] is not None and algo is not None:
            algo.note_relay_mismatch(g["t0"], now, tr("relais constaté fermé après une demande de 0 %, arrêt non confirmé", "relay seen closed after a 0% demand, stop not confirmed"))
        self._set_guard_status("unconfirmed", after_s=round(elapsed, 1), observed=status)
        if algo is not None:
            algo.note_relay_event(now, "relay_unconfirmed", tr("arrêt du relais non confirmé après une demande de 0 %", "stop of the relay not confirmed after a 0% demand"))
        self._guard = None
        self._guard_alerted = True
        msg = self._messages()
        state = msg(f"relay_state_{status}") if status in ("on", "unconfirmed") else status
        persistent_notification.async_create(
            t.hass,
            msg("relay_unconfirmed", name=t.name, at=msg.date(g["t0"]), relays=", ".join(self._underlying_ids()),
                elapsed=_duration_s(elapsed), state=state),
            title=msg("relay_unconfirmed_title"), notification_id=self._relay_notification_id())

    async def _guard_turn_off(self, g: dict, gen: int) -> None:
        """turn_off of the underlyings, then a forced 0 % start of the scheduler (VTherm's
        turn_off cancels its cycle) only if this follow-up is still current and no heating is
        demanded after the first await. The scheduler commands of control_heating wait for the
        end of this one, 5 s at most. If one was sent meanwhile (wait expired, or a call
        nested in this one), the guard compares the latest demand with what it sent last and, if
        they differ, sends the latest demand, in both directions (0 -> heating, heating -> 0):
        the guard's command is never the final one (timeout and reconciliation cases)."""
        t = self._thermostat
        loop = asyncio.get_running_loop()
        busy = loop.create_future()
        futures = [busy]
        self._guard_busy = busy
        self._guard_task = asyncio.current_task()
        seq = self._command_seq
        try:
            await t.async_underlying_entity_turn_off()
            sent = ("off", 0.0)
            scheduler = t.cycle_scheduler
            if (self._guard_current(g, gen) and not self._heating_demanded()
                    and str(t.vtherm_hvac_mode) == HVAC_HEAT and scheduler is not None):
                await scheduler.start_cycle(t.vtherm_hvac_mode, 0.0, True)
                sent = ("heat", 0.0)
            for _ in range(RELAY_GUARD_MAX_RECONCILE):
                if self._removed or self._command_seq == seq:
                    break
                seq = self._command_seq
                if self._guard_busy is None:
                    # the wait on this command expired: the re-application is waited on again
                    self._guard_busy = loop.create_future()
                    futures.append(self._guard_busy)
                sent = await self._reconcile_after_guard(sent)
            else:
                if not self._removed and self._command_seq != seq:
                    _LOGGER.error("%s - FloorPredict: commands still overlapping the guard after %d re-applications",
                                  t, RELAY_GUARD_MAX_RECONCILE)
        except Exception as err:  # noqa: BLE001 - a failed service is reported, not fatal
            _LOGGER.error("%s - FloorPredict: guard command failed (turn_off, 0 %% restart or re-application): %s", t, err)
        finally:
            for fut in futures:
                if not fut.done():
                    fut.set_result(None)
            if self._guard_busy in futures:
                self._guard_busy = None
            if self._guard_task is asyncio.current_task():
                self._guard_task = None

    def _latest_demand(self) -> tuple[str, float] | None:
        """The legitimate demand in force, read now: ("off", 0) for OFF, ("heat", p) in heat; a
        load shedding forces 0; None when it cannot be told (other mode, no scheduler)."""
        t = self._thermostat
        mode = str(t.vtherm_hvac_mode)
        if mode == HVAC_OFF:
            return ("off", 0.0)
        if mode != HVAC_HEAT or t.cycle_scheduler is None:
            return None
        if getattr(t, "is_overpowering_detected", False):
            return ("heat", 0.0)
        demand = t.on_percent
        if demand is None:
            return None
        return ("heat", max(0.0, float(demand)))

    async def _reconcile_after_guard(self, sent: tuple[str, float]) -> tuple[str, float]:
        """A command of control_heating was sent while a command of the guard was running: the
        guard's may have ended after it. If the latest demand differs from what the guard sent
        last, the guard sends it: a newer demand, heating or 0 %, always keeps priority; the
        guard never chooses a power, it relays the one in force. Returns what it sent last; the
        journal records the value sent, read before the command."""
        t = self._thermostat
        latest = self._latest_demand()
        if latest is None or (latest[0] == sent[0] and abs(latest[1] - sent[1]) <= 1e-6):
            return sent
        now = dt_util.utcnow().timestamp()
        if latest[0] == "off":
            what = tr("arrêt (OFF)", "stop (OFF)")
            await t.async_underlying_entity_turn_off()
        else:
            what = f"{100.0 * latest[1]:.0f} %"
            await t.cycle_scheduler.start_cycle(t.vtherm_hvac_mode, latest[1], True)
        _LOGGER.warning("%s - FloorPredict: latest demand (%s) sent again after a late guard command", t, what)
        note = getattr(t.prop_algorithm, "note_relay_event", None)
        if note is not None:
            note(now, "relay_guard_reconciled",
                 tr(f"dernière demande ({what}) transmise de nouveau après une commande tardive de la parade", f"latest demand ({what}) sent again after a late command of the relay guard"))
        return latest

    def _relay_notification_id(self) -> str:
        return f"{DOMAIN}_relay_{slugify(str(self._thermostat.unique_id or self._thermostat.name))}"

    def _degraded_notification_id(self) -> str:
        return f"{DOMAIN}_degraded_{slugify(str(self._thermostat.unique_id or self._thermostat.name))}"

    def _messages(self) -> Messages:
        return Messages(getattr(self._thermostat.hass.config, "language", None))

    def _update_degraded_alert(self, algo: FloorPredictAlgorithm) -> None:
        """Alerts of the degraded mode: start, cold outside, daily reminder, end. One persistent
        notification per thermostat (same id: updated in place, never duplicated) and an event on
        the bus for each. The notifications of Home Assistant are not kept across a restart; a
        degraded mode still in force after a restart is notified again when the policy applies
        again. The cold alert and the reminder tell the power commanded: only in heating mode."""
        now = algo._clock()  # pylint: disable=protected-access
        if not algo.sensor_dead:
            if self._degraded_alerted:
                self._degraded_alerted = False
                self._notify_degraded_end(algo, now)
            return
        outdoor = algo.backup.recent_outdoor(now)
        if outdoor is not None and outdoor >= algo.backup.config.outdoor_min_c + DEGRADED_COLD_REARM_C:
            self._degraded_cold_alerted = False
        if not self._degraded_alerted:
            self._degraded_alerted = True
            kind = "start"
        elif str(self._thermostat.vtherm_hvac_mode) != HVAC_HEAT:
            return
        elif algo.backup.is_cold(now) and not self._degraded_cold_alerted:
            kind = "cold"
        elif now - self._degraded_notified_ts >= DEGRADED_REMINDER_S:
            kind = "reminder"
        else:
            return
        self._degraded_notified_ts = now
        self._degraded_cold_alerted = self._degraded_cold_alerted or algo.backup.is_cold(now)
        self._notify_degraded(algo, now, kind, outdoor)

    def _notify_degraded(self, algo: FloorPredictAlgorithm, now: float, kind: str, outdoor: float | None) -> None:
        t, msg = self._thermostat, self._messages()
        last, value = algo.degraded_last_measurement, algo.degraded_last_value
        cold = algo.backup.is_cold(now)
        degrees = None if outdoor is None else msg.temperature(outdoor)
        first = msg(
            "degraded_cold" if cold and kind != "reminder" else f"degraded_{kind}",
            name=t.name, last=msg.date(last), outdoor=degrees,
            age="" if last is None else msg("degraded_age", duration=_duration(now - last)),
            value="" if value is None else msg("degraded_value", value=msg.temperature(value)),
        )
        power = algo.dead_sensor_command
        backup = f"{100.0 * algo.dead_sensor_power:.0f}"
        lines = [
            first,
            msg("degraded_power_mild", backup=backup) if algo.backup_reason == "mild"
            else msg("degraded_power", power=f"{100.0 * power:.0f}"),
            msg("degraded_outdoor_unknown") if degrees is None else msg("degraded_outdoor", outdoor=degrees),
            msg("degraded_warning"),
        ]
        message = " ".join(lines) + "\n\n" + msg("degraded_advice")
        persistent_notification.async_create(
            t.hass, message, title=msg("degraded_cold_title" if cold else "degraded_title"),
            notification_id=self._degraded_notification_id())
        t.hass.bus.async_fire(EVENT_FLOORPREDICT, {
            "entity_id": t.entity_id, "type": f"degraded_{kind}",
            "last_measurement": None if last is None else dt_util.utc_from_timestamp(last).isoformat(),
            "last_value": value,
            "fallback_power": power,
            "outdoor_temperature": outdoor,
            "cold": cold,
            "message": message,
        })
        _LOGGER.warning("%s - FloorPredict degraded mode notified (%s, last measurement %s, power %.0f %%, outdoor %s)",
                        t, kind, msg.date(last), 100.0 * power, outdoor)

    def _notify_degraded_end(self, algo: FloorPredictAlgorithm, now: float) -> None:
        t, msg = self._thermostat, self._messages()
        self._degraded_cold_alerted = False
        start, end = algo.degraded_since, algo.degraded_ended or now
        back = (msg("back_measurement", at=msg.date(algo.last_measurement_ts))
                if algo.degraded_end_kind == "measurement"
                else msg("back_contact", at=msg.date(algo.contact_ts)))
        message = msg("degraded_end", name=t.name, back=back, start=msg.date(start), end=msg.date(end),
                      duration="" if start is None else f" ({_duration(end - start)})")
        persistent_notification.async_create(t.hass, message, title=msg("degraded_end_title"),
                                             notification_id=self._degraded_notification_id())
        t.hass.bus.async_fire(EVENT_FLOORPREDICT, {"entity_id": t.entity_id, "type": "degraded_end", "message": message})
        _LOGGER.info("%s - FloorPredict degraded mode ended", t)

    def _update_slab_alert(self, algo: FloorPredictAlgorithm) -> None:
        """Notification and event when the setpoint is missed while the estimated slab holds the
        heating back, and when that ends. Like the degraded mode: one notification per thermostat,
        sent again after a restart when the limitation is still in force."""
        limit, t = algo.slab_limit, self._thermostat
        active = limit.active_since is not None
        if active == self._slab_alerted or (active and str(t.vtherm_hvac_mode) != HVAC_HEAT):
            return
        self._slab_alerted = active
        notification_id = f"{DOMAIN}_slab_limited_{slugify(str(t.unique_id or t.name))}"
        if not active and not limit.ended:
            # model changed, state reset or nothing observed for two days: nothing to announce
            persistent_notification.async_dismiss(t.hass, notification_id)
            return
        msg, figures = self._messages(), limit.figures()
        kind = "start" if active else "end"
        message = msg(
            f"slab_limited_{kind}", name=t.name, observed=f"{figures['observed_h']:.0f}", cut=f"{figures['slab_cut_h']:.0f}",
            deficit=msg.temperature(figures["mean_deficit_c"] or 0.0), limit=f"{algo.config.slab_cut_c:.0f}",
        )
        persistent_notification.async_create(t.hass, message, title=msg(f"slab_limited_{kind}_title"), notification_id=notification_id)
        t.hass.bus.async_fire(EVENT_FLOORPREDICT, {
            "entity_id": t.entity_id, "type": f"slab_limited_{kind}", **figures, "message": message})
        _LOGGER.warning("%s - FloorPredict heating limited by the estimated slab: %s %s", t, kind, figures)

    def _subscribe_outdoor(self) -> None:
        """Every outdoor reading enters the history of the backup rule, whatever the mode of the
        thermostat and between two calculations."""
        entity_id = vtherm_access.outdoor_entity_id(self._thermostat)
        if entity_id is None or self._outdoor_remove is not None or self._removed:
            return

        @callback
        def _on_outdoor(_event) -> None:
            algo = self._thermostat.prop_algorithm
            if algo is not None:
                self._note_outdoor(algo)

        self._outdoor_remove = async_track_state_change_event(self._thermostat.hass, [entity_id], _on_outdoor)

    def _note_outdoor(self, algo: FloorPredictAlgorithm) -> None:
        """Outdoor reading and frost request, for the backup power of a silent room sensor."""
        t = self._thermostat
        _status, value, ts = vtherm_access.outdoor_reading(getattr(t, "hass", None), t)
        algo.backup.observe(value, ts, algo._clock())  # pylint: disable=protected-access
        algo.frost_requested = FROST_PRESET in vtherm_access.requested_presets(t)

    def _note_measurement(self, algo: FloorPredictAlgorithm) -> None:
        """Copy the two dates of the indoor sensor, both
        read defensively:
        - the last contact, VTherm's ``last_temperature_measure`` (advanced by every message of
          the device when VTherm's last seen option is set), for the dead-sensor policy; declared
          by vtherm_api (``InterfaceTemperatureTimestampRuntime``);
        - the date of the value VTherm passes (``current_temperature``), for the observations, the
          freshness and ``measurement_age_min``. A date belongs to a value: the entity's
          ``last_updated`` is taken only when the entity holds exactly that value; otherwise the
          date already established for that value is kept (entity unavailable, not finite, or
          not yet taken by VTherm), and without one the date is unknown: no observation, no resume,
          stale. VTherm's date stands for the value only when
          contact and measurement are the same date (last seen option not set), or when the
          entity cannot be known and the option is known to be off. "unknown" holds whatever the
          contact: with no contact either, still no observation and a stale value."""
        t = self._thermostat
        contact = vtherm_access.last_temperature_measure(t)
        if contact is not None:
            algo.last_contact_ts = contact
        current = getattr(t, "current_temperature", None)
        status, value, ts = vtherm_access.temperature_reading(getattr(t, "hass", None), t)
        if status == "unsupported":
            if vtherm_access.last_seen_configured(t) is False:
                # contact and measurement are the same date; without any date from VTherm either, a date
                # already established is kept, otherwise the date is unknown: the historical path
                # (value dated at the call) is never taken under the handler
                if contact is not None:
                    algo.set_value_date(contact, "vtherm")
                elif algo.last_measurement_ts is not None:
                    algo.set_value_date(algo.last_measurement_ts, "vtherm")
                else:
                    algo.set_value_date(None, "unknown")
            else:
                algo.set_value_date(None, "unknown")
            return
        same = lambda a, b: a is not None and b is not None and abs(float(a) - float(b)) <= 1e-9
        if status == "ok" and same(value, current):
            self._dated_value = (value, ts)
            algo.set_value_date(ts, "entity", value)
        elif self._dated_value is not None and same(self._dated_value[0], current):
            algo.set_value_date(self._dated_value[1], "entity", self._dated_value[0])
        else:
            algo.set_value_date(None, "unknown")

    async def on_state_changed(self, changed: bool) -> None:
        del changed
        if str(self._thermostat.vtherm_hvac_mode) == HVAC_HEAT:
            self._start_recalc_timer()
        else:
            self._stop_recalc_timer()

    def _schedule_deferred(self, algo: FloorPredictAlgorithm) -> None:
        """A decision deferred to the end of a minimum on/off time must be taken at that time even when no scheduler
        boundary, periodic
        recalculation or sensor publication comes then; so must the decision that ends a partial
        cycle, before the scheduler repeats it: one call is scheduled for
        the earliest of them."""
        ts = algo.next_call_ts
        if ts is None:
            self._cancel_deferred()
            return
        if self._deferred_remove is not None and self._deferred_ts == ts:
            return
        if ts == self._fired_ts and (algo.seconds_until_next_call() or 0.0) <= 0.0:
            # this due time was already called and the call did not consume it: never re-arm a
            # past due time; the next periodic or
            # sensor call decides
            self._cancel_deferred()
            return
        self._cancel_deferred()
        delay = (algo.seconds_until_next_call() or 0.0) + DEFERRED_DECISION_MARGIN_S
        t = self._thermostat

        async def _deferred(now) -> None:
            del now
            self._deferred_remove = None
            self._fired_ts = self._deferred_ts
            self._deferred_ts = None
            await t.async_control_heating(timestamp=None)

        self._deferred_ts = ts
        self._deferred_remove = async_call_later(t.hass, delay, _deferred)

    def _cancel_deferred(self) -> None:
        if self._deferred_remove is not None:
            self._deferred_remove()
        self._deferred_remove = None
        self._deferred_ts = None

    def _start_recalc_timer(self) -> None:
        t = self._thermostat
        if self._recalc_timer_remove:
            return

        async def _recalc(now) -> None:
            del now
            await t.async_control_heating(timestamp=None)

        self._recalc_timer_remove = async_track_time_interval(
            t.hass, _recalc, timedelta(seconds=RECALC_INTERVAL_SEC)
        )

    def _stop_recalc_timer(self) -> None:
        if self._recalc_timer_remove:
            self._recalc_timer_remove()
            self._recalc_timer_remove = None

    # -- attributes & services -------------------------------------------

    def update_attributes(self) -> None:
        t = self._thermostat
        algo = t.prop_algorithm
        if algo is not None:
            self._note_measurement(algo)
        specific = vtherm_access.specific_states(t)
        if specific is None:
            return
        specific["regulation_diagnostics"] = self._resolve_diagnostic_entity_id()
        specific["floorpredict_mode"] = algo.mode if algo is not None else None
        specific["floorpredict_model"] = algo.model_source if algo is not None else None

    def _resolve_diagnostic_entity_id(self) -> str | None:
        t = self._thermostat
        return er.async_get(t.hass).async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{DIAGNOSTIC_SENSOR_UNIQUE_ID_PREFIX}_{t.unique_id}"
        )

    async def _after_service(self, kind: str) -> None:
        t = self._thermostat
        t.hass.bus.async_fire(EVENT_FLOORPREDICT, {"entity_id": t.entity_id, "type": kind})
        _LOGGER.info("%s - FloorPredict %s", t, kind)
        await self.control_heating(force=True)
        t.update_custom_attributes()
        t.async_write_ha_state()
        if self._store and t.prop_algorithm:
            await self._store.save_now(t.prop_algorithm)

    async def service_reset_floorpredict_state(self) -> None:
        algo = self._thermostat.prop_algorithm
        if algo is None:
            return
        algo.reset()
        await self._after_service("state_reset")

    async def service_reset_floorpredict_learning(self) -> None:
        algo = self._thermostat.prop_algorithm
        if algo is None:
            return
        algo.reset_learning()
        await self._after_service("learning_reset")

    async def service_reload_floorpredict_model(self) -> None:
        if self._thermostat.prop_algorithm is None:
            return
        await self._async_load_model()
        await self._after_service("model_reloaded")
