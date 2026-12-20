"""Hit-testing for Web host pointer routing."""

from __future__ import annotations

from ....contracts.session import WebSessionInfo
from ....runtime.input.hit_geometry import closed_rect_contains_point
from ....runtime.input.router import WebPointerDecision, WebPointerOwner, decide_web_pointer_owner
from ...window.registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .resize import resize_direction_at
from .runtime import GatewayWebHostPointerPort, active_session_by_id
from .types import (
    PointerDispatchContext,
    WebHostPointerEvent,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
)


def hit_test_web_host_pointer(
    *,
    area_key: WebHostAreaKey | None,
    x: float,
    y: float,
    middle_press: bool = False,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostPointerPort | None = None,
) -> WebHostPointerHit | None:
    """Return the topmost Web window hit by one Area-local pointer position."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostPointerPort() if runtime is None else runtime
    from ...window.area_lifecycle import visible_web_host_records

    # list_records() is sorted by ascending z_index; iterate in reverse so the
    # topmost window wins first.
    for record in reversed(visible_web_host_records(active_registry)):
        if record.session_id is None:
            continue
        if area_key is None:
            if record.area_key is not None:
                continue
        elif record.area_key != area_key:
            continue
        session = active_session_by_id(active_runtime, record.session_id)
        if session is None:
            continue
        record = sync_record_geometry_from_session(active_registry, record, session)
        if not _record_rect_contains_point(record, x=x, y=y):
            continue
        local_x = float(x) - float(record.rect.x)
        local_y = float(y) - float(record.rect.y)
        decision = decide_web_pointer_owner(
            session,
            local_x=local_x,
            local_y=local_y,
            middle_press=middle_press,
            resize_pending=middle_press and active_runtime.visible_resize_pending(session.session_id),
        )
        direction = resize_direction_at(active_registry, record, session, local_x=local_x, local_y=local_y)
        decision = _resolve_hit_decision(active_registry, record, decision, direction)
        if decision.owner == WebPointerOwner.PASS_THROUGH:
            continue
        return WebHostPointerHit(
            record=record,
            session=session,
            local_x=local_x,
            local_y=local_y,
            decision=decision,
            resize_direction=direction,
        )
    return None


def _resolve_hit_decision(
    registry: WebWindowRegistry,
    record: WebWindowRecord,
    decision: WebPointerDecision,
    direction: tuple[int, int],
) -> WebPointerDecision:
    if direction != (0, 0):
        return WebPointerDecision(owner=WebPointerOwner.WINDOW_DRAG)
    if decision.owner == WebPointerOwner.WINDOW_DRAG:
        policy = registry.resize_policy(record)
        if policy is not None and policy.fill_area is True:
            return WebPointerDecision(owner=WebPointerOwner.WEB)
    return decision


def sync_record_geometry_from_session(
    registry: WebWindowRegistry,
    record: WebWindowRecord,
    session: WebSessionInfo,
) -> WebWindowRecord:
    if (
        record.rect == session.rect
        and record.viewport == session.css_viewport_size
        and record.pixel_size == session.pixel_size
        and abs(record.scale_factor - session.scale_factor) <= 0.001
    ):
        return record
    return registry.update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
        manual_position=record.manual_position,
    )


def _record_rect_contains_point(record: WebWindowRecord, *, x: float, y: float) -> bool:
    rect = record.rect
    return closed_rect_contains_point(
        x=rect.x,
        y=rect.y,
        width=rect.width,
        height=rect.height,
        point_x=x,
        point_y=y,
    )


def active_owner_hit(event: WebHostPointerEvent, ctx: PointerDispatchContext) -> WebHostPointerHit | None:
    point = owner_point(event, ctx.state)
    if point is None:
        return None
    record = owner_record(ctx)
    if record is None or record.session_id is None:
        return None
    session = active_session_by_id(ctx.runtime, record.session_id)
    if session is None:
        return None
    record = sync_record_geometry_from_session(ctx.registry, record, session)
    local_x = point[0] - float(record.rect.x)
    local_y = point[1] - float(record.rect.y)
    return WebHostPointerHit(
        record=record,
        session=session,
        local_x=local_x,
        local_y=local_y,
        decision=decide_web_pointer_owner(session, local_x=local_x, local_y=local_y),
    )


def owner_target_at(ctx: PointerDispatchContext, *, local_x: float, local_y: float) -> WebHostPointerHit | None:
    record = owner_record(ctx)
    if record is None or record.session_id is None:
        return None
    session = active_session_by_id(ctx.runtime, record.session_id)
    if session is None:
        return None
    record = sync_record_geometry_from_session(ctx.registry, record, session)
    return WebHostPointerHit(
        record=record,
        session=session,
        local_x=local_x,
        local_y=local_y,
        decision=decide_web_pointer_owner(session, local_x=local_x, local_y=local_y),
    )


def owner_record(ctx: PointerDispatchContext) -> WebWindowRecord | None:
    owner = ctx.state.active_owner
    if owner is None or owner.window_key is None or owner.session_id is None:
        return None
    plugin_id, window_key = owner.window_key
    record = ctx.registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None or record.session_id != owner.session_id:
        return None
    return record


def owner_point(event: WebHostPointerEvent, state: WebHostPointerState) -> tuple[float, float] | None:
    owner = state.active_owner
    if owner is None or owner.area_key == event.area_key:
        return (float(event.x), float(event.y))
    if event.owner_x is None or event.owner_y is None:
        return None
    return (float(event.owner_x), float(event.owner_y))


__all__ = [
    "active_owner_hit",
    "hit_test_web_host_pointer",
    "owner_point",
    "owner_record",
    "owner_target_at",
    "sync_record_geometry_from_session",
]
