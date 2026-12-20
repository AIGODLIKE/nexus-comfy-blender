"""Scoped Windows timer-resolution requests for interactive host pumping."""

from __future__ import annotations

import ctypes
from threading import RLock
from typing import Protocol, cast

from ...contracts.platform import is_windows

_INTERACTIVE_PERIOD_MS = 1
_timer_lock = RLock()
_request_count = 0
_active = False


class _WinMM(Protocol):
    def timeBeginPeriod(self, period_ms: int) -> int: ...

    def timeEndPeriod(self, period_ms: int) -> int: ...


def acquire_interactive_timer_resolution() -> bool:
    """Request 1 ms Windows timer resolution for a bounded interaction window."""

    if not is_windows():
        return False
    global _request_count
    global _active
    with _timer_lock:
        if _request_count > 0:
            _request_count += 1
            return _active
        if _winmm().timeBeginPeriod(_INTERACTIVE_PERIOD_MS) != 0:
            return False
        _request_count = 1
        _active = True
        return True


def release_interactive_timer_resolution() -> None:
    """Release one scoped Windows timer-resolution request."""

    if not is_windows():
        return
    global _request_count
    global _active
    with _timer_lock:
        if _request_count <= 0:
            return
        _request_count -= 1
        if _request_count > 0:
            return
        if _active:
            _winmm().timeEndPeriod(_INTERACTIVE_PERIOD_MS)
        _active = False


def _winmm() -> _WinMM:
    win_dll_factory = getattr(ctypes, "WinDLL", None)
    if not callable(win_dll_factory):
        raise OSError("WinDLL is unavailable outside Windows")
    return cast(_WinMM, win_dll_factory("winmm", use_last_error=True))


__all__ = [
    "acquire_interactive_timer_resolution",
    "release_interactive_timer_resolution",
]
