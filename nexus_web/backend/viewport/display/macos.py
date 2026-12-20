"""macOS display refresh-rate and backing-scale probing."""

from __future__ import annotations

import ctypes

from ....contracts.dynlib import load_cdll_candidates
from ....contracts.errors import ignore_exception
from .common import coerce_window_rect, highest_normalized_display_refresh_hz, normalize_display_refresh_hz

_DYLIB_DOMAIN = "web.backend"
_MAX_ACTIVE_DISPLAYS = 16


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(
        category,
        exc,
        message,
        throttle_key="NexusWebBackend:dylib:fallback",
    )


def _load_cdll_candidates(candidates: tuple[str, ...], *, tag: str) -> ctypes.CDLL | None:
    return load_cdll_candidates(
        candidates,
        required=False,
        tag=tag,
        domain=_DYLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )


def resolve_display_refresh_hz_macos(window: object | None) -> float | None:
    rect = None if window is None else coerce_window_rect(window)
    try:
        core_graphics = _load_cdll_candidates(("CoreGraphics",), tag="backend.refresh.darwin")
        if core_graphics is None:
            return None
        core_foundation = _load_cdll_candidates(("CoreFoundation",), tag="backend.refresh.darwin.cf")
        if core_foundation is None:
            return None
        _configure_core_foundation_symbols(core_foundation)
        _configure_core_graphics_symbols(core_graphics)
        return _refresh_for_display(
            core_graphics,
            core_foundation,
            _display_id_for_window_rect(core_graphics, rect),
        )
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query display refresh rate on macOS",
            throttle_key="NexusWebBackend:display_refresh_darwin",
        )
        return None
    except (TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query display refresh rate on macOS",
            throttle_key="NexusWebBackend:display_refresh_darwin",
        )
        return None


def resolve_highest_display_refresh_hz_macos() -> float | None:
    try:
        core_graphics = _load_cdll_candidates(("CoreGraphics",), tag="backend.refresh.darwin.all")
        if core_graphics is None:
            return None
        core_foundation = _load_cdll_candidates(("CoreFoundation",), tag="backend.refresh.darwin.all.cf")
        if core_foundation is None:
            return None
        _configure_core_foundation_symbols(core_foundation)
        _configure_core_graphics_symbols(core_graphics)
        refresh_rates: list[float] = []
        for display_id in _active_display_ids(core_graphics):
            refresh_hz = _refresh_for_display(core_graphics, core_foundation, display_id)
            if refresh_hz is not None:
                refresh_rates.append(refresh_hz)
        return highest_normalized_display_refresh_hz(refresh_rates)
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query highest display refresh rate on macOS",
            throttle_key="NexusWebBackend:display_refresh_darwin_all",
        )
        return None
    except (TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query highest display refresh rate on macOS",
            throttle_key="NexusWebBackend:display_refresh_darwin_all",
        )
        return None


def _configure_core_foundation_symbols(core_foundation: ctypes.CDLL) -> None:
    core_foundation.CFRelease.argtypes = [ctypes.c_void_p]
    core_foundation.CFRelease.restype = None


def _configure_core_graphics_symbols(core_graphics: ctypes.CDLL) -> None:
    core_graphics.CGMainDisplayID.argtypes = []
    core_graphics.CGMainDisplayID.restype = ctypes.c_uint32
    core_graphics.CGGetActiveDisplayList.argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    core_graphics.CGGetActiveDisplayList.restype = ctypes.c_int32
    core_graphics.CGDisplayBounds.argtypes = [ctypes.c_uint32]
    core_graphics.CGDisplayBounds.restype = _CGRect
    core_graphics.CGDisplayCopyDisplayMode.argtypes = [ctypes.c_uint32]
    core_graphics.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
    core_graphics.CGDisplayModeGetRefreshRate.argtypes = [ctypes.c_void_p]
    core_graphics.CGDisplayModeGetRefreshRate.restype = ctypes.c_double
    core_graphics.CGDisplayModeGetWidth.argtypes = [ctypes.c_void_p]
    core_graphics.CGDisplayModeGetWidth.restype = ctypes.c_size_t
    core_graphics.CGDisplayModeGetPixelWidth.argtypes = [ctypes.c_void_p]
    core_graphics.CGDisplayModeGetPixelWidth.restype = ctypes.c_size_t


def _display_id_for_window_rect(
    core_graphics: ctypes.CDLL,
    rect: tuple[int, int, int, int] | None,
) -> int:
    main_display_id = int(core_graphics.CGMainDisplayID())
    if rect is None:
        return main_display_id
    display_bounds = tuple(
        (display_id, core_graphics.CGDisplayBounds(display_id)) for display_id in _active_display_ids(core_graphics)
    )
    if not display_bounds:
        return main_display_id

    overlap_display_id = _largest_overlap_display_id(display_bounds, rect=rect)
    if overlap_display_id is not None:
        return overlap_display_id

    center_x = float(rect[0] + rect[2] / 2.0)
    center_y = float(rect[1] + rect[3] / 2.0)
    return min(
        display_bounds,
        key=lambda item: _squared_distance_to_bounds(
            item[1],
            x=center_x,
            y=center_y,
        ),
    )[0]


def _largest_overlap_display_id(
    display_bounds: tuple[tuple[int, _CGRect], ...],
    *,
    rect: tuple[int, int, int, int],
) -> int | None:
    overlap_areas = tuple((display_id, _window_overlap_area(rect, bounds)) for display_id, bounds in display_bounds)
    largest_overlap = max(area for _display_id, area in overlap_areas)
    if largest_overlap <= 0.0:
        return None
    candidates = {display_id for display_id, area in overlap_areas if area == largest_overlap}
    center_x = float(rect[0] + rect[2] / 2.0)
    center_y = float(rect[1] + rect[3] / 2.0)
    for display_id, bounds in display_bounds:
        if display_id in candidates and _bounds_contains_point(bounds, center_x=center_x, center_y=center_y):
            return display_id
    return next(display_id for display_id, _bounds in display_bounds if display_id in candidates)


def _window_overlap_area(rect: tuple[int, int, int, int], bounds: _CGRect) -> float:
    window_left = float(rect[0])
    window_top = float(rect[1])
    window_right = window_left + float(rect[2])
    window_bottom = window_top + float(rect[3])
    display_left = float(bounds.origin.x)
    display_top = float(bounds.origin.y)
    display_right = display_left + float(bounds.size.width)
    display_bottom = display_top + float(bounds.size.height)
    width = max(0.0, min(window_right, display_right) - max(window_left, display_left))
    height = max(0.0, min(window_bottom, display_bottom) - max(window_top, display_top))
    return width * height


def _squared_distance_to_bounds(bounds: _CGRect, *, x: float, y: float) -> float:
    min_x = float(bounds.origin.x)
    min_y = float(bounds.origin.y)
    max_x = min_x + float(bounds.size.width)
    max_y = min_y + float(bounds.size.height)
    dx = max(min_x - x, 0.0, x - max_x)
    dy = max(min_y - y, 0.0, y - max_y)
    return dx * dx + dy * dy


def _active_display_ids(core_graphics: ctypes.CDLL) -> tuple[int, ...]:
    # CoreGraphics has no small API-enforced maximum; 16 keeps this path bounded
    # while still covering ordinary multi-display workstations.
    display_ids = (ctypes.c_uint32 * _MAX_ACTIVE_DISPLAYS)()
    display_count = ctypes.c_uint32(0)
    result = core_graphics.CGGetActiveDisplayList(
        _MAX_ACTIVE_DISPLAYS,
        display_ids,
        ctypes.byref(display_count),
    )
    if result != 0:
        return ()
    return tuple(int(display_ids[index]) for index in range(int(display_count.value)))


def _bounds_contains_point(bounds: _CGRect, *, center_x: float, center_y: float) -> bool:
    min_x = float(bounds.origin.x)
    min_y = float(bounds.origin.y)
    max_x = min_x + float(bounds.size.width)
    max_y = min_y + float(bounds.size.height)
    return min_x <= center_x < max_x and min_y <= center_y < max_y


def _refresh_for_display(
    core_graphics: ctypes.CDLL,
    core_foundation: ctypes.CDLL,
    display_id: int,
) -> float | None:
    mode = core_graphics.CGDisplayCopyDisplayMode(int(display_id))
    if not mode:
        return None
    try:
        return normalize_display_refresh_hz(core_graphics.CGDisplayModeGetRefreshRate(mode))
    finally:
        core_foundation.CFRelease(mode)


def resolve_display_scale_macos(window: object | None) -> float | None:
    """Return the backing scale (pixels per point) of the window's display.

    The pixel-width / point-width ratio of the current display mode is the
    backing scale (2.0 on Retina, 1.0 on standard displays). Apple warns the
    scale has no fixed physical meaning across mirrored or scaled modes, which
    is fine here: the ratio is by definition the factor macOS uses to map
    points to backing pixels, and that is exactly what CEF needs.
    """

    rect = None if window is None else coerce_window_rect(window)
    try:
        core_graphics = _load_cdll_candidates(("CoreGraphics",), tag="backend.scale.darwin")
        if core_graphics is None:
            return None
        core_foundation = _load_cdll_candidates(("CoreFoundation",), tag="backend.scale.darwin.cf")
        if core_foundation is None:
            return None
        _configure_core_foundation_symbols(core_foundation)
        _configure_core_graphics_symbols(core_graphics)
        return _scale_for_display(
            core_graphics,
            core_foundation,
            _display_id_for_window_rect(core_graphics, rect),
        )
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query display backing scale on macOS",
            throttle_key="NexusWebBackend:display_scale_darwin",
        )
        return None


def _scale_for_display(
    core_graphics: ctypes.CDLL,
    core_foundation: ctypes.CDLL,
    display_id: int,
) -> float | None:
    mode = core_graphics.CGDisplayCopyDisplayMode(int(display_id))
    if not mode:
        return None
    try:
        point_width = int(core_graphics.CGDisplayModeGetWidth(mode))
        pixel_width = int(core_graphics.CGDisplayModeGetPixelWidth(mode))
    finally:
        core_foundation.CFRelease(mode)
    if point_width <= 0 or pixel_width <= 0:
        return None
    return float(pixel_width) / float(point_width)


__all__ = [
    "resolve_display_refresh_hz_macos",
    "resolve_display_scale_macos",
    "resolve_highest_display_refresh_hz_macos",
]
