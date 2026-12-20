"""Shared helpers for Web host window dragging."""

from __future__ import annotations

from ....contracts.availability import WebHelperProcessInfo
from ....contracts.window import WebWindowRect
from ....runtime.input.router import decide_web_pointer_owner
from ...window.registry import WebWindowRecord, WebWindowRegistry
from ...window.titlebar_recovery import recover_record_titlebar_in_current_area
from .runtime import update_visible_geometry
from .types import (
    GeometryUpdate,
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
)


def flush_active_window_drag_geometry(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostPointerPort,
    state: WebHostPointerState,
) -> WebHelperProcessInfo | None:
    owner = state.active_owner
    if owner is None or owner.kind not in {
        PointerSequenceOwnerKind.WINDOW_DRAG,
        PointerSequenceOwnerKind.WINDOW_RESIZE,
    }:
        return None
    if owner.window_key is None or owner.session_id is None:
        return None
    plugin_id, window_key = owner.window_key
    record = registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None or record.session_id != owner.session_id:
        return None
    try:
        return state.surface_geometry_scheduler.flush_record(runtime, record, owner_label="WebHostPointer")
    finally:
        # This is a terminal drag flush. Platform screen projection can be
        # temporarily unavailable, but stale geometry must not survive after
        # the owning pointer transaction has ended.
        state.surface_geometry_scheduler.discard(record)


def helper_result_tuple(result: WebHelperProcessInfo | None) -> tuple[WebHelperProcessInfo, ...]:
    if result is None:
        return ()
    return (result,)


def moved_window_drag_result(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    *,
    registry: WebWindowRegistry,
    runtime: WebHostPointerPort,
    state: WebHostPointerState,
) -> WebHostPointerDispatchResult:
    rect = recover_record_titlebar_in_current_area(
        hit.record,
        rect=_drag_rect_for_event(event, hit=hit, state=state),
        resize_policy=registry.resize_policy(hit.record),
    )
    if rect == hit.record.rect:
        return unchanged_window_drag_result(event_kind=event.kind, hit=hit, state=state)
    geometry = update_visible_geometry(runtime, hit.record, rect=rect)
    if geometry.failed:
        return _failed_window_drag_result(event.kind, hit=hit, state=state)
    session = geometry.session or hit.session
    updated = registry.update_geometry(
        plugin_id=hit.record.plugin_id,
        window_key=hit.record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
        manual_position=(float(session.rect.x), float(session.rect.y)),
    )
    state.surface_geometry_scheduler.mark_dirty(updated)
    return _updated_window_drag_result(event, updated=updated, hit=hit, geometry=geometry, state=state)


def unchanged_window_drag_result(
    *,
    event_kind: WebHostPointerEventKind,
    hit: WebHostPointerHit,
    state: WebHostPointerState,
) -> WebHostPointerDispatchResult:
    decision = decide_web_pointer_owner(hit.session, local_x=hit.local_x, local_y=hit.local_y)
    return WebHostPointerDispatchResult(
        event_kind=event_kind,
        target=WebHostPointerHit(
            record=hit.record,
            session=hit.session,
            local_x=hit.local_x,
            local_y=hit.local_y,
            decision=decision,
        ),
        dragged_record=hit.record,
        captured_session_id=state.captured_session_id,
        hover_session_id=state.hover_session_id,
        focused_session_id=state.focused_session_id,
        dragging_session_id=state.dragging_session_id,
        failed=False,
    )


def _drag_rect_for_event(
    event: WebHostPointerEvent,
    *,
    hit: WebHostPointerHit,
    state: WebHostPointerState,
) -> WebWindowRect:
    delta_x = float(event.x) - state.drag_origin_x
    delta_y = float(event.y) - state.drag_origin_y
    return WebWindowRect(
        x=int(round(state.drag_origin_rect_x + delta_x)),
        y=int(round(state.drag_origin_rect_y + delta_y)),
        width=hit.record.rect.width,
        height=hit.record.rect.height,
    )


def _failed_window_drag_result(
    event_kind: WebHostPointerEventKind,
    *,
    hit: WebHostPointerHit,
    state: WebHostPointerState,
) -> WebHostPointerDispatchResult:
    return WebHostPointerDispatchResult(
        event_kind=event_kind,
        target=hit,
        captured_session_id=state.captured_session_id,
        hover_session_id=state.hover_session_id,
        focused_session_id=state.focused_session_id,
        dragging_session_id=state.dragging_session_id,
        failed=True,
    )


def _updated_window_drag_result(
    event: WebHostPointerEvent,
    *,
    updated: WebWindowRecord,
    hit: WebHostPointerHit,
    geometry: GeometryUpdate,
    state: WebHostPointerState,
) -> WebHostPointerDispatchResult:
    if geometry.session is not None:
        target_session = geometry.session
    else:
        target_session = hit.session
    local_x = float(event.x) - float(updated.rect.x)
    local_y = float(event.y) - float(updated.rect.y)
    decision = decide_web_pointer_owner(target_session, local_x=local_x, local_y=local_y)
    return WebHostPointerDispatchResult(
        event_kind=event.kind,
        target=WebHostPointerHit(
            record=updated,
            session=target_session,
            local_x=local_x,
            local_y=local_y,
            decision=decision,
        ),
        dragged_record=updated,
        geometry_session=geometry.session,
        captured_session_id=state.captured_session_id,
        hover_session_id=state.hover_session_id,
        focused_session_id=state.focused_session_id,
        dragging_session_id=state.dragging_session_id,
        failed=False,
    )


__all__ = [
    "flush_active_window_drag_geometry",
    "helper_result_tuple",
    "moved_window_drag_result",
]
