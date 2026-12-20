from __future__ import annotations

import ctypes

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from .platform_api import (
    IS_MACOS,
    NSPoint,
    cls,
    msg0,
    msg0_double,
    msg0_nsrect,
    msg1_nspoint,
)


def blender_to_cocoa(
    region_x: int,
    region_y: int,
    local_x: float,
    local_y: float,
    *,
    ns_window_ptr: int,
) -> tuple[float, float] | None:
    try:
        if not ns_window_ptr:
            return None
        ns_window = ctypes.c_void_p(ns_window_ptr)

        scale_factor = msg0_double(ns_window, "backingScaleFactor")
        if scale_factor <= 0:
            scale_factor = 1.0

        px = float(region_x) + float(local_x)
        py = float(region_y) + float(local_y)
        wx = px / scale_factor
        wy = py / scale_factor

        # Convert window coordinates to global screen coordinates (firstRectForCharacterRange: expects screen coords)
        pt = msg1_nspoint(ns_window, "convertPointToScreen:", NSPoint(wx, wy))
        return (pt.x, pt.y)
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception(
            "ExceptionPolicy",
            e,
            "recoverable fallback path",
            throttle_key="positioning:blender_to_cocoa",
        )
        return None


def blender_to_screen(
    region_x: int,
    region_y: int,
    local_x: float,
    local_y: float,
    offset: tuple[float, float] = (0.0, 0.0),
    *,
    ns_window_ptr: int,
) -> tuple[int, int] | None:
    if not IS_MACOS:
        return None
    cocoa_point = blender_to_cocoa(
        region_x,
        region_y,
        local_x + offset[0],
        local_y + offset[1],
        ns_window_ptr=ns_window_ptr,
    )
    if cocoa_point is None:
        return None
    x, y = cocoa_point
    return (int(x), int(y))


def primary_screen_top() -> float | None:
    """Return the AppKit top edge of the global coordinate origin screen."""

    if not IS_MACOS:
        return None
    try:
        screens = msg0(cls("NSScreen"), "screens")
        screen = msg0(screens, "firstObject") if screens else None
        if not screen:
            return None
        frame = msg0_nsrect(screen, "frame")
        if frame.size.height <= 0:
            return None
        return float(frame.origin.y + frame.size.height)
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception(
            "ExceptionPolicy",
            e,
            "recoverable fallback path",
            throttle_key="positioning:primary_screen_top",
        )
        return None


def screen_to_window_pixels(
    screen_x: float,
    screen_y: float,
    *,
    ns_window_ptr: int,
) -> tuple[float, float] | None:
    try:
        if not ns_window_ptr:
            return None
        ns_window = ctypes.c_void_p(ns_window_ptr)

        scale_factor = msg0_double(ns_window, "backingScaleFactor")
        if scale_factor <= 0:
            scale_factor = 1.0

        pt = msg1_nspoint(ns_window, "convertPointFromScreen:", NSPoint(float(screen_x), float(screen_y)))
        return (pt.x * scale_factor, pt.y * scale_factor)
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception(
            "ExceptionPolicy",
            e,
            "recoverable fallback path",
            throttle_key="positioning:screen_to_window_pixels",
        )
        return None
