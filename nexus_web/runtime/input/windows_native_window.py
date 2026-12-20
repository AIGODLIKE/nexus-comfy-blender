"""Process-local Blender window to Win32 HWND bindings."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from ...sharing.owner_state import get_or_create_owned_state

_STATE_NAMESPACE = "nexus_web.runtime.input.windows_native_window"


def _native_windows() -> dict[int, int]:
    return cast(
        dict[int, int],
        get_or_create_owned_state(
            namespace=_STATE_NAMESPACE,
            name="bindings",
            state_kind="runtime.input.windows_native_window.bindings",
            state_abi=1,
            factory=dict,
        ),
    )


def remember_windows_native_window(*, window_pointer: int, hwnd: int) -> None:
    """Bind one live Blender window pointer to its top-level Win32 window."""

    if window_pointer <= 0 or hwnd <= 0:
        return
    _native_windows()[int(window_pointer)] = int(hwnd)


def resolve_windows_native_window(
    *,
    window_pointer: int,
    validate: Callable[[int], bool],
) -> int | None:
    """Return one still-valid HWND and discard stale bindings."""

    if window_pointer <= 0:
        return None
    bindings = _native_windows()
    hwnd = bindings.get(int(window_pointer))
    if hwnd is None:
        return None
    if validate(hwnd):
        return hwnd
    bindings.pop(int(window_pointer), None)
    return None


def forget_windows_native_window(*, window_pointer: int) -> None:
    """Forget one Blender window binding."""

    if window_pointer > 0:
        _native_windows().pop(int(window_pointer), None)


def clear_windows_native_windows() -> None:
    """Forget every process-local Blender window binding."""

    _native_windows().clear()


__all__ = [
    "clear_windows_native_windows",
    "forget_windows_native_window",
    "remember_windows_native_window",
    "resolve_windows_native_window",
]
