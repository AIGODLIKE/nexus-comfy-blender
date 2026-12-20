"""Resolve native area hits and owned Web destinations using host hit testing."""

from __future__ import annotations

from ...contracts.drag import WebDragTarget
from ..input.pointer.blender_events import WebHostEventAreaPoint
from ..input.pointer.hit import hit_test_web_host_pointer
from ..window.registry import WebWindowRecord


def target_at(point: WebHostEventAreaPoint | None, owner: WebWindowRecord) -> WebDragTarget | None:
    if point is None or point.area_key is None or point.over_blocking_panel:
        return None
    key = point.area_key
    if owner.area_key is None or key.window_pointer != owner.area_key.window_pointer:
        return None
    from ...backend.viewport.area import find_bindable_area_by_key

    area = find_bindable_area_by_key(None, window_pointer=key.window_pointer, area_pointer=key.area_pointer)
    if area is None:
        return None
    hit = hit_test_web_host_pointer(area_key=key, x=point.x, y=point.y)
    own_hit = hit is not None and hit.record.plugin_id == owner.plugin_id and hit.record.client_key == owner.client_key
    return WebDragTarget(
        window_pointer=key.window_pointer,
        area_pointer=key.area_pointer,
        area_type=str(getattr(area, "type", "")),
        x=point.x,
        y=point.y,
        region_pointer=point.region_pointer,
        over_web=hit is not None,
        window_key=hit.record.window_key if own_hit and hit is not None else None,
        web_x=hit.local_x / hit.record.scale_factor if own_hit and hit is not None else None,
        web_y=hit.record.viewport.height - hit.local_y / hit.record.scale_factor
        if own_hit and hit is not None
        else None,
    )
