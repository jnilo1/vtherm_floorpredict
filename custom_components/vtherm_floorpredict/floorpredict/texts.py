"""Texts of the journal and of the diagnostics (reasons, events, verdicts), in French when Home
Assistant is in French, in English otherwise, with the matching number format. A text is written
once, in the language in force at that time. Only the texts change: identifiers
(``Multipliers.key()``, refusal keys, event kinds) and stored numbers keep their format."""
from __future__ import annotations

_french = False


def set_language(language: str | None) -> None:
    """Language of Home Assistant, set by the HA handler (one language for all thermostats)."""
    global _french  # pylint: disable=global-statement
    _french = str(language or "").lower().split("-")[0] == "fr"


def tr(fr: str, en: str) -> str:
    return fr if _french else en


def num(x: float, digits: int = 2, sign: bool = False) -> str:
    """``num(-0.0123, 3, sign=True)`` -> "−0.012", in French "−0,012"."""
    s = f"{x:+.{digits}f}" if sign else f"{x:.{digits}f}"
    s = s.replace("-", "−")
    return s.replace(".", ",") if _french else s


def rel(new: float, old: float) -> str:
    """Relative change for display, "(−1.3%)"; empty when the reference is zero. Scores rounded to
    two decimals can look equal while their difference drives a decision: the percentage keeps it."""
    if not old:
        return ""
    return f" ({num(100.0 * (new - old) / old, 1, sign=True)}{tr(' %', '%')})"


def mult(m) -> str:
    """A set of multipliers for display: "0.9000/1.0000/1.0000", with decimal commas in French."""
    return "/".join(num(getattr(m, n), 4) for n in m.NAMES)
