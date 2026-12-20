"""Blender modal-cursor lease and platform cursor application."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, TypeGuard, cast

from ....contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ....contracts.platform import is_macos, is_windows
from ....runtime.input.cursor import WebCursorIntent, WebCursorType
from ...environment import load_bpy_module

_SAFE_CURSOR = "DEFAULT"


class _CursorMode(Enum):
    BLENDER = "blender"
    PLATFORM = "platform"


@dataclass(slots=True)
class _CursorLease:
    leased: bool = False
    mode: _CursorMode = _CursorMode.BLENDER
    blender_cursor: str | None = None
    platform_key: tuple[str, str, int] | None = None


_leases: dict[int, _CursorLease] = {}


class _BlenderWindow(Protocol):
    def as_pointer(self) -> int: ...

    def cursor_modal_set(self, cursor: str) -> None: ...

    def cursor_modal_restore(self) -> None: ...

    def cursor_set(self, cursor: str) -> None: ...


_BLENDER_CURSOR_BY_TYPE: dict[WebCursorType, str] = {
    WebCursorType.POINTER: _SAFE_CURSOR,
    WebCursorType.CROSS: "CROSSHAIR",
    WebCursorType.CELL: "CROSSHAIR",
    WebCursorType.HAND: "HAND_POINT",
    WebCursorType.DND_LINK: "HAND_POINT",
    WebCursorType.IBEAM: "TEXT",
    WebCursorType.VERTICALTEXT: "TEXT",
    WebCursorType.WAIT: "WAIT",
    WebCursorType.PROGRESS: "WAIT",
    WebCursorType.EASTRESIZE: "MOVE_X",
    WebCursorType.WESTRESIZE: "MOVE_X",
    WebCursorType.EASTWESTRESIZE: "MOVE_X",
    WebCursorType.COLUMNRESIZE: "MOVE_X",
    WebCursorType.NORTHRESIZE: "MOVE_Y",
    WebCursorType.SOUTHRESIZE: "MOVE_Y",
    WebCursorType.NORTHSOUTHRESIZE: "MOVE_Y",
    WebCursorType.ROWRESIZE: "MOVE_Y",
    WebCursorType.EASTPANNING: "SCROLL_X",
    WebCursorType.WESTPANNING: "SCROLL_X",
    WebCursorType.MIDDLE_PANNING_HORIZONTAL: "SCROLL_X",
    WebCursorType.NORTHPANNING: "SCROLL_Y",
    WebCursorType.SOUTHPANNING: "SCROLL_Y",
    WebCursorType.MIDDLE_PANNING_VERTICAL: "SCROLL_Y",
    WebCursorType.MIDDLEPANNING: "SCROLL_XY",
    WebCursorType.NORTHEASTPANNING: "SCROLL_XY",
    WebCursorType.NORTHWESTPANNING: "SCROLL_XY",
    WebCursorType.SOUTHEASTPANNING: "SCROLL_XY",
    WebCursorType.SOUTHWESTPANNING: "SCROLL_XY",
    WebCursorType.MOVE: "SCROLL_XY",
    WebCursorType.DND_MOVE: "SCROLL_XY",
    WebCursorType.COPY: "COPY",
    WebCursorType.DND_COPY: "COPY",
    WebCursorType.ALIAS: "COPY",
    WebCursorType.NODROP: "STOP",
    WebCursorType.NOTALLOWED: "STOP",
    WebCursorType.DND_NONE: "STOP",
    WebCursorType.NONE: "NONE",
    WebCursorType.ZOOMIN: "ZOOM_IN",
    WebCursorType.ZOOMOUT: "ZOOM_OUT",
    WebCursorType.GRAB: "HAND",
    WebCursorType.GRABBING: "HAND_CLOSED",
}


def acquire_web_cursor(window_pointer: int) -> bool:
    lease = _leases.get(window_pointer)
    if lease is not None and lease.leased:
        return True
    window = _resolve_window(window_pointer)
    if window is None:
        return False
    lease = _leases.setdefault(window_pointer, _CursorLease())
    try:
        window.cursor_modal_set(_SAFE_CURSOR)
    except RECOVERABLE_EXCEPTIONS as exc:
        _report(exc, "failed to acquire Blender Web cursor lease", "acquire")
        return False
    lease.leased = True
    lease.mode = _CursorMode.BLENDER
    lease.blender_cursor = _SAFE_CURSOR
    lease.platform_key = None
    return True


def apply_safe_web_cursor(window_pointer: int) -> bool:
    return _apply_blender_cursor(window_pointer, _SAFE_CURSOR)


def apply_web_window_drag_cursor(window_pointer: int, *, dragging: bool) -> bool:
    return _apply_blender_cursor(
        window_pointer,
        "HAND_CLOSED" if dragging else "HAND",
    )


def apply_web_cursor_intent(
    window_pointer: int,
    intent: WebCursorIntent,
) -> bool:
    cursor_type = intent.cursor_type
    blender_cursor = _BLENDER_CURSOR_BY_TYPE.get(cursor_type)
    if blender_cursor is not None:
        return _apply_blender_cursor(window_pointer, blender_cursor)
    if cursor_type in {
        WebCursorType.NORTHEASTRESIZE,
        WebCursorType.SOUTHWESTRESIZE,
        WebCursorType.NORTHEASTSOUTHWESTRESIZE,
    }:
        return _apply_platform_cursor(window_pointer, kind="resize_nesw")
    if cursor_type in {
        WebCursorType.NORTHWESTRESIZE,
        WebCursorType.SOUTHEASTRESIZE,
        WebCursorType.NORTHWESTSOUTHEASTRESIZE,
    }:
        return _apply_platform_cursor(window_pointer, kind="resize_nwse")
    if cursor_type == WebCursorType.HELP:
        return _apply_platform_cursor(window_pointer, kind="help")
    if cursor_type == WebCursorType.CUSTOM and intent.valid:
        return _apply_platform_cursor(window_pointer, kind="custom", intent=intent)
    return _apply_blender_cursor(window_pointer, _SAFE_CURSOR)


def release_web_cursor(window_pointer: int, *, safe_default: bool) -> None:
    lease = _leases.get(window_pointer)
    if lease is None or not lease.leased:
        return
    window = _resolve_window(window_pointer)
    if lease.mode is _CursorMode.PLATFORM and not _release_platform_cursor():
        return
    _leases.pop(window_pointer, None)
    if window is None:
        return
    try:
        window.cursor_modal_restore()
    except RECOVERABLE_EXCEPTIONS as exc:
        _report(exc, "failed to restore Blender Web cursor lease", "release:modal")
        return
    if safe_default:
        try:
            window.cursor_set("DEFAULT")
        except RECOVERABLE_EXCEPTIONS as exc:
            _report(exc, "failed to apply safe Blender cursor after release", "release:default")


def reset_all_web_cursors(*, safe_default: bool) -> None:
    for window_pointer in tuple(_leases):
        release_web_cursor(window_pointer, safe_default=safe_default)


def _apply_blender_cursor(window_pointer: int, cursor: str) -> bool:
    if not acquire_web_cursor(window_pointer):
        return False
    window = _resolve_window(window_pointer)
    if window is None:
        return False
    lease = _leases[window_pointer]
    if lease.mode is _CursorMode.BLENDER and lease.blender_cursor == cursor:
        return True
    try:
        if lease.mode is _CursorMode.PLATFORM and not _clear_platform_cursor(
            window,
            lease,
            key="blender_switch",
        ):
            return False
        if lease.blender_cursor == cursor:
            return True
        window.cursor_set(cursor)
    except RECOVERABLE_EXCEPTIONS as exc:
        _report(exc, "failed to apply Blender Web cursor", f"blender:{cursor}")
        return False
    lease.mode = _CursorMode.BLENDER
    lease.blender_cursor = cursor
    lease.platform_key = None
    return True


def _apply_platform_cursor(
    window_pointer: int,
    *,
    kind: str,
    intent: WebCursorIntent | None = None,
) -> bool:
    if not acquire_web_cursor(window_pointer):
        return False
    window = _resolve_window(window_pointer)
    if window is None:
        return False
    lease = _leases[window_pointer]
    platform_key = _platform_cursor_key(kind, intent)
    if lease.mode is _CursorMode.PLATFORM and lease.platform_key == platform_key:
        return True
    try:
        if lease.blender_cursor != _SAFE_CURSOR:
            window.cursor_set(_SAFE_CURSOR)
            lease.blender_cursor = _SAFE_CURSOR
        applied = False
        if is_macos():
            from .macos import set_macos_web_cursor

            applied = set_macos_web_cursor(kind=kind, intent=intent)
        elif is_windows():
            from .windows import set_windows_web_cursor

            applied = set_windows_web_cursor(kind=kind, intent=intent)
        if not applied:
            _clear_platform_cursor(window, lease, key=f"platform_rejected:{kind}")
            return False
    except RECOVERABLE_EXCEPTIONS as exc:
        _report(exc, "failed to apply platform Web cursor", f"platform:{kind}")
        _clear_platform_cursor(window, lease, key=f"platform_failed:{kind}")
        return False
    lease.mode = _CursorMode.PLATFORM
    lease.platform_key = platform_key
    return True


def _clear_platform_cursor(
    window: _BlenderWindow,
    lease: _CursorLease,
    *,
    key: str,
) -> bool:
    released = _release_platform_cursor()
    if released:
        lease.mode = _CursorMode.BLENDER
        lease.platform_key = None
    try:
        window.cursor_set(_SAFE_CURSOR)
    except RECOVERABLE_EXCEPTIONS as exc:
        _report(exc, "failed to restore safe Blender cursor", f"{key}:default")
        return False
    if released:
        lease.blender_cursor = _SAFE_CURSOR
    return released


def _platform_cursor_key(
    kind: str,
    intent: WebCursorIntent | None,
) -> tuple[str, str, int]:
    if intent is None:
        return (kind, "", 0)
    return (kind, intent.surface_id, intent.sequence)


def _release_platform_cursor() -> bool:
    try:
        if is_macos():
            from .macos import release_macos_web_cursor

            release_macos_web_cursor()
        elif is_windows():
            from .windows import release_windows_web_cursor

            if not release_windows_web_cursor():
                return False
        return True
    except RECOVERABLE_EXCEPTIONS as exc:
        _report(exc, "failed to release platform Web cursor", "release:platform")
        return False


def _resolve_window(window_pointer: int) -> _BlenderWindow | None:
    if window_pointer <= 0:
        return None
    bpy = load_bpy_module()
    if bpy is None:
        return None
    data = getattr(bpy, "data", None)
    managers = cast(Iterable[object], getattr(data, "window_managers", ()))
    for manager in managers:
        windows = cast(Iterable[object], getattr(manager, "windows", ()))
        for window in windows:
            if _is_blender_window(window) and window.as_pointer() == window_pointer:
                return window
    return None


def _is_blender_window(value: object) -> TypeGuard[_BlenderWindow]:
    return all(
        callable(getattr(value, name, None))
        for name in (
            "as_pointer",
            "cursor_modal_restore",
            "cursor_modal_set",
            "cursor_set",
        )
    )


def _report(exc: BaseException, message: str, key: str) -> None:
    ignore_exception(
        "NexusWebBackend",
        exc,
        message,
        throttle_key=f"NexusWebBackend:web_cursor:{key}",
    )


__all__ = [
    "acquire_web_cursor",
    "apply_safe_web_cursor",
    "apply_web_cursor_intent",
    "apply_web_window_drag_cursor",
    "release_web_cursor",
    "reset_all_web_cursors",
]
