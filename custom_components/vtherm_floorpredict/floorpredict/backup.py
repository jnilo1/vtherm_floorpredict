"""Backup power while the room sensor is silent (dead-sensor policy of ``algo.py``).

Common rule: the power is the fixed one configured in
VTherm (``safety_default_on_percent``). It is never raised with the cold: no indoor measurement
would control it, and no percentage suits every house. One option, off by default, brings it to 0
when three conditions hold together: the frost preset is the one requested, every valid outdoor
reading has been at or above a threshold for a minimum duration without a significant gap, and
the last of them is recent. Any doubt (no outdoor sensor, reading too old, history too short after
a restart) gives the configured power back.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# after a restart, Home Assistant may publish the cached outdoor value again with the date of the
# start: the value saved before it is not a new reading until it changes or is written again later
# than this
RESTORED_VALUE_HOLD_S = 600.0
CLOCK_TOLERANCE_S = 60.0


@dataclass(frozen=True)
class BackupConfig:
    mild_cut: bool = False             # 0 % in frost by mild weather
    outdoor_min_c: float = 5.0         # also the threshold of the cold alert
    outdoor_duration_s: float = 24 * 3600.0
    outdoor_max_age_s: float = 3 * 3600.0


class BackupPolicy:
    """Outdoor history and the backup power it allows."""

    def __init__(self, config: BackupConfig | None = None) -> None:
        self.config = config or BackupConfig()
        self.last_value: float | None = None
        self.last_ts: float | None = None
        self.mild_since: float | None = None   # start of the unbroken run of readings >= threshold
        self._held: dict | None = None         # value restored from the save, see above

    def observe(self, value: float | None, ts: float | None, now: float) -> None:
        """A valid outdoor reading and its date; anything else is ignored (it ages the last one)."""
        if value is None or ts is None or not math.isfinite(value) or ts > now + CLOCK_TOLERANCE_S:
            return
        if self.last_ts is not None and ts <= self.last_ts:
            return
        if self._held is not None:
            first = self._held.setdefault("first_ts", ts)
            if value == self._held["value"] and ts <= first + RESTORED_VALUE_HOLD_S:
                return
            self._held = None
        gap = self.last_ts is None or ts - self.last_ts > self.config.outdoor_max_age_s
        self.last_value, self.last_ts = float(value), ts
        if value < self.config.outdoor_min_c:
            self.mild_since = None
        elif self.mild_since is None or gap:
            self.mild_since = ts

    def recent_outdoor(self, now: float) -> float | None:
        """The last outdoor reading when it is recent enough, else None."""
        if self.last_ts is None or now - self.last_ts > self.config.outdoor_max_age_s:
            return None
        return self.last_value

    def is_cold(self, now: float) -> bool:
        t = self.recent_outdoor(now)
        return t is not None and t < self.config.outdoor_min_c

    def reason(self, now: float, frost_requested: bool) -> str:
        """Why the backup power is what it is; "mild" is the only one that brings it to 0."""
        if not self.config.mild_cut:
            return "option_off"
        if not frost_requested:
            return "not_frost"
        if self.recent_outdoor(now) is None:
            return "outdoor_unknown"
        if self.mild_since is None:
            return "cold"
        if now - self.mild_since < self.config.outdoor_duration_s:
            return "history_short"
        return "mild"

    # -- persistence -------------------------------------------------------

    def to_dict(self) -> dict:
        return {"value": self.last_value, "ts": self.last_ts, "mild_since": self.mild_since,
                "outdoor_min_c": self.config.outdoor_min_c}

    def load(self, data, now: float) -> None:
        """The history goes on across a restart; its gap is judged at the next reading. It is
        dropped when it is incoherent or was built with another threshold."""
        if not isinstance(data, dict):
            return
        value, ts, since = data.get("value"), data.get("ts"), data.get("mild_since")
        ok = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
        if not ok(value) or not ok(ts) or ts > now + CLOCK_TOLERANCE_S:
            return
        if self.last_ts is not None and self.last_ts > ts:
            # readings taken since the start, before this load: they are judged again
            newer = (self.last_value, self.last_ts)
        else:
            newer = None
        self.last_value, self.last_ts = float(value), float(ts)
        self.mild_since = float(since) if ok(since) and since <= ts and value >= self.config.outdoor_min_c \
            and data.get("outdoor_min_c") == self.config.outdoor_min_c else None
        self._held = {"value": self.last_value}
        if newer is not None:
            self.observe(newer[0], newer[1], now)
