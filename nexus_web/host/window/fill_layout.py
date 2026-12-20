"""Immediate host-managed Area-filling layout for Web windows."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ...contracts.availability import WebHelperProcessInfo
from ...contracts.errors import WebSessionError, ignore_exception
from ...contracts.platform import is_windows
from ...contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ...contracts.types import WebSurfaceScreenGeometry
from ...contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect, WebWindowSize
from ...runtime.geometry import expected_web_window_pixel_size, web_window_pixel_dimension
from ...runtime.source.size_limits import MAX_WEB_WINDOW_DIMENSION
from .display_scale import DISPLAY_SCALE_EPSILON, display_scale_multiplier_for_session, multiplied_display_scale
from .registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .surface_geometry import sync_helper_surface_geometry
from .titlebar_recovery import (
    WebTitlebarContainerRect,
    WebTitlebarContainerRectLike,
    _current_container_rect,
    resize_container_for_area,
)

_MIN_CONTAINER_EXTENT = 2.0
_RecordKey = tuple[str, str]


class WebHostFillLayoutGeometryPort(Protocol):
    """Runtime operations needed by the Area-filling layout coordinator."""

    def update_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
        on_resize_applied: Callable[[WebSessionInfo], None] | None = None,
    ) -> WebSessionInfo: ...

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo: ...


class GatewayWebHostFillLayoutGeometryPort:
    """Default fill-layout port backed by ``nexus_web.runtime.gateway``."""

    def update_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
        on_resize_applied: Callable[[WebSessionInfo], None] | None = None,
    ) -> WebSessionInfo:
        from ...runtime.gateway.sessions import update_visible_session_geometry

        return update_visible_session_geometry(
            session_id,
            rect=rect,
            css_viewport_size=css_viewport_size,
            pixel_size=pixel_size,
            scale_factor=scale_factor,
            on_resize_applied=on_resize_applied,
        )

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo:
        from ...runtime.gateway.sessions import sync_visible_session_surface_geometry

        return sync_visible_session_surface_geometry(session_id, geometry)


@dataclass(frozen=True, slots=True)
class _FillTarget:
    scale_factor: float
    rect: WebWindowRect
    viewport: WebViewportSize


def _new_dirty_keys() -> set[_RecordKey]:
    return set()


def _new_submitted_targets() -> dict[str, _FillTarget]:
    return {}


@dataclass(slots=True)
class WebHostFillLayoutState:
    """Deferred non-blocking flush bookkeeping for Area-filling windows."""

    dirty_keys: set[_RecordKey] = field(default_factory=_new_dirty_keys)
    submitted_targets: dict[str, _FillTarget] = field(default_factory=_new_submitted_targets)
    timer_registered: bool = False
    timer_callback: Callable[[], float | None] | None = None


_process_fill_layout_state = WebHostFillLayoutState()


def is_fill_area_policy(policy: WebWindowSize | None) -> bool:
    """Return whether ``policy`` declares Area-filling host ownership."""

    return policy is not None and policy.fill_area is True


def fill_container_for_area(
    area_key: WebHostAreaKey | None,
    container: WebTitlebarContainerRectLike | None,
    policy: WebWindowSize,
) -> WebTitlebarContainerRect | None:
    """Return the usable Area-local rectangle for a fill window, or None when collapsed."""

    if (
        container is None
        or not all(math.isfinite(value) for value in (container.x, container.y, container.width, container.height))
        or container.width < _MIN_CONTAINER_EXTENT
        or container.height < _MIN_CONTAINER_EXTENT
    ):
        return None
    usable = resize_container_for_area(area_key, container, policy)
    if usable.width < _MIN_CONTAINER_EXTENT or usable.height < _MIN_CONTAINER_EXTENT:
        return None
    return usable


def fill_window_geometry(
    policy: WebWindowSize,
    *,
    scale_factor: float,
    container: WebTitlebarContainerRectLike | None,
    area_key: WebHostAreaKey | None = None,
) -> tuple[WebWindowRect, WebViewportSize] | None:
    """Compute flush Area-filling geometry respecting bounds and fractional DPI."""

    if not math.isfinite(scale_factor) or scale_factor <= 0.0:
        return None
    usable = fill_container_for_area(area_key, container, policy)
    if usable is None:
        return None
    minimum = policy.minimum or (1, 1)
    maximum = policy.maximum or (MAX_WEB_WINDOW_DIMENSION, MAX_WEB_WINDOW_DIMENSION)
    max_width = min(maximum[0], MAX_WEB_WINDOW_DIMENSION)
    max_height = min(maximum[1], MAX_WEB_WINDOW_DIMENSION)
    width = _fill_axis(minimum[0], max_width, usable.width, scale_factor)
    height = _fill_axis(minimum[1], max_height, usable.height, scale_factor)
    viewport = WebViewportSize(width, height)
    pixels = expected_web_window_pixel_size(viewport, scale_factor)
    # Anchor top-left flush with the usable region so fractional-DPI remainders
    # or narrow-Area minimum clamps never clip the top toolbar/header.
    x = math.ceil(usable.x)
    y = math.floor(usable.y + usable.height) - pixels.height
    return WebWindowRect(x, y, pixels.width, pixels.height), viewport


def observe_fill_windows_in_draw(
    *,
    area_key: WebHostAreaKey,
    records: tuple[WebWindowRecord, ...],
    registry: WebWindowRegistry,
    state: WebHostFillLayoutState | None = None,
    container_for_area: Callable[[WebHostAreaKey], WebTitlebarContainerRect | None] | None = None,
    scale_for_window: Callable[[int | None], float | None] | None = None,
) -> bool:
    """Observe Area geometry in draw callbacks without blocking GPU work."""

    active_state = _process_fill_layout_state if state is None else state
    scheduled = False
    for record in records:
        if record.hidden or record.session_id is None or record.area_key != area_key:
            continue
        policy = registry.resize_policy(record)
        if not is_fill_area_policy(policy):
            continue
        assert policy is not None
        target = _resolve_fill_target(
            record,
            policy,
            container_for_area=container_for_area or _current_container_rect,
            scale_for_window=scale_for_window or current_window_display_scale,
        )
        if target is None or _target_already_satisfied(record, target, active_state):
            continue
        schedule_fill_layout_sync(record, state=active_state)
        scheduled = True
    return scheduled


def schedule_fill_layout_sync(
    record: WebWindowRecord,
    *,
    state: WebHostFillLayoutState | None = None,
) -> None:
    """Queue one fill-area window for immediate main-loop geometry synchronization."""

    active_state = _process_fill_layout_state if state is None else state
    active_state.dirty_keys.add((record.plugin_id, record.window_key))
    _ensure_flush_timer(active_state)


def clear_fill_layout_target(
    session_id: str | None,
    *,
    record_key: _RecordKey | None = None,
    state: WebHostFillLayoutState | None = None,
) -> None:
    """Forget any queued or in-flight fill target after an explicit layout change."""

    active_state = _process_fill_layout_state if state is None else state
    if record_key is not None:
        active_state.dirty_keys.discard(record_key)
    if session_id is not None:
        active_state.submitted_targets.pop(session_id, None)


def flush_dirty_fill_windows(
    *,
    registry: WebWindowRegistry | None = None,
    state: WebHostFillLayoutState | None = None,
    geometry_port: WebHostFillLayoutGeometryPort | None = None,
    container_for_area: Callable[[WebHostAreaKey], WebTitlebarContainerRect | None] | None = None,
    scale_for_window: Callable[[int | None], float | None] | None = None,
    interactive_coalesce: bool | None = None,
) -> int:
    """Apply queued Area-filling geometry updates outside Blender GPU draw."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_state = _process_fill_layout_state if state is None else state
    port = GatewayWebHostFillLayoutGeometryPort() if geometry_port is None else geometry_port
    dirty = tuple(active_state.dirty_keys)
    active_state.dirty_keys.clear()
    _prune_submitted_targets(active_registry, active_state)
    updates = 0
    for plugin_id, window_key in dirty:
        record = active_registry.get(plugin_id=plugin_id, window_key=window_key)
        if record is None or record.hidden or record.session_id is None or record.area_key is None:
            continue
        policy = active_registry.resize_policy(record)
        if not is_fill_area_policy(policy):
            continue
        assert policy is not None
        applied = _apply_fill_layout_update(
            registry=active_registry,
            state=active_state,
            geometry_port=port,
            record=record,
            policy=policy,
            container_for_area=container_for_area or _current_container_rect,
            scale_for_window=scale_for_window or current_window_display_scale,
            interactive_coalesce=is_windows() if interactive_coalesce is None else interactive_coalesce,
        )
        updates += int(applied)
    return updates


def uninstall_web_host_fill_layout_watcher(*, state: WebHostFillLayoutState | None = None) -> None:
    """Clear deferred fill-layout state and unregister its flush timer."""

    active_state = _process_fill_layout_state if state is None else state
    callback = active_state.timer_callback
    active_state.dirty_keys.clear()
    active_state.submitted_targets.clear()
    active_state.timer_registered = False
    active_state.timer_callback = None
    if callback is None:
        return
    from ...backend import is_timer_registered, unregister_timer

    try:
        if is_timer_registered(callback):
            unregister_timer(callback)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostFillLayout",
            exc,
            "failed to unregister Web fill-layout flush timer",
            throttle_key="WebHostFillLayout:unregister_timer",
        )


def _apply_fill_layout_update(
    *,
    registry: WebWindowRegistry,
    state: WebHostFillLayoutState,
    geometry_port: WebHostFillLayoutGeometryPort,
    record: WebWindowRecord,
    policy: WebWindowSize,
    container_for_area: Callable[[WebHostAreaKey], WebTitlebarContainerRect | None],
    scale_for_window: Callable[[int | None], float | None],
    interactive_coalesce: bool,
) -> bool:
    from ..input.pointer import get_web_host_pointer_state
    from ..input.pointer.scheduling import flush_pending_web_pointer_ordering_barrier

    session_id = record.session_id
    if session_id is None:
        return False
    flush_pending_web_pointer_ordering_barrier(get_web_host_pointer_state(), registry=registry)
    current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
    if current is None or current.session_id != session_id or current.hidden or current.area_key is None:
        return False
    target = _resolve_fill_target(
        current,
        policy,
        container_for_area=container_for_area,
        scale_for_window=scale_for_window,
    )
    if target is None or (session_id not in state.submitted_targets and _matches_record(current, target)):
        if target is None:
            state.submitted_targets.pop(session_id, None)
        return False
    return _submit_fill_target(
        registry=registry,
        state=state,
        geometry_port=geometry_port,
        record=current,
        session_id=session_id,
        target=target,
        interactive_coalesce=interactive_coalesce,
    )


def _submit_fill_target(
    *,
    registry: WebWindowRegistry,
    state: WebHostFillLayoutState,
    geometry_port: WebHostFillLayoutGeometryPort,
    record: WebWindowRecord,
    session_id: str,
    target: _FillTarget,
    interactive_coalesce: bool,
) -> bool:
    pixel_size = expected_web_window_pixel_size(target.viewport, target.scale_factor)
    size_changed = (
        target.viewport != record.viewport or abs(target.scale_factor - record.scale_factor) > DISPLAY_SCALE_EPSILON
    )
    has_inflight = session_id in state.submitted_targets
    on_applied = (
        _make_applied_callback(
            registry=registry,
            state=state,
            geometry_port=geometry_port,
            plugin_id=record.plugin_id,
            window_key=record.window_key,
        )
        if interactive_coalesce and (size_changed or has_inflight)
        else None
    )
    try:
        session = geometry_port.update_visible_session_geometry(
            session_id,
            rect=target.rect,
            css_viewport_size=target.viewport,
            pixel_size=pixel_size,
            scale_factor=target.scale_factor,
            on_resize_applied=on_applied,
        )
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostFillLayout",
            exc,
            "failed to synchronize Area-filling Web window geometry",
            throttle_key=f"WebHostFillLayout:update:{session_id}",
        )
        return False
    if session.status in _INACTIVE_SESSION_STATUSES:
        state.submitted_targets.pop(session_id, None)
        return False
    state.submitted_targets[session_id] = target
    if on_applied is not None and not _session_matches_target(session, target):
        return True
    return _commit_fill_geometry(
        registry=registry,
        state=state,
        geometry_port=geometry_port,
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        session=session,
    )


def _make_applied_callback(
    *,
    registry: WebWindowRegistry,
    state: WebHostFillLayoutState,
    geometry_port: WebHostFillLayoutGeometryPort,
    plugin_id: str,
    window_key: str,
) -> Callable[[WebSessionInfo], None]:
    def _on_applied(applied_session: WebSessionInfo) -> None:
        _commit_fill_geometry(
            registry=registry,
            state=state,
            geometry_port=geometry_port,
            plugin_id=plugin_id,
            window_key=window_key,
            session=applied_session,
        )

    return _on_applied


def _session_matches_target(session: WebSessionInfo, target: _FillTarget) -> bool:
    return (
        session.rect == target.rect
        and session.css_viewport_size == target.viewport
        and abs(session.scale_factor - target.scale_factor) <= DISPLAY_SCALE_EPSILON
    )


def _commit_fill_geometry(
    *,
    registry: WebWindowRegistry,
    state: WebHostFillLayoutState,
    geometry_port: WebHostFillLayoutGeometryPort,
    plugin_id: str,
    window_key: str,
    session: WebSessionInfo,
) -> bool:
    if session.status in _INACTIVE_SESSION_STATUSES:
        state.submitted_targets.pop(session.session_id, None)
        return False
    record = registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None or record.session_id != session.session_id:
        state.submitted_targets.pop(session.session_id, None)
        return False
    registry.begin_resize_layout(record, session, force=session.css_viewport_size != record.viewport)
    updated = registry.update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
    )
    submitted = state.submitted_targets.get(session.session_id)
    if submitted is not None and _matches_record(updated, submitted):
        state.submitted_targets.pop(session.session_id, None)
    sync_helper_surface_geometry(geometry_port, updated, owner_label="WebHostFillLayout")
    tag_window_area_redraw(updated)
    return True


def _resolve_fill_target(
    record: WebWindowRecord,
    policy: WebWindowSize,
    *,
    container_for_area: Callable[[WebHostAreaKey], WebTitlebarContainerRect | None],
    scale_for_window: Callable[[int | None], float | None],
) -> _FillTarget | None:
    if record.area_key is None or record.session_id is None:
        return None
    container = container_for_area(record.area_key)
    if container is None:
        return None
    scale = effective_window_display_scale(record, scale_for_window)
    geometry = fill_window_geometry(policy, scale_factor=scale, container=container, area_key=record.area_key)
    if geometry is None:
        return None
    rect, viewport = geometry
    return _FillTarget(scale_factor=scale, rect=rect, viewport=viewport)


def effective_window_display_scale(
    record: WebWindowRecord,
    scale_for_window: Callable[[int | None], float | None],
) -> float:
    if not record.auto_display_scale:
        return record.scale_factor
    raw_scale = scale_for_window(None if record.area_key is None else record.area_key.window_pointer)
    if raw_scale is None or not math.isfinite(raw_scale) or raw_scale <= 0.0:
        return record.scale_factor
    multiplier = 1.0 if record.session_id is None else display_scale_multiplier_for_session(record.session_id)
    target = multiplied_display_scale(raw_scale, multiplier)
    if abs(target - record.scale_factor) <= DISPLAY_SCALE_EPSILON:
        return record.scale_factor
    return target


def _target_already_satisfied(
    record: WebWindowRecord,
    target: _FillTarget,
    state: WebHostFillLayoutState,
) -> bool:
    if record.session_id is not None:
        submitted = state.submitted_targets.get(record.session_id)
        if submitted is not None:
            return _targets_equal(submitted, target)
    return _matches_record(record, target)


def _matches_record(record: WebWindowRecord, target: _FillTarget) -> bool:
    return (
        record.rect == target.rect
        and record.viewport == target.viewport
        and abs(record.scale_factor - target.scale_factor) <= DISPLAY_SCALE_EPSILON
    )


def _targets_equal(left: _FillTarget, right: _FillTarget) -> bool:
    return (
        left.rect == right.rect
        and left.viewport == right.viewport
        and abs(left.scale_factor - right.scale_factor) <= DISPLAY_SCALE_EPSILON
    )


def _fill_axis(minimum: int, maximum: int, capacity: float, scale: float) -> int:
    pixels = max(1, math.floor(capacity))
    limit = math.floor((pixels + 0.5) / scale)
    if web_window_pixel_dimension(max(1, limit), scale) > pixels:
        limit -= 1
    return max(minimum, min(maximum, max(1, limit)))


def _ensure_flush_timer(state: WebHostFillLayoutState) -> None:
    from ...backend import is_timer_registered, register_timer

    if state.timer_registered and state.timer_callback is not None:
        try:
            if is_timer_registered(state.timer_callback):
                return
        except RuntimeError:
            return
        state.timer_registered = False
        state.timer_callback = None

    def _tick() -> float | None:
        state.timer_registered = False
        state.timer_callback = None
        flush_dirty_fill_windows(state=state)
        return None

    try:
        register_timer(_tick, first_interval=0.0, persistent=False)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostFillLayout",
            exc,
            "failed to register Web fill-layout flush timer",
            throttle_key="WebHostFillLayout:register_timer",
        )
        return
    state.timer_registered = True
    state.timer_callback = _tick


def _prune_submitted_targets(registry: WebWindowRegistry, state: WebHostFillLayoutState) -> None:
    live = {record.session_id for record in registry.list_records() if record.session_id is not None}
    for stale_id in state.submitted_targets.keys() - live:
        state.submitted_targets.pop(stale_id, None)


def current_window_display_scale(window_pointer: int | None) -> float | None:
    from ...backend import current_web_window_display_scale

    return current_web_window_display_scale(window_pointer=window_pointer)


def tag_window_area_redraw(record: WebWindowRecord) -> None:
    if record.area_key is None:
        return
    from ...backend.viewport.draw import tag_bindable_redraw

    tag_bindable_redraw(
        area_keys=((record.area_key.window_pointer, record.area_key.area_pointer),),
        force=True,
    )


__all__ = [
    "GatewayWebHostFillLayoutGeometryPort",
    "WebHostFillLayoutGeometryPort",
    "WebHostFillLayoutState",
    "clear_fill_layout_target",
    "current_window_display_scale",
    "effective_window_display_scale",
    "fill_container_for_area",
    "fill_window_geometry",
    "flush_dirty_fill_windows",
    "is_fill_area_policy",
    "observe_fill_windows_in_draw",
    "schedule_fill_layout_sync",
    "tag_window_area_redraw",
    "uninstall_web_host_fill_layout_watcher",
]
