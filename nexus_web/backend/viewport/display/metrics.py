"""Blender backend display helpers."""

from __future__ import annotations

import time as _time

from ....contracts.platform import is_macos, is_windows
from ... import environment
from .. import area as area_backend
from .common import web_frame_rate_for_refresh_hz

_DISPLAY_REFRESH_CACHE_TTL_SECONDS = 0.25
_DISPLAY_SCALE_CACHE_TTL_SECONDS = 0.25

_display_refresh_cache_by_window: dict[int, tuple[float, float]] = {}
_display_scale_cache_by_window: dict[int, tuple[float, float]] = {}


def _positive_float(value: object, *, fallback: float) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool):
        normalized = float(value)
        if normalized > 0.0:
            return normalized
    return fallback


def current_ui_scale() -> float:
    """Return Blender UI scale without exposing ``bpy`` to callers."""

    module = environment.load_bpy_module()
    if module is None:
        return 1.0
    context = getattr(module, "context", None)
    preferences = getattr(context, "preferences", None)
    system = getattr(preferences, "system", None)
    return _positive_float(getattr(system, "ui_scale", 1.0), fallback=1.0)


def current_web_window_display_scale(*, window_pointer: int | None = None) -> float:
    """Return the single CSS-to-physical scale for Nexus Web window geometry.

    Blender documents ``system.ui_scale`` as the complete multiplier for
    custom UI elements: it already folds the OS display scaling (macOS
    backing scale, Windows per-monitor DPI) together with the user's
    interface-scale preference. It is therefore the whole truth for mapping
    CSS units to framebuffer pixels. ``system.pixel_size`` must never be
    multiplied on top of it: that double-counts the OS factor and rendered
    a 4x oversized offscreen texture on Retina displays, where 3/4 of every
    frame was composited work that could never reach the screen.

    With ``window_pointer`` the scale is resolved for that Blender window's
    display: interface-scale preference x the display's OS scale, mirroring
    Blender's own per-window DPI formula. This is what keeps windows correct
    on mixed-DPI multi-monitor setups, where the process-global ``ui_scale``
    only reflects whichever window Blender evaluated last. When the window or
    the OS query is unavailable the process-global value is the best truth.

    Both the draw rect and the CEF ``device_scale_factor`` must be derived
    from this one value so the backing texture stays 1:1 with the pixels
    shown on screen. Falls back to 1.0 in Blender-less environments (tests).
    """

    if window_pointer is not None:
        os_scale = _window_os_display_scale(window_pointer)
        if os_scale is not None:
            return _current_ui_scale_preference() * os_scale
    return current_ui_scale()


def _current_ui_scale_preference() -> float:
    """Return the user's interface-scale preference (``view.ui_scale``).

    Distinct from ``system.ui_scale``: this is only the user-chosen multiplier
    without the OS display factor, so it can be recombined with a per-window
    OS scale without counting the OS factor twice.
    """

    module = environment.load_bpy_module()
    if module is None:
        return 1.0
    context = getattr(module, "context", None)
    preferences = getattr(context, "preferences", None)
    view = getattr(preferences, "view", None)
    return _positive_float(getattr(view, "ui_scale", 1.0), fallback=1.0)


def _window_os_display_scale(window_pointer: int) -> float | None:
    now_perf = _time.perf_counter()
    _prune_display_scale_cache(now_perf=now_perf)
    cached = _display_scale_cache_by_window.get(window_pointer)
    if cached is not None and (now_perf - cached[1]) <= _DISPLAY_SCALE_CACHE_TTL_SECONDS:
        return cached[0]
    window = area_backend.find_window_by_pointer(window_pointer)
    if window is None:
        _display_scale_cache_by_window.pop(window_pointer, None)
        return None
    scale = _resolve_display_scale(window)
    if scale is None or scale <= 0.0:
        _display_scale_cache_by_window.pop(window_pointer, None)
        return None
    _display_scale_cache_by_window[window_pointer] = (scale, now_perf)
    return scale


def _prune_display_scale_cache(*, now_perf: float) -> None:
    stale_window_ptrs = [
        window_ptr
        for window_ptr, (_scale, cached_at) in _display_scale_cache_by_window.items()
        if (now_perf - cached_at) > _DISPLAY_SCALE_CACHE_TTL_SECONDS
    ]
    for window_ptr in stale_window_ptrs:
        _display_scale_cache_by_window.pop(window_ptr, None)


def _resolve_display_scale(window: object | None) -> float | None:
    if is_windows():
        from .windows import resolve_display_scale_windows

        return resolve_display_scale_windows(window)
    if is_macos():
        from .macos import resolve_display_scale_macos

        return resolve_display_scale_macos(window)
    return None


def current_display_refresh_hz(*, window_pointer: int | None = None) -> float | None:
    """Return the display refresh rate for the target Blender window when available."""

    if window_pointer is None:
        return _resolve_display_refresh_hz(None)

    now_perf = _time.perf_counter()
    _prune_display_refresh_cache(now_perf=now_perf)
    cached = _display_refresh_cache_by_window.get(window_pointer)
    if cached is not None and (now_perf - cached[1]) <= _DISPLAY_REFRESH_CACHE_TTL_SECONDS:
        return cached[0]
    refresh_hz = _resolve_display_refresh_hz(area_backend.find_window_by_pointer(window_pointer))
    if refresh_hz is None:
        _display_refresh_cache_by_window.pop(window_pointer, None)
        return None
    _display_refresh_cache_by_window[window_pointer] = (refresh_hz, now_perf)
    return refresh_hz


def highest_display_refresh_hz() -> float | None:
    """Return the highest refresh rate among all connected displays."""

    if is_windows():
        from .windows import resolve_highest_display_refresh_hz_windows

        return resolve_highest_display_refresh_hz_windows()
    if is_macos():
        from .macos import resolve_highest_display_refresh_hz_macos

        return resolve_highest_display_refresh_hz_macos()
    return None


def current_web_frame_rate() -> int:
    """Return the helper offscreen frame-rate cap for this machine."""

    return web_frame_rate_for_refresh_hz(highest_display_refresh_hz())


def _prune_display_refresh_cache(*, now_perf: float) -> None:
    stale_window_ptrs = [
        window_ptr
        for window_ptr, (_refresh_hz, cached_at) in _display_refresh_cache_by_window.items()
        if (now_perf - cached_at) > _DISPLAY_REFRESH_CACHE_TTL_SECONDS
    ]
    for window_ptr in stale_window_ptrs:
        _display_refresh_cache_by_window.pop(window_ptr, None)


def _resolve_display_refresh_hz(window: object | None) -> float | None:
    if is_windows():
        from .windows import resolve_display_refresh_hz_windows

        return resolve_display_refresh_hz_windows(window)
    if is_macos():
        from .macos import resolve_display_refresh_hz_macos

        return resolve_display_refresh_hz_macos(window)
    return None
