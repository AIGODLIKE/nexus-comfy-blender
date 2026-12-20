"""Shared Win32 window identity rules for input integrations."""

from __future__ import annotations

from collections.abc import Callable
from ctypes import byref, wintypes
from typing import Protocol, cast


class _User32Api(Protocol):
    GetForegroundWindow: Callable[[], object | int | None]
    GetWindowThreadProcessId: Callable[[int, object], int]
    IsWindow: Callable[[int], bool]


class _Kernel32Api(Protocol):
    GetCurrentProcessId: Callable[[], int]


def coerce_hwnd(value: object | int | None) -> int | None:
    """Return one positive integer HWND from a ctypes or integer value."""

    raw = getattr(value, "value", value)
    if raw is None or not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
        return None
    return raw


def is_current_process_window(
    hwnd: int,
    *,
    user32: object | None,
    kernel32: object | None,
) -> bool:
    """Return whether ``hwnd`` is a live window owned by this process."""

    if user32 is None or kernel32 is None or hwnd <= 0:
        return False
    user32_api = cast(_User32Api, user32)
    kernel32_api = cast(_Kernel32Api, kernel32)
    if not bool(user32_api.IsWindow(hwnd)):
        return False
    pid = wintypes.DWORD()
    thread_id = int(user32_api.GetWindowThreadProcessId(hwnd, byref(pid)))
    if thread_id <= 0:
        return False
    return int(pid.value) == int(kernel32_api.GetCurrentProcessId())


def resolve_current_process_foreground_hwnd(
    *,
    load_user32: Callable[[], object | None],
    load_kernel32: Callable[[], object | None],
) -> int | None:
    """Return the foreground HWND when it belongs to this process."""

    user32 = load_user32()
    if user32 is None:
        return None
    user32_api = cast(_User32Api, user32)
    hwnd = coerce_hwnd(user32_api.GetForegroundWindow())
    if hwnd is None:
        return None
    kernel32 = load_kernel32()
    if not is_current_process_window(hwnd, user32=user32, kernel32=kernel32):
        return None
    return hwnd


__all__ = [
    "coerce_hwnd",
    "is_current_process_window",
    "resolve_current_process_foreground_hwnd",
]
