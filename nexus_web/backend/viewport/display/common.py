"""Shared display refresh helpers."""

from __future__ import annotations

import math
from collections.abc import Iterable

WEB_FRAME_RATE_FALLBACK = 120
WEB_FRAME_RATE_LOW_LATENCY = 120
WEB_FRAME_RATE_MAX = 144


def normalize_display_refresh_hz(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str, bytes)):
        return None
    try:
        refresh_hz = float(value)
    except (TypeError, ValueError):
        return None
    # Windows GetDeviceCaps(VREFRESH) returns 0 or 1 to signal "unknown",
    # so <= 1.0 filters that sentinel as well as physically impossible rates.
    if not math.isfinite(refresh_hz) or refresh_hz <= 1.0 or refresh_hz > 1000.0:
        return None
    return refresh_hz


def highest_normalized_display_refresh_hz(values: Iterable[object]) -> float | None:
    refresh_rates = [refresh_hz for value in values if (refresh_hz := normalize_display_refresh_hz(value)) is not None]
    if not refresh_rates:
        return None
    return max(refresh_rates)


def web_frame_rate_for_refresh_hz(value: object) -> int:
    refresh_hz = normalize_display_refresh_hz(value)
    if refresh_hz is None:
        return WEB_FRAME_RATE_FALLBACK
    rounded = int(refresh_hz + 0.5)
    # Windowless CEF and Blender present on independent clocks. Giving CEF at
    # least two paint opportunities per 60 Hz display interval lets Blender's
    # next draw consume a recent frame instead of waiting an extra interval.
    # This is a maximum paint rate, not a request to repaint static pages.
    return max(WEB_FRAME_RATE_LOW_LATENCY, min(WEB_FRAME_RATE_MAX, rounded))


def coerce_window_rect(window: object) -> tuple[int, int, int, int] | None:
    raw_x = getattr(window, "x", None)
    raw_y = getattr(window, "y", None)
    raw_width = getattr(window, "width", None)
    raw_height = getattr(window, "height", None)
    scalar_types = (int, float, str, bytes, bytearray)
    if isinstance(raw_x, bool) or not isinstance(raw_x, scalar_types):
        return None
    if isinstance(raw_y, bool) or not isinstance(raw_y, scalar_types):
        return None
    if isinstance(raw_width, bool) or not isinstance(raw_width, scalar_types):
        return None
    if isinstance(raw_height, bool) or not isinstance(raw_height, scalar_types):
        return None
    try:
        x = int(raw_x)
        y = int(raw_y)
        width = int(raw_width)
        height = int(raw_height)
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return (x, y, width, height)


__all__ = [
    "WEB_FRAME_RATE_FALLBACK",
    "WEB_FRAME_RATE_LOW_LATENCY",
    "WEB_FRAME_RATE_MAX",
    "coerce_window_rect",
    "highest_normalized_display_refresh_hz",
    "normalize_display_refresh_hz",
    "web_frame_rate_for_refresh_hz",
]
