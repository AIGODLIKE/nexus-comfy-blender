"""Windows display refresh-rate and DPI-scale probing."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes

from ....contracts.dynlib import load_windll
from ....contracts.errors import ignore_exception
from .common import coerce_window_rect, highest_normalized_display_refresh_hz, normalize_display_refresh_hz

_DYLIB_DOMAIN = "web.backend"
_DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x00000001
_ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
_MAX_DISPLAY_DEVICES = 32
# 0 == MDT_EFFECTIVE_DPI: the DPI Windows actually scales UI by (per-monitor).
_MDT_EFFECTIVE_DPI = 0
# 88 == LOGPIXELSX in wingdi.h; primary-display fallback for the DPI query.
_LOGPIXELSX = 88
_BASE_DPI = 96.0


# Windows DevMode/MonitorInfo are a stable ABI, so these ctypes structures are
# defined once at import time rather than rebuilt on every refresh query. The
# module imports cleanly on non-Windows hosts; the structures are only ever
# instantiated from the Windows query path.
class _MonitorInfoExW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", ctypes.c_wchar * 32),
    ]


class _DisplayDeviceW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", ctypes.c_wchar * 32),
        ("DeviceString", ctypes.c_wchar * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", ctypes.c_wchar * 128),
        ("DeviceKey", ctypes.c_wchar * 128),
    ]


class _PointL(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _DevModeUnion1(ctypes.Structure):
    _fields_ = [
        ("dmOrientation", ctypes.c_short),
        ("dmPaperSize", ctypes.c_short),
        ("dmPaperLength", ctypes.c_short),
        ("dmPaperWidth", ctypes.c_short),
        ("dmScale", ctypes.c_short),
        ("dmCopies", ctypes.c_short),
        ("dmDefaultSource", ctypes.c_short),
        ("dmPrintQuality", ctypes.c_short),
    ]


class _DevModeUnion2(ctypes.Structure):
    _fields_ = [
        ("dmPosition", _PointL),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
    ]


class _DevModeUnion(ctypes.Union):
    _anonymous_ = ("print_fields", "display_fields")
    _fields_ = [("print_fields", _DevModeUnion1), ("display_fields", _DevModeUnion2)]


class _DevModeW(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("u", _DevModeUnion),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


class _PrimaryDisplayFallback(Exception):
    """Internal signal: a per-window query step failed, fall back to primary."""


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(
        category,
        exc,
        message,
        throttle_key="NexusWebBackend:dylib:fallback",
    )


def _load_windll(name: str, *, tag: str) -> ctypes.CDLL | None:
    return load_windll(name, required=False, tag=tag, domain=_DYLIB_DOMAIN, on_ignored=_on_dylib_ignored)


def resolve_display_refresh_hz_windows(window: object | None) -> float | None:
    rect = None if window is None else coerce_window_rect(window)
    if rect is None:
        return _resolve_primary_display_refresh_hz_windows()
    try:
        return _query_window_display_refresh_hz_windows(rect)
    except _PrimaryDisplayFallback:
        return _resolve_primary_display_refresh_hz_windows()
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query display refresh rate on Windows",
            throttle_key="NexusWebBackend:display_refresh_windows",
        )
        return _resolve_primary_display_refresh_hz_windows()


def resolve_highest_display_refresh_hz_windows() -> float | None:
    try:
        user32 = _load_windll("user32", tag="backend.refresh.windows.all")
        if user32 is None:
            return None
        _configure_display_device_symbols(user32)
        refresh_rates: list[float] = []
        for device_index in range(_MAX_DISPLAY_DEVICES):
            display = _DisplayDeviceW()
            display.cb = ctypes.sizeof(_DisplayDeviceW)
            if not user32.EnumDisplayDevicesW(None, device_index, ctypes.byref(display), 0):
                break
            if not int(display.StateFlags) & _DISPLAY_DEVICE_ATTACHED_TO_DESKTOP:
                continue
            refresh_hz = _query_display_device_refresh_hz_windows(user32, display.DeviceName)
            if refresh_hz is not None:
                refresh_rates.append(refresh_hz)
        return highest_normalized_display_refresh_hz(refresh_rates)
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query highest display refresh rate on Windows",
            throttle_key="NexusWebBackend:display_refresh_windows_all",
        )
        return None
    except (TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query highest display refresh rate on Windows",
            throttle_key="NexusWebBackend:display_refresh_windows_all",
        )
        return None


def _resolve_primary_display_refresh_hz_windows() -> float | None:
    try:
        user32 = _load_windll("user32", tag="backend.refresh.windows.primary")
        if user32 is None:
            return None
        gdi32 = _load_windll("gdi32", tag="backend.refresh.windows.primary.gdi32")
        if gdi32 is None:
            return None
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.GetDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        screen_dc = user32.GetDC(None)
        if not screen_dc:
            return None
        try:
            # 116 == VREFRESH in wingdi.h
            return normalize_display_refresh_hz(gdi32.GetDeviceCaps(screen_dc, 116))
        finally:
            user32.ReleaseDC(None, screen_dc)
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query primary display refresh rate on Windows",
            throttle_key="NexusWebBackend:display_refresh_windows_primary",
        )
        return None
    except (TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query primary display refresh rate on Windows",
            throttle_key="NexusWebBackend:display_refresh_windows_primary",
        )
        return None


def _query_window_display_refresh_hz_windows(rect: tuple[int, int, int, int]) -> float | None:
    """Query the per-window monitor refresh rate, or raise to request fallback."""

    user32 = _load_windll("user32", tag="backend.refresh.windows")
    if user32 is None:
        raise _PrimaryDisplayFallback()

    window_rect = _wintypes_rect(rect)
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    user32.MonitorFromRect.restype = ctypes.c_void_p
    _configure_monitor_symbols(user32)

    # 2 == MONITOR_DEFAULTTONEAREST -- fall back to nearest monitor rather than NULL
    monitor = user32.MonitorFromRect(ctypes.byref(window_rect), 2)
    if not monitor:
        raise _PrimaryDisplayFallback()

    monitor_info = _MonitorInfoExW()
    monitor_info.cbSize = ctypes.sizeof(_MonitorInfoExW)
    if not user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
        raise _PrimaryDisplayFallback()

    refresh_hz = _query_display_device_refresh_hz_windows(user32, monitor_info.szDevice)
    if refresh_hz is None:
        raise _PrimaryDisplayFallback()
    return refresh_hz


def _configure_monitor_symbols(user32: ctypes.CDLL) -> None:
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfoExW)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    _configure_display_settings_symbols(user32)


def _configure_display_device_symbols(user32: ctypes.CDLL) -> None:
    user32.EnumDisplayDevicesW.argtypes = [
        ctypes.c_wchar_p,
        wintypes.DWORD,
        ctypes.POINTER(_DisplayDeviceW),
        wintypes.DWORD,
    ]
    user32.EnumDisplayDevicesW.restype = wintypes.BOOL
    _configure_display_settings_symbols(user32)


def _configure_display_settings_symbols(user32: ctypes.CDLL) -> None:
    user32.EnumDisplaySettingsW.argtypes = [ctypes.c_wchar_p, wintypes.DWORD, ctypes.POINTER(_DevModeW)]
    user32.EnumDisplaySettingsW.restype = wintypes.BOOL


def _query_display_device_refresh_hz_windows(user32: ctypes.CDLL, device_name: str) -> float | None:
    dev_mode = _DevModeW()
    dev_mode.dmSize = ctypes.sizeof(_DevModeW)
    if not user32.EnumDisplaySettingsW(device_name, _ENUM_CURRENT_SETTINGS, ctypes.byref(dev_mode)):
        return None
    return normalize_display_refresh_hz(dev_mode.dmDisplayFrequency)


def resolve_display_scale_windows(window: object | None) -> float | None:
    """Return the DPI scale (effective DPI / 96) of the window's monitor."""

    rect = None if window is None else coerce_window_rect(window)
    if rect is None:
        return _resolve_primary_display_scale_windows()
    try:
        return _query_window_display_scale_windows(rect)
    except _PrimaryDisplayFallback:
        return _resolve_primary_display_scale_windows()
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query display DPI scale on Windows",
            throttle_key="NexusWebBackend:display_scale_windows",
        )
        return _resolve_primary_display_scale_windows()


def _query_window_display_scale_windows(rect: tuple[int, int, int, int]) -> float:
    """Query the per-monitor effective DPI scale, or raise to request fallback."""

    user32 = _load_windll("user32", tag="backend.scale.windows")
    if user32 is None:
        raise _PrimaryDisplayFallback()
    # shcore ships with Windows 8.1+; on older systems the per-monitor API is
    # absent and the primary-display DPI is the best available truth.
    shcore = _load_windll("shcore", tag="backend.scale.windows.shcore")
    if shcore is None:
        raise _PrimaryDisplayFallback()

    window_rect = _wintypes_rect(rect)
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    user32.MonitorFromRect.restype = ctypes.c_void_p
    # 2 == MONITOR_DEFAULTTONEAREST -- fall back to nearest monitor rather than NULL
    monitor = user32.MonitorFromRect(ctypes.byref(window_rect), 2)
    if not monitor:
        raise _PrimaryDisplayFallback()

    shcore.GetDpiForMonitor.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(ctypes.c_uint),
    ]
    shcore.GetDpiForMonitor.restype = ctypes.c_long
    dpi_x = ctypes.c_uint(0)
    dpi_y = ctypes.c_uint(0)
    result = shcore.GetDpiForMonitor(monitor, _MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
    if result != 0 or int(dpi_x.value) <= 0:
        raise _PrimaryDisplayFallback()
    return float(dpi_x.value) / _BASE_DPI


def _wintypes_rect(rect: tuple[int, int, int, int]) -> wintypes.RECT:
    left, top, width, height = rect
    return wintypes.RECT(left=left, top=top, right=left + width, bottom=top + height)


def _resolve_primary_display_scale_windows() -> float | None:
    try:
        user32 = _load_windll("user32", tag="backend.scale.windows.primary")
        if user32 is None:
            return None
        gdi32 = _load_windll("gdi32", tag="backend.scale.windows.primary.gdi32")
        if gdi32 is None:
            return None
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.GetDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        screen_dc = user32.GetDC(None)
        if not screen_dc:
            return None
        try:
            dpi = int(gdi32.GetDeviceCaps(screen_dc, _LOGPIXELSX))
        finally:
            user32.ReleaseDC(None, screen_dc)
        if dpi <= 0:
            return None
        return float(dpi) / _BASE_DPI
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query primary display DPI scale on Windows",
            throttle_key="NexusWebBackend:display_scale_windows_primary",
        )
        return None


__all__ = [
    "resolve_display_refresh_hz_windows",
    "resolve_display_scale_windows",
    "resolve_highest_display_refresh_hz_windows",
]
