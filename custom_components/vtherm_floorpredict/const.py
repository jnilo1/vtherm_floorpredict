# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
"""Constants for the vtherm_floorpredict integration."""
from __future__ import annotations

DOMAIN = "vtherm_floorpredict"
NAME = "Versatile Thermostat FloorPredict"
PROP_FUNCTION_FLOORPREDICT = "floorpredict"
VT_DOMAIN = "versatile_thermostat"

CONF_TARGET_VTHERM = "target_vtherm_unique_id"
CONF_PROP_FUNCTION = "proportional_function"
CONF_MINIMAL_ACTIVATION_DELAY = "minimal_activation_delay"
CONF_MINIMAL_DEACTIVATION_DELAY = "minimal_deactivation_delay"
CONF_POWER_W = "floorpredict_power_w"
CONF_ROOM_AREA_M2 = "floorpredict_room_area_m2"
CONF_MODEL_FILE = "floorpredict_model_file"
CONF_MARGIN_C = "floorpredict_margin_c"
CONF_RELIGHT_DELTA_C = "floorpredict_relight_delta_c"
CONF_MIN_OFF_MIN = "floorpredict_min_off_min"
CONF_HARD_CUT_DELTA_C = "floorpredict_hard_cut_delta_c"
CONF_PARTIAL_PULSE = "floorpredict_partial_pulse"
CONF_BACKUP_MILD_CUT = "floorpredict_backup_mild_cut"
CONF_BACKUP_OUTDOOR_MIN_C = "floorpredict_backup_outdoor_min_c"
CONF_BACKUP_OUTDOOR_DURATION_H = "floorpredict_backup_outdoor_duration_h"
CONF_BACKUP_OUTDOOR_MAX_AGE_H = "floorpredict_backup_outdoor_max_age_h"

DEFAULT_OPTIONS: dict[str, float | bool | int | str] = {
    CONF_MINIMAL_ACTIVATION_DELAY: 0,
    CONF_MINIMAL_DEACTIVATION_DELAY: 0,
    CONF_POWER_W: 0,            # 0 = VTherm device_power; no model if that is missing too
    CONF_ROOM_AREA_M2: 0,       # 0 = unknown: starting model scaled with the power alone
    CONF_MODEL_FILE: "",        # "" = <config>/vtherm_floorpredict/<thermostat slug>.json
    CONF_MARGIN_C: 0.0,
    CONF_RELIGHT_DELTA_C: 0.1,
    CONF_MIN_OFF_MIN: 60,
    CONF_HARD_CUT_DELTA_C: 0.3,
    CONF_PARTIAL_PULSE: True,
    # room sensor silent: 0 % instead of VTherm's safety power in frost, by mild weather (option)
    CONF_BACKUP_MILD_CUT: False,
    CONF_BACKUP_OUTDOOR_MIN_C: 5.0,   # also the threshold of the cold alert
    CONF_BACKUP_OUTDOOR_DURATION_H: 24,
    CONF_BACKUP_OUTDOOR_MAX_AGE_H: 3,
}

MODEL_DIR = "vtherm_floorpredict"
RECALC_INTERVAL_SEC = 120

SIGNAL_FLOORPREDICT_TARGET_UPDATED = "vtherm_floorpredict_target_updated"
DIAGNOSTIC_SENSOR_UNIQUE_ID_PREFIX = "floorpredict_diag"


def diag_update_signal(unique_id: str) -> str:
    """Dispatcher signal refreshing the diagnostic sensor of a VTherm."""
    return f"floorpredict_diag_update_{unique_id}"


SERVICE_RESET_FLOORPREDICT_STATE = "reset_floorpredict_state"
SERVICE_RESET_FLOORPREDICT_LEARNING = "reset_floorpredict_learning"
SERVICE_RELOAD_FLOORPREDICT_MODEL = "reload_floorpredict_model"
EVENT_FLOORPREDICT = "vtherm_floorpredict_event"
