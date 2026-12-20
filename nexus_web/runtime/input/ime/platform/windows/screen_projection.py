"""Screen projection through observed Blender window bindings on Windows."""

from __future__ import annotations

from collections.abc import Callable

from ....windows_native_window import resolve_windows_native_window
from .platform_api import is_current_process_window
from .positioning import blender_to_screen


def blender_window_screen_projector(
    *,
    window_pointer: int,
    region_x: int,
    region_y: int,
) -> Callable[[float, float], tuple[int, int] | None] | None:
    """Resolve one verified native window for all corners of a surface."""

    hwnd = resolve_windows_native_window(window_pointer=window_pointer, validate=is_current_process_window)
    if hwnd is None:
        return None

    def project(local_x: float, local_y: float) -> tuple[int, int] | None:
        return blender_to_screen(region_x, region_y, local_x, local_y, hwnd=hwnd)

    return project


__all__ = ["blender_window_screen_projector"]
