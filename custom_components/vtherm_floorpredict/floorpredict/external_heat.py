"""Rise of the air that the floor cannot explain: fire, stove, oven, strong sun, people.

The model knows the floor and the outdoor temperature only. Readings taken under another heat
source teach it nothing about the floor: once recognised, their period is left out of the
learning. The heating decisions, the safeguards and the alerts do not change.

Only a floor that is off is judged: while it heats, a fast rise may also be a floor stronger than
the model. Two rules, by time since the cut:

* up to ``FREE_RISE_S``, the air may go on rising. It is abnormal above
  air at the cut + ``RISE_FACTOR`` x forecast rise + 2 x ``MARGIN_C`` (the forecast itself may be
  wrong by ``MARGIN_C`` without the model being declared divergent);
* later the floor has released its heat. The air is abnormal at ``MARGIN_C`` above its lowest
  reading of the last ``RISE_WINDOW_S``. A slower rise (milder weather, neighbouring rooms heated
  again) is an ordinary one.

The bounds are wide on purpose: in a room that the starting model describes badly, leaving out
normal readings would prevent the correction. A moderate rise, or one in a room that heats every
few hours, is therefore not recognised."""
from __future__ import annotations

import math

# horizon of the free-rise forecast (``ControllerConfig.horizon_s``)
FREE_RISE_S = 8 * 3600.0
# the learning may double the power and halve the capacities: a room that warms four times faster
# than the model is still a room it has to learn from
RISE_FACTOR = 4.0
# same value as the error that declares the model divergent and as the overshoot alert
MARGIN_C = 0.5
# longest forecast horizon of the learning: a rise of ``MARGIN_C`` within it spoils a forecast
RISE_WINDOW_S = 4 * 3600.0
# a rise is closed after this at the latest, the air may never come back to its level; if the heat
# goes on, the next rise is recognised in its turn
MAX_S = 24 * 3600.0
# the rise is over once the air is back this close to where it started (error that ends a divergence)
END_MARGIN_C = 0.2

_NUMBERS = ("off_ts", "cut_c", "rise_c", "start_ts", "level_c", "max_c")


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


class ExternalHeatWatch:
    def __init__(self) -> None:
        self.off_ts: float | None = None     # the floor is off since
        self.cut_c: float | None = None      # air at the cut; None: no forecast to compare with
        self.rise_c: float | None = None     # rise forecast at the cut
        # [ts, air] once the floor has released its heat, over the last RISE_WINDOW_S: the lowest
        # reading first, then the lowest after it, and so on
        self.lows: list[list[float]] = []
        self.start_ts: float | None = None   # rise in progress since (None: none)
        self.level_c: float | None = None    # air expected without it
        self.max_c: float | None = None

    @property
    def active(self) -> bool:
        return self.start_ts is not None

    def heating(self) -> bool:
        """The floor heats, or may have: nothing can be told. True when a rise was in progress."""
        was = self.active
        self.__init__()
        return was

    def idle(self, ts: float, air: float | None = None, peak: float | None = None) -> None:
        """The floor is off. At a cut, ``air`` is the last reading and ``peak`` the forecast one."""
        if self.off_ts is not None:
            return
        self.off_ts = ts
        if air is not None and peak is not None:
            self.cut_c, self.rise_c = air, max(0.0, peak - air)

    def observe(self, ts: float, air: float) -> str | None:
        """One reading: "started", "continued", "ended", or None when nothing is abnormal."""
        if self.off_ts is None or ts < self.off_ts:
            return None
        if self.active:
            self.max_c = max(self.max_c, air)
            if air > self.level_c + END_MARGIN_C and ts - self.start_ts <= MAX_S:
                return "continued"
            self.start_ts = self.level_c = self.max_c = None
            return "ended"
        if ts - self.off_ts <= FREE_RISE_S:
            if self.cut_c is None or air <= self.cut_c + RISE_FACTOR * self.rise_c + 2.0 * MARGIN_C:
                return None
            self.start_ts, self.level_c = self.off_ts, self.cut_c + self.rise_c
        else:
            self.lows = [r for r in self.lows if ts - r[0] <= RISE_WINDOW_S and r[1] < air] + [[ts, air]]
            if air <= self.lows[0][1] + MARGIN_C:
                return None
            self.start_ts, self.level_c = self.lows[0]
            self.lows = []
        self.max_c = air
        return "started"

    def to_dict(self) -> dict:
        return {**{k: getattr(self, k) for k in _NUMBERS}, "lows": [list(r) for r in self.lows]}

    def load(self, d) -> None:
        """A state saved before this watch, or a damaged one, starts it again from nothing."""
        self.__init__()
        if not isinstance(d, dict):
            return
        v = {k: d.get(k) for k in _NUMBERS}
        lows = d.get("lows")
        if any(x is not None and not _number(x) for x in v.values()):
            return
        if not isinstance(lows, list) or not all(
                isinstance(r, list) and len(r) == 2 and _number(r[0]) and _number(r[1]) for r in lows):
            return
        # values that only make sense together
        if any(len({v[k] is None for k in group}) > 1
               for group in (("cut_c", "rise_c"), ("start_ts", "level_c", "max_c"))):
            return
        if v["off_ts"] is None:
            return
        for k, x in v.items():
            setattr(self, k, x)
        self.lows = [list(r) for r in lows]
