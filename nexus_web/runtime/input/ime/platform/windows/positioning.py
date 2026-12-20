from __future__ import annotations

import math
from ctypes import byref
from dataclasses import dataclass

from .._type_aliases import PointerCoercible
from ..protocols import IMECompositionRect
from .platform_api import IS_WINDOWS, POINT, RECT, get_user32

WINDOWS_IME_CANDIDATE_OFFSET_X = 10
WINDOWS_IME_CANDIDATE_OFFSET_Y = 0


@dataclass(frozen=True, slots=True)
class WindowsIMEClientRect:
    anchor_x: int
    anchor_y: int
    anchor_right: int
    anchor_bottom: int
    left: int
    top: int
    right: int
    bottom: int


@dataclass(frozen=True, slots=True)
class WindowsIMEScreenRect:
    left: int
    top: int
    right: int
    bottom: int


@dataclass(frozen=True, slots=True)
class WindowsIMEGeometrySnapshot:
    client_rect: WindowsIMEClientRect
    screen_rect: WindowsIMEScreenRect
    surface_screen_rect: WindowsIMEScreenRect | None = None


@dataclass(frozen=True, slots=True)
class _ProjectedRectBounds:
    left: int
    top: int
    right: int
    bottom: int


def _coerce_hwnd(hwnd: PointerCoercible | None) -> int | None:
    if hwnd is None:
        return None
    value = getattr(hwnd, "value", hwnd)
    if value is None:
        return None
    if isinstance(value, int):
        return value if value != 0 else None
    try:
        coerced = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return coerced if coerced != 0 else None


def get_candidate_position_offset() -> tuple[int, int]:
    return (WINDOWS_IME_CANDIDATE_OFFSET_X, WINDOWS_IME_CANDIDATE_OFFSET_Y)


def try_blender_to_client(
    region_x: int,
    region_y: int,
    local_x: float,
    local_y: float,
    *,
    hwnd: PointerCoercible | None,
    offset: tuple[float, float] = (0.0, 0.0),
) -> tuple[int, int] | None:
    if not IS_WINDOWS:
        return None
    user32 = get_user32()
    hwnd_value = _coerce_hwnd(hwnd)
    if user32 is None or hwnd_value is None:
        return None
    client_rect = RECT()
    if not bool(user32.GetClientRect(hwnd_value, byref(client_rect))):
        return None
    client_h = client_rect.bottom
    client_x = region_x + math.floor(local_x + offset[0])
    client_y = client_h - region_y - math.floor(local_y + offset[1])
    return (client_x, client_y)


def try_blender_to_screen(
    region_x: int,
    region_y: int,
    local_x: float,
    local_y: float,
    *,
    hwnd: PointerCoercible | None,
    offset: tuple[float, float] = (0.0, 0.0),
) -> tuple[int, int] | None:
    if not IS_WINDOWS:
        return None
    user32 = get_user32()
    hwnd_value = _coerce_hwnd(hwnd)
    if user32 is None or hwnd_value is None:
        return None
    client_point = try_blender_to_client(
        region_x,
        region_y,
        local_x,
        local_y,
        hwnd=hwnd,
        offset=offset,
    )
    if client_point is None:
        return None
    client_x, client_y = client_point
    pt = POINT(client_x, client_y)
    if not bool(user32.ClientToScreen(hwnd_value, byref(pt))):
        return None
    return (pt.x, pt.y)


def blender_to_screen(
    region_x: int,
    region_y: int,
    local_x: float,
    local_y: float,
    *,
    hwnd: PointerCoercible | None,
    offset: tuple[float, float] = (0.0, 0.0),
) -> tuple[int, int] | None:
    return try_blender_to_screen(
        region_x,
        region_y,
        local_x,
        local_y,
        hwnd=hwnd,
        offset=offset,
    )


def _resolve_projected_rect_bounds(
    rect: IMECompositionRect,
    *,
    hwnd: PointerCoercible | None,
    use_screen_coordinates: bool,
) -> _ProjectedRectBounds | None:
    project = try_blender_to_screen if use_screen_coordinates else try_blender_to_client
    left_bottom = project(rect.region_x, rect.region_y, rect.x, rect.y, hwnd=hwnd)
    left_top = project(rect.region_x, rect.region_y, rect.x, rect.y + rect.height, hwnd=hwnd)
    right_bottom = project(rect.region_x, rect.region_y, rect.x + rect.width, rect.y, hwnd=hwnd)
    if left_bottom is None or left_top is None or right_bottom is None:
        return None
    left_bottom_x, left_bottom_y = left_bottom
    _, left_top_y = left_top
    right_bottom_x, _ = right_bottom

    left = min(left_bottom_x, right_bottom_x)
    right = max(left_bottom_x, right_bottom_x)
    if right <= left:
        right = left + 1

    top = min(left_top_y, left_bottom_y)
    bottom = max(left_top_y, left_bottom_y)
    if bottom <= top:
        bottom = top + 1

    return _ProjectedRectBounds(
        left=left,
        top=top,
        right=right,
        bottom=bottom,
    )


def resolve_client_rect(
    rect: IMECompositionRect,
    *,
    hwnd: PointerCoercible | None,
) -> WindowsIMEClientRect | None:
    bounds = _resolve_projected_rect_bounds(rect, hwnd=hwnd, use_screen_coordinates=False)
    if bounds is None:
        return None
    return WindowsIMEClientRect(
        anchor_x=bounds.left,
        anchor_y=bounds.top,
        anchor_right=bounds.right,
        anchor_bottom=bounds.bottom,
        left=bounds.left,
        top=bounds.top,
        right=bounds.right,
        bottom=bounds.bottom,
    )


def resolve_screen_rect(
    rect: IMECompositionRect,
    *,
    hwnd: PointerCoercible | None,
) -> WindowsIMEScreenRect | None:
    bounds = _resolve_projected_rect_bounds(rect, hwnd=hwnd, use_screen_coordinates=True)
    if bounds is None:
        return None
    return WindowsIMEScreenRect(
        left=bounds.left,
        top=bounds.top,
        right=bounds.right,
        bottom=bounds.bottom,
    )


def _resolve_surface_projected_rect_bounds(
    rect: IMECompositionRect,
    *,
    hwnd: PointerCoercible | None,
    use_screen_coordinates: bool,
) -> _ProjectedRectBounds | None:
    if rect.surface_x is None or rect.surface_y is None or rect.surface_width is None or rect.surface_height is None:
        return None
    surface_rect = IMECompositionRect(
        region_x=rect.region_x,
        region_y=rect.region_y,
        x=rect.surface_x,
        y=rect.surface_y,
        width=rect.surface_width,
        height=rect.surface_height,
    )
    return _resolve_projected_rect_bounds(
        surface_rect,
        hwnd=hwnd,
        use_screen_coordinates=use_screen_coordinates,
    )


def resolve_surface_screen_rect(
    rect: IMECompositionRect,
    *,
    hwnd: PointerCoercible | None,
) -> WindowsIMEScreenRect | None:
    bounds = _resolve_surface_projected_rect_bounds(rect, hwnd=hwnd, use_screen_coordinates=True)
    if bounds is None:
        return None
    return WindowsIMEScreenRect(
        left=bounds.left,
        top=bounds.top,
        right=bounds.right,
        bottom=bounds.bottom,
    )


def resolve_geometry_snapshot(
    rect: IMECompositionRect,
    *,
    hwnd: PointerCoercible | None,
) -> WindowsIMEGeometrySnapshot | None:
    client_rect = resolve_client_rect(rect, hwnd=hwnd)
    screen_rect = resolve_screen_rect(rect, hwnd=hwnd)
    if client_rect is None or screen_rect is None:
        return None
    return WindowsIMEGeometrySnapshot(
        client_rect=client_rect,
        screen_rect=screen_rect,
        surface_screen_rect=resolve_surface_screen_rect(rect, hwnd=hwnd),
    )


__all__ = [
    "WindowsIMEClientRect",
    "WindowsIMEGeometrySnapshot",
    "WindowsIMEScreenRect",
    "WINDOWS_IME_CANDIDATE_OFFSET_X",
    "WINDOWS_IME_CANDIDATE_OFFSET_Y",
    "blender_to_screen",
    "get_candidate_position_offset",
    "resolve_client_rect",
    "resolve_geometry_snapshot",
    "resolve_screen_rect",
    "resolve_surface_screen_rect",
    "try_blender_to_client",
    "try_blender_to_screen",
]
