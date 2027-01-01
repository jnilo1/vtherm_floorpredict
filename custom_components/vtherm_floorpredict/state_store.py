# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
"""Persistence of the FloorPredict state through the Home Assistant Store.

Since 0.4.3 the state of a thermostat is stored under a key derived from its ``unique_id``
(hexadecimal UTF-8, injective), no longer from its name. A state saved by 0.4.2 or earlier
under ``vtherm_floorpredict.<name slug>`` is migrated once, only when exactly one configured
Versatile Thermostat (disabled ones included) produces that slug: the new state is written
with a ``migrated_from`` mark, read back and compared, then the old key is archived under
``<old key>.migrated`` (``.migrated.2``, ... never overwritten) and removed. An interrupted
migration is completed at the next load. An old key found next to the new one and not the one
migrated (a return to 0.4.2 that wrote it again) is left untouched, without merge; the
reinstallation procedure archives the new key first so that a new controlled migration happens.

No version below 1.0.0 was published: the versions quoted here are private ones. The plugin was
called FloorPI up to 0.5.0, with the domain ``vtherm_floorpi``. A thermostat that
has no state of its own yet takes over the state FloorPI saved for the same ``unique_id``: it is
copied with an ``imported_from`` mark and read back. The file of FloorPI is only read, never
changed nor removed: FloorPI may still be installed next to this plugin, and a room put back
under it finds its state as it left it.

The versions up to 0.5.0 quoted above wrote their keys under ``vtherm_floorpi``: the name keys of
0.4.2 or earlier are not taken over, and no version has written a ``vtherm_floorpredict.<name
slug>`` key, so the migration of name keys described above has nothing to migrate any more.
"""
from __future__ import annotations

from collections.abc import Callable, Coroutine
import copy
import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY = "vtherm_floorpredict.{}"
UID_KEY = "vtherm_floorpredict.uid.{}"
FORMER_UID_KEY = "vtherm_floorpi.uid.{}"   # the plugin under its former name (FloorPI, up to 0.5.0)
ARCHIVE_SUFFIX = ".migrated"
SAVE_DELAY_SEC = 300


def uid_storage_key(unique_id: str) -> str:
    """Collision-free key: two distinct unique_ids never give the same key, and the
    ``uid.`` namespace never meets the legacy ``<slug>`` keys (a slug has no dot)."""
    return UID_KEY.format(str(unique_id).encode("utf-8").hex())


def legacy_storage_key(safe_name: str) -> str:
    return STORAGE_KEY.format(safe_name)


def former_storage_key(unique_id: str) -> str:
    """Key under which FloorPI saved the state of the same thermostat."""
    return FORMER_UID_KEY.format(str(unique_id).encode("utf-8").hex())


class FloorPredictStateStore:
    """Load and save the state of one FloorPredict instance (debounced writes)."""

    def __init__(
        self,
        hass: HomeAssistant,
        key: str,
        legacy_key: str | None = None,
        legacy_unambiguous: Callable[[], bool] | None = None,
        former_key: str | None = None,
    ) -> None:
        self._hass = hass
        self.key = key
        self._store = Store(hass, STORAGE_VERSION, key)
        self._legacy_key = legacy_key
        self._legacy_unambiguous = legacy_unambiguous
        self._former_key = former_key
        self._save_due = 0.0
        self.migration: str | None = None  # outcome of the last load, for the logs and tests
        self._mark: dict | None = None     # migration mark, kept in every later save
        self._import_mark: dict | None = None  # mark of a state taken over from FloorPI, kept likewise
        self.archive_key: str | None = None

    async def async_load(self) -> dict[str, Any] | None:
        data = await self._async_load_own()
        if isinstance(data, dict) and isinstance(data.get("imported_from"), dict):
            self._import_mark = data["imported_from"]
        if data is not None or self._former_key is None:
            return data
        return await self._async_import_former()

    async def _async_import_former(self) -> dict[str, Any] | None:
        """Copy of the state FloorPI saved for the same thermostat; its file is left as it is."""
        former_data = await Store(self._hass, STORAGE_VERSION, self._former_key).async_load()
        if not isinstance(former_data, dict):
            return None
        mark = {"key": self._former_key, "saved_at": former_data.get("saved_at")}
        # ``migrated_from`` describes the file of FloorPI, not this one
        new_data = {**{k: v for k, v in former_data.items() if k != "migrated_from"}, "imported_from": mark}
        self._import_mark = mark
        await self._store.async_save(new_data)
        check = await Store(self._hass, STORAGE_VERSION, self.key).async_load()
        if check != new_data:
            self.migration = "import_unverified"
            _LOGGER.error("FloorPredict: state imported from %s could not be read back identical in %s", self._former_key, self.key)
            return new_data
        self.migration = "imported"
        _LOGGER.info("FloorPredict: saved state of FloorPI taken over from %s into %s (%s left untouched)",
                     self._former_key, self.key, self._former_key)
        return new_data

    async def _async_load_own(self) -> dict[str, Any] | None:
        data = await self._store.async_load()
        if self._legacy_key is None or self._legacy_key == self.key:
            return data
        legacy = Store(self._hass, STORAGE_VERSION, self._legacy_key)
        legacy_data = await legacy.async_load()
        if isinstance(data, dict) and isinstance(data.get("migrated_from"), dict):
            self._mark = data["migrated_from"]
        if data is not None:
            if legacy_data is not None:
                await self._finish_or_warn(data, legacy, legacy_data)
            return data
        if legacy_data is None:
            return None
        if self._legacy_unambiguous is None or not self._legacy_unambiguous():
            self.migration = "ambiguous"
            _LOGGER.warning(
                "FloorPredict: saved state %s not migrated to %s: its origin is ambiguous (several or no configured "
                "thermostat give that name); starting without resume", self._legacy_key, self.key)
            return None
        mark = {"key": self._legacy_key, "saved_at": legacy_data.get("saved_at") if isinstance(legacy_data, dict) else None}
        new_data = {**legacy_data, "migrated_from": mark}
        self._mark = mark
        await self._store.async_save(new_data)
        check = await Store(self._hass, STORAGE_VERSION, self.key).async_load()
        if check != new_data:
            self.migration = "unverified"
            _LOGGER.error("FloorPredict: migrated state %s could not be read back identical; %s kept", self.key, self._legacy_key)
            return new_data
        await self._archive(legacy, legacy_data)
        self.migration = "migrated"
        _LOGGER.info("FloorPredict: saved state migrated from %s to %s (archive %s)", self._legacy_key, self.key, self.archive_key)
        return new_data

    async def _archive(self, legacy: Store, legacy_data: dict) -> None:
        """Archive the old key without ever overwriting an earlier archive (a second migration
        after a return to 0.4.2 and a reinstallation keeps both)."""
        key = self._legacy_key + ARCHIVE_SUFFIX
        n = 1
        while await Store(self._hass, STORAGE_VERSION, key).async_load() is not None:
            n += 1
            key = f"{self._legacy_key}{ARCHIVE_SUFFIX}.{n}"
        await Store(self._hass, STORAGE_VERSION, key).async_save(legacy_data)
        await legacy.async_remove()
        self.archive_key = key

    async def _finish_or_warn(self, data: dict, legacy: Store, legacy_data: dict) -> None:
        mark = data.get("migrated_from") if isinstance(data, dict) else None
        same = (isinstance(mark, dict) and mark.get("key") == self._legacy_key and isinstance(legacy_data, dict)
                and mark.get("saved_at") == legacy_data.get("saved_at"))
        if same:
            # interrupted migration: the new state is written and verified, archive the old key
            await self._archive(legacy, legacy_data)
            self.migration = "completed"
            _LOGGER.info("FloorPredict: interrupted migration of %s completed (archive %s)", self._legacy_key, self.archive_key)
        else:
            self.migration = "legacy_left"
            new_at = data.get("saved_at") if isinstance(data, dict) else None
            old_at = legacy_data.get("saved_at") if isinstance(legacy_data, dict) else None
            _LOGGER.warning(
                "FloorPredict: %s (saved_at %s) exists next to %s (saved_at %s) and is not the one migrated (run of an "
                "older plugin after a return?); left untouched, no merge. To resume from it, archive %s with the "
                "plugin stopped, then restart for a new controlled migration", self._legacy_key, old_at, self.key,
                new_at, self.key)

    def _snapshot(self, algo) -> dict:
        """Independent copy of the whole state, taken now on the event loop. ``async_save`` keeps the object until
        the write (write lock, or the
        final write while Home Assistant stops): without a copy, the live buffer lists, books,
        dictionaries of the learning and of the controller could change before serialization."""
        data = copy.deepcopy(algo.save_state())
        if self._mark is not None:
            data["migrated_from"] = copy.deepcopy(self._mark)
        if self._import_mark is not None:
            data["imported_from"] = copy.deepcopy(self._import_mark)
        return data

    def save_now(self, algo) -> Coroutine[Any, Any, None]:
        self._save_due = 0.0
        return self._store.async_save(self._snapshot(algo))

    def schedule_save(self, algo) -> None:
        now = time.monotonic()
        if now < self._save_due:
            return
        try:
            self._store.async_delay_save(lambda: self._snapshot(algo), SAVE_DELAY_SEC)
            self._save_due = now + SAVE_DELAY_SEC
        except Exception as err:  # pragma: no cover - defensive
            _LOGGER.error("Failed to schedule FloorPredict state save: %s", err)
