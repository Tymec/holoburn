"""The numbers the four generators accept: one table for the REST endpoints and the MCP tool schemas.

A value outside its range is refused, never clamped without a word. The page's inputs stay inside these ranges."""

from __future__ import annotations

import math
from typing import Any, Iterable

# name: (lowest, highest)
LIMITS: dict[str, tuple[float, float]] = {
    "views": (2, 7),
    "turn": (1, 30),  # degrees across all views
    "yaw": (-360, 360),
    "pitch": (-360, 360),
    "zoom": (0.2, 20),  # the view renderers draw nothing smaller than 0.2
    "strength": (0, 20),
    "focus": (0, 1),
    "distance": (15, 100),  # cm
    "detail": (0.03, 0.3),  # mm, the DVD engine's cell size
    "seam_feather": (0, 20),
    "copies": (1, 8),
    "threshold": (0, 1),
    "rotate": (-360, 360),
    "move": (-120, 120),  # tilt and 2D pictures; a BD-R hologram
    "tilt_width": (15, 240),
    "art_width": (5, 240),
    "frames": (6, 120),
    "repeat_count": (2, 36),
    "repeat_gap": (0, 60),
}
BDR_MIN_DETAIL = 0.05  # mm, the BD-R encoder's smallest cell


def problem(label: str, value: Any, lo: float, hi: float) -> str:
    """Why `value` is not a finite number from lo to hi; "" when it is."""
    if math.isfinite(value) and lo <= value <= hi:
        return ""
    return f"{label} must be between {lo:g} and {hi:g} (got {value:g})"


def first_problem(checks: Iterable[tuple[str, Any, tuple[float, float]]]) -> str:
    """The first problem in (label, value, (lo, hi)) checks; a value of None was not given and is not checked."""
    for label, value, (lo, hi) in checks:
        if value is not None and (why := problem(label, value, lo, hi)):
            return why
    return ""


def hologram_width(*, bdr: bool, large: bool) -> tuple[float, float]:
    """Picture width in mm the disc can hold (`large`: Large or full disc). Matches parallax.disc_box."""
    if bdr:
        return 8.0, 116.0 if large else 65.0
    return 15.0, 116.0 if large else 80.0


def hologram_moves(*, bdr: bool, vertical: bool, full: bool) -> tuple[tuple[float, float], tuple[float, float]]:
    """(Move X, Move Y) ranges in mm, as the user gives them (as seen on the turned disc when `vertical`).
    The DVD engine stops at these; a BD-R picture is not clamped."""
    if bdr:
        return LIMITS["move"], LIMITS["move"]
    if full:
        return (-40.0, 40.0), (-40.0, 40.0)
    return ((-30.0, 30.0), (-40.0, 40.0)) if vertical else ((-40.0, 40.0), (-30.0, 30.0))
