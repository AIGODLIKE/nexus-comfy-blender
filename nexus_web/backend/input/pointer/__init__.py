"""Platform-neutral Blender pointer adapters."""

from __future__ import annotations

from ....contracts.platform import is_macos, is_windows
from .cursor import (
    acquire_web_cursor,
    apply_safe_web_cursor,
    apply_web_cursor_intent,
    apply_web_window_drag_cursor,
    release_web_cursor,
    reset_all_web_cursors,
)


def current_window_cursor_point(
    context: object | None = None,
    *,
    allow_inactive_hovered: bool = False,
) -> tuple[float, float] | None:
    if is_macos():
        if context is None:
            return None
        from .macos import current_macos_window_cursor_point

        return current_macos_window_cursor_point(context)
    if is_windows():
        from .windows import current_window_cursor_point as current_windows_cursor_point

        return current_windows_cursor_point(context, allow_inactive_hovered=allow_inactive_hovered)
    return None


def current_pressed_pointer_buttons(context: object) -> int | None:
    if is_macos():
        from .macos import current_macos_pressed_pointer_buttons

        return current_macos_pressed_pointer_buttons(context)
    if is_windows():
        from .windows import current_windows_pressed_pointer_buttons

        return current_windows_pressed_pointer_buttons(context)
    return None


def prepare_native_window_context(context: object) -> int | None:
    if not is_windows():
        return None
    from .windows import prepare_windows_native_window_context

    return prepare_windows_native_window_context(context)


def clear_native_window_context(context: object) -> None:
    if not is_windows():
        return
    from .windows import clear_windows_native_window_context

    clear_windows_native_window_context(context)


def clear_all_native_window_contexts() -> None:
    if not is_windows():
        return
    from .windows import clear_all_windows_native_window_contexts

    clear_all_windows_native_window_contexts()


__all__ = [
    "acquire_web_cursor",
    "apply_safe_web_cursor",
    "apply_web_cursor_intent",
    "apply_web_window_drag_cursor",
    "clear_all_native_window_contexts",
    "clear_native_window_context",
    "current_pressed_pointer_buttons",
    "current_window_cursor_point",
    "prepare_native_window_context",
    "release_web_cursor",
    "reset_all_web_cursors",
]
