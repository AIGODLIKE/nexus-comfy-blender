"""Host-side Web surface screen geometry helpers."""

from __future__ import annotations

from collections.abc import Callable

from ....contracts.platform import is_macos, is_windows
from ....contracts.types import WebSurfaceScreenGeometry
from ..registry import WebWindowRecord

_PointProjector = Callable[[float, float], tuple[int, int] | None]


def observed_helper_surface_geometry_for_record(record: WebWindowRecord) -> WebSurfaceScreenGeometry | None:
    """Project background records only through an already observed native window."""

    if is_macos():
        from ....runtime.input.ime.platform.macos.native_window_registry import resolve_native_view

        if record.area_key is None or resolve_native_view(record.area_key.window_pointer) is None:
            return None
    return helper_surface_geometry_for_record(record)


def helper_surface_geometry_for_record(record: WebWindowRecord) -> WebSurfaceScreenGeometry | None:
    """Return helper OSR screen geometry for a host record when platform facts are available."""

    area_key = record.area_key
    if area_key is None:
        return None
    from ....backend import current_window_region_rect_for_area

    region = current_window_region_rect_for_area(
        window_pointer=area_key.window_pointer,
        area_pointer=area_key.area_pointer,
    )
    if region is None:
        return None
    projector = _screen_projector(record, region_x=region.x, region_y=region.y)
    if projector is None:
        return None

    surface_left = float(record.rect.x)
    surface_bottom = float(record.rect.y)
    surface_right = surface_left + float(record.rect.width)
    surface_top = surface_bottom + float(record.rect.height)
    top_left = projector(surface_left, surface_top)
    bottom_right = projector(surface_right, surface_bottom)
    if top_left is None or bottom_right is None:
        return None

    left = min(top_left[0], bottom_right[0])
    top = min(top_left[1], bottom_right[1])
    right = max(top_left[0], bottom_right[0])
    bottom = max(top_left[1], bottom_right[1])
    if right <= left or bottom <= top:
        return None

    return WebSurfaceScreenGeometry(
        geometry_sequence=1,
        screen_left_px=left,
        screen_top_px=top,
        screen_right_px=right,
        screen_bottom_px=bottom,
        view_width_dip=max(1, int(record.viewport.width)),
        view_height_dip=max(1, int(record.viewport.height)),
        scale_factor=record.scale_factor,
    )


def _screen_projector(record: WebWindowRecord, *, region_x: int, region_y: int) -> _PointProjector | None:
    if is_windows():
        return _windows_screen_projector(record, region_x=region_x, region_y=region_y)
    if is_macos():
        return _macos_screen_projector(record, region_x=region_x, region_y=region_y)
    return None


def _windows_screen_projector(
    record: WebWindowRecord,
    *,
    region_x: int,
    region_y: int,
) -> _PointProjector | None:
    area_key = record.area_key
    if area_key is None:
        return None
    from ....runtime.input.ime.platform.windows.screen_projection import blender_window_screen_projector

    return blender_window_screen_projector(
        window_pointer=area_key.window_pointer,
        region_x=region_x,
        region_y=region_y,
    )


def _macos_screen_projector(
    record: WebWindowRecord,
    *,
    region_x: int,
    region_y: int,
) -> _PointProjector | None:
    area_key = record.area_key
    if area_key is None:
        return None
    from ....runtime.input.ime.platform.macos.native_window_registry import resolve_native_window
    from ....runtime.input.ime.platform.macos.positioning import (
        blender_to_cocoa,
        primary_screen_top,
    )

    ns_window_ptr = resolve_native_window(area_key.window_pointer)
    if ns_window_ptr is None:
        return None
    screen_top = primary_screen_top()
    if screen_top is None:
        return None
    scale_factor = max(0.0001, float(record.scale_factor))

    def project(local_x: float, local_y: float) -> tuple[int, int] | None:
        screen_point = blender_to_cocoa(
            region_x,
            region_y,
            local_x,
            local_y,
            ns_window_ptr=ns_window_ptr,
        )
        if screen_point is None:
            return None
        screen_x, cocoa_y = screen_point
        top_left_y = screen_top - float(cocoa_y)
        return (
            int(round(float(screen_x) * scale_factor)),
            int(round(top_left_y * scale_factor)),
        )

    return project


__all__ = ["helper_surface_geometry_for_record", "observed_helper_surface_geometry_for_record"]
