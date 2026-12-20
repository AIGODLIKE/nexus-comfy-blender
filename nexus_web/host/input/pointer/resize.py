"""Host-owned edge hit-testing and viewport resizing within pointer capture."""

from __future__ import annotations

import math

from ....contracts.errors import WebSessionError, ignore_exception
from ....contracts.platform import is_windows
from ....contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ....contracts.window import WebViewportSize, WebWindowRect, WebWindowSize
from ....runtime.geometry import expected_web_window_pixel_size, web_window_pixel_dimension
from ....runtime.input.protocol import WEB_POINTER_BUTTON_LEFT
from ....runtime.input.router import web_window_local_to_pointer_coordinates
from ...window.registry import WebWindowRecord, WebWindowRegistry
from ...window.titlebar_recovery import (
    RESIZE_CORNER_BAND,
    record_recovery_container,
    record_recovery_padding,
    resize_area_bounds,
)
from .transactions import quarantine_pointer_sequence
from .types import (
    PointerDragPhase,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
    WindowResizeOrigin,
)


def resize_direction_at(
    registry: WebWindowRegistry,
    record: WebWindowRecord,
    session: WebSessionInfo,
    *,
    local_x: float,
    local_y: float,
) -> tuple[int, int]:
    policy = registry.resize_policy(record)
    if policy is None or not policy.resizable:
        return (0, 0)
    point = web_window_local_to_pointer_coordinates(session, local_x, local_y).css
    popup = session.popup_rect
    if (
        popup is not None
        and popup.x <= point.x <= popup.x + popup.width
        and popup.y <= point.y <= popup.y + popup.height
    ):
        return (0, 0)
    minimum = policy.minimum or (1, 1)
    maximum = policy.maximum or (4096, 4096)
    scale = record.scale_factor
    x = _nearest_edge(local_x, record.rect.width, min(RESIZE_CORNER_BAND * scale, record.rect.width / 2.0))
    y = _nearest_edge(local_y, record.rect.height, min(RESIZE_CORNER_BAND * scale, record.rect.height / 2.0))
    if not (x and y):
        x = _nearest_edge(local_x, record.rect.width, min(6.0 * scale, record.rect.width / 2.0))
        y = _nearest_edge(local_y, record.rect.height, min(6.0 * scale, record.rect.height / 2.0))
    return (0 if minimum[0] == maximum[0] else x, 0 if minimum[1] == maximum[1] else y)


def _nearest_edge(point: float, extent: int, band: float) -> int:
    if not 0.0 <= point <= extent:
        return 0
    if min(point, extent - point) > band:
        return 0
    return -1 if point <= extent - point else 1


def _window_offset(event: WebHostPointerEvent) -> tuple[float, float] | None:
    if event.window_x is None or event.window_y is None:
        return None
    return (event.window_x - event.x, event.window_y - event.y)


def arm_window_resize(
    state: WebHostPointerState,
    *,
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    button: int,
) -> None:
    if button != WEB_POINTER_BUTTON_LEFT:
        quarantine_pointer_sequence(state)
        return
    state.resize_origin = WindowResizeOrigin(
        direction=hit.resize_direction,
        x=event.x if event.owner_x is None else event.owner_x,
        y=event.y if event.owner_y is None else event.owner_y,
        rect=hit.record.rect,
        viewport=hit.record.viewport,
        scale_factor=hit.record.scale_factor,
        window_offset=_window_offset(event),
    )
    state.drag_phase = PointerDragPhase.DRAGGING


def resized_geometry(
    origin: WindowResizeOrigin,
    *,
    x: float,
    y: float,
    minimum: tuple[int, int],
    maximum: tuple[int, int],
) -> tuple[WebWindowRect, WebViewportSize]:
    dx, dy = origin.direction
    width = (
        origin.viewport.width
        if not dx
        else min(maximum[0], max(minimum[0], round(origin.viewport.width + dx * (x - origin.x) / origin.scale_factor)))
    )
    height = (
        origin.viewport.height
        if not dy
        else min(maximum[1], max(minimum[1], round(origin.viewport.height + dy * (y - origin.y) / origin.scale_factor)))
    )
    viewport = WebViewportSize(width=width, height=height)
    pixels = expected_web_window_pixel_size(viewport, origin.scale_factor)
    rect = WebWindowRect(
        x=origin.rect.x + origin.rect.width - pixels.width if dx < 0 else origin.rect.x,
        y=origin.rect.y + origin.rect.height - pixels.height if dy < 0 else origin.rect.y,
        width=pixels.width,
        height=pixels.height,
    )
    return rect, viewport


def moved_window_resize_result(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    *,
    registry: WebWindowRegistry,
    runtime: WebHostPointerPort,
    state: WebHostPointerState,
) -> WebHostPointerDispatchResult:
    origin = state.resize_origin
    policy = registry.resize_policy(hit.record)
    if origin is None or policy is None:
        quarantine_pointer_sequence(state)
        return WebHostPointerDispatchResult(event_kind=event.kind)
    offset = _window_offset(event)
    if _reference_changed(origin, hit.record, offset):
        state.resize_origin = WindowResizeOrigin(
            direction=origin.direction,
            x=event.x,
            y=event.y,
            rect=hit.record.rect,
            viewport=hit.record.viewport,
            scale_factor=hit.record.scale_factor,
            window_offset=offset,
        )
        return WebHostPointerDispatchResult(event_kind=event.kind, target=hit)
    rect, viewport = _constrained_geometry(origin, event, hit.record, policy)
    unchanged = rect == hit.record.rect and viewport == hit.record.viewport
    if unchanged and not is_windows():
        return WebHostPointerDispatchResult(event_kind=event.kind, target=hit, dragged_record=hit.record)
    if not unchanged:
        registry.begin_resize_layout(hit.record, hit.session)
    try:
        session = runtime.resize_visible_session_geometry(
            hit.session.session_id,
            rect=rect,
            css_viewport_size=viewport,
            pixel_size=expected_web_window_pixel_size(viewport, origin.scale_factor),
            scale_factor=origin.scale_factor,
            resize_direction=origin.direction,
        )
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostPointer",
            exc,
            "failed to resize Web window",
            throttle_key=f"WebHostPointer:resize:{hit.session.session_id}",
        )
        quarantine_pointer_sequence(state)
        return WebHostPointerDispatchResult(event_kind=event.kind, failed=True)
    if session.status in _INACTIVE_SESSION_STATUSES:
        quarantine_pointer_sequence(state)
        return WebHostPointerDispatchResult(event_kind=event.kind, failed=True)
    if session.rect == hit.record.rect and session.css_viewport_size == hit.record.viewport:
        return WebHostPointerDispatchResult(event_kind=event.kind, target=hit, dragged_record=hit.record)
    updated = apply_resize_geometry(registry, hit.record, session, direction=origin.direction)
    state.surface_geometry_scheduler.mark_dirty(updated)
    return WebHostPointerDispatchResult(
        event_kind=event.kind,
        target=hit,
        dragged_record=updated,
        geometry_session=session,
        focused_session_id=state.focused_session_id,
        dragging_session_id=state.dragging_session_id,
    )


def apply_resize_geometry(
    registry: WebWindowRegistry,
    record: WebWindowRecord,
    session: WebSessionInfo,
    *,
    direction: tuple[int, int] = (0, 0),
) -> WebWindowRecord:
    registry.accept_manual_size(record, session, direction)
    return registry.update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
        manual_position=(float(session.rect.x), float(session.rect.y)),
    )


def _reference_changed(origin: WindowResizeOrigin, record: WebWindowRecord, offset: tuple[float, float] | None) -> bool:
    return origin.scale_factor != record.scale_factor or (
        offset is not None and origin.window_offset is not None and offset != origin.window_offset
    )


def _constrained_geometry(
    origin: WindowResizeOrigin, event: WebHostPointerEvent, record: WebWindowRecord, policy: WebWindowSize
) -> tuple[WebWindowRect, WebViewportSize]:
    minimum, maximum = policy.minimum or (1, 1), policy.maximum or (4096, 4096)
    container = record_recovery_container(record, resize_policy=policy)
    if container is not None:
        horizontal, vertical = resize_area_bounds(
            container, origin.rect, scale_factor=origin.scale_factor, padding=record_recovery_padding(record)
        )
        rect = origin.rect
        dx, dy = origin.direction
        anchor_x = rect.x + rect.width if dx < 0 else rect.x
        anchor_y = rect.y + rect.height if dy < 0 else rect.y
        maximum = (
            _axis_maximum(horizontal, anchor_x, record.rect.width, dx, origin.scale_factor, minimum[0], maximum[0]),
            _axis_maximum(vertical, anchor_y, record.rect.height, dy, origin.scale_factor, minimum[1], maximum[1]),
        )
    return resized_geometry(origin, x=event.x, y=event.y, minimum=minimum, maximum=maximum)


def _axis_maximum(
    bounds: tuple[int, int] | None,
    anchor: int,
    current_extent: int,
    direction: int,
    scale_factor: float,
    minimum: int,
    maximum: int,
) -> int:
    if direction == 0:
        return maximum
    # Keep the opposite edge fixed. An oversized window can still shrink, and
    # an Area change cannot make it jump smaller on the first pointer move.
    capacity = current_extent
    if bounds is not None:
        available = anchor - bounds[0] if direction < 0 else bounds[1] - anchor
        capacity = max(current_extent, available)
    limit = math.floor((capacity + 0.5) / scale_factor)
    if web_window_pixel_dimension(limit, scale_factor) > capacity:
        limit -= 1
    return min(maximum, max(minimum, limit))
