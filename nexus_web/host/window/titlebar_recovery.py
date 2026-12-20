"""Keep the top recovery strip of Web windows reachable inside their Area."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ...contracts.availability import WebHelperProcessInfo
from ...contracts.errors import WebSessionError, WebSessionErrorCode, ignore_exception
from ...contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ...contracts.types import WebSurfaceScreenGeometry
from ...contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect, WebWindowSize
from .registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .surface_geometry import sync_helper_surface_geometry

TITLEBAR_RECOVERY_PADDING = 8.0
TITLEBAR_RECOVERY_TOP_CLEARANCE = 64.0
TITLEBAR_RECOVERY_VISIBLE_HEIGHT = 64.0
TITLEBAR_RECOVERY_VISIBLE_WIDTH = 64
TITLEBAR_RECOVERY_WATCH_INTERVAL_SECONDS = 0.5
TITLEBAR_RECOVERY_SETTLE_SECONDS = 0.4
RESIZE_CORNER_BAND = 12.0


class WebTitlebarContainerRectLike(Protocol):
    """Area-local rectangle shape accepted by the pure recovery resolver."""

    @property
    def x(self) -> float: ...

    @property
    def y(self) -> float: ...

    @property
    def width(self) -> float: ...

    @property
    def height(self) -> float: ...


class WebHostTitlebarRecoveryPort(Protocol):
    """Runtime operations needed by the settled display/Area watcher."""

    def update_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
    ) -> WebSessionInfo: ...

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo: ...


class GatewayWebHostTitlebarRecoveryPort:
    """Default recovery port backed by the internal runtime gateway."""

    def update_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
    ) -> WebSessionInfo:
        from ...runtime.gateway.sessions import update_visible_session_geometry

        return update_visible_session_geometry(
            session_id,
            rect=rect,
            css_viewport_size=css_viewport_size,
            pixel_size=pixel_size,
            scale_factor=scale_factor,
        )

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo:
        from ...runtime.gateway.sessions import sync_visible_session_surface_geometry

        return sync_visible_session_surface_geometry(session_id, geometry)


@dataclass(frozen=True, slots=True)
class WebTitlebarContainerRect:
    """Area-local container facts used by recovery tests and the watcher."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class _PendingTitlebarRecovery:
    target_rect: WebWindowRect
    first_seen_monotonic: float


@dataclass(frozen=True, slots=True)
class _ObservedTitlebarEnvironment:
    container_rect: WebTitlebarContainerRect
    scale_factor: float


def _new_pending_titlebar_recoveries() -> dict[str, _PendingTitlebarRecovery]:
    return {}


def _new_observed_titlebar_environments() -> dict[str, _ObservedTitlebarEnvironment]:
    return {}


@dataclass(slots=True)
class WebHostTitlebarRecoveryState:
    """Timer bookkeeping for settled display/Area recovery."""

    timer_registered: bool = False
    timer_callback: Callable[[], float | None] | None = None
    pending: dict[str, _PendingTitlebarRecovery] = field(default_factory=_new_pending_titlebar_recoveries)
    observed_environments: dict[str, _ObservedTitlebarEnvironment] = field(
        default_factory=_new_observed_titlebar_environments
    )


_process_titlebar_recovery_state = WebHostTitlebarRecoveryState()


def recover_web_window_titlebar(
    rect: WebWindowRect,
    *,
    container_rect: WebTitlebarContainerRectLike,
    padding: float = TITLEBAR_RECOVERY_PADDING,
    top_clearance: float = TITLEBAR_RECOVERY_TOP_CLEARANCE,
    visible_height: float = TITLEBAR_RECOVERY_VISIBLE_HEIGHT,
) -> WebWindowRect:
    """Return the smallest vertical translation that keeps the top strip reachable."""

    container_y = _finite(container_rect.y, fallback=0.0)
    container_height = _positive_finite(container_rect.height, fallback=1.0)
    safe_padding = min(
        max(0.0, _finite(padding, fallback=0.0)),
        max(0.0, (container_height - 1.0) / 2.0),
    )
    available_height = max(1.0, container_height - (2.0 * safe_padding))
    safe_top_clearance = min(
        max(0.0, _finite(top_clearance, fallback=TITLEBAR_RECOVERY_TOP_CLEARANCE)),
        max(0.0, available_height - 1.0),
    )
    reachable_height = max(1.0, available_height - safe_top_clearance)
    recovery_height = min(
        reachable_height,
        max(1.0, float(rect.height)),
        max(1.0, _finite(visible_height, fallback=TITLEBAR_RECOVERY_VISIBLE_HEIGHT)),
    )
    minimum_top = container_y + safe_padding + recovery_height
    maximum_top = container_y + container_height - safe_padding - safe_top_clearance
    current_top = float(rect.y) + float(rect.height)
    recovered_top = min(max(current_top, minimum_top), maximum_top)
    recovered_y = int(round(recovered_top - float(rect.height)))
    if recovered_y == rect.y:
        return rect
    return WebWindowRect(x=rect.x, y=recovered_y, width=rect.width, height=rect.height)


def resize_area_bounds(
    container: WebTitlebarContainerRectLike,
    rect: WebWindowRect,
    *,
    scale_factor: float,
    padding: float,
) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """Return the inclusive safe edge coordinates on each fitting axis."""
    clearance = math.ceil(max(padding, RESIZE_CORNER_BAND * scale_factor))
    return (
        _resize_axis_bounds(container.x, container.width, rect.width, clearance),
        _resize_axis_bounds(container.y, container.height - TITLEBAR_RECOVERY_TOP_CLEARANCE, rect.height, clearance),
    )


def _resize_axis_bounds(start: float, length: float, extent: int, clearance: int) -> tuple[int, int] | None:
    lower = math.ceil(start)
    upper = math.floor(start + length)
    if upper - lower < extent:
        return None
    inset = min(clearance, (upper - lower - extent) // 2)
    return (lower + inset, upper - inset)


def recover_resizable_window(
    rect: WebWindowRect,
    *,
    container_rect: WebTitlebarContainerRectLike,
    scale_factor: float,
    padding: float,
) -> WebWindowRect:
    horizontal, vertical = resize_area_bounds(container_rect, rect, scale_factor=scale_factor, padding=padding)
    x = _recover_window_x(rect, container_rect, horizontal, padding)
    if vertical is None:
        y = recover_web_window_titlebar(rect, container_rect=container_rect, padding=padding).y
    else:
        y = min(max(rect.y, vertical[0]), vertical[1] - rect.height)
    return WebWindowRect(x=x, y=y, width=rect.width, height=rect.height)


def _recover_window_x(
    rect: WebWindowRect,
    container_rect: WebTitlebarContainerRectLike,
    horizontal: tuple[int, int] | None,
    padding: float,
) -> int:
    visible_width = rect.width
    if horizontal is None:
        usable_width = math.floor(container_rect.x + container_rect.width) - math.ceil(container_rect.x)
        visible_width = min(TITLEBAR_RECOVERY_VISIBLE_WIDTH, max(1, usable_width))
        horizontal = _resize_axis_bounds(container_rect.x, container_rect.width, visible_width, math.ceil(padding))
    return (
        rect.x
        if horizontal is None
        else min(max(rect.x, horizontal[0] + visible_width - rect.width), horizontal[1] - visible_width)
    )


def resize_container_for_area(
    area_key: WebHostAreaKey | None, container: WebTitlebarContainerRectLike, policy: WebWindowSize | None
) -> WebTitlebarContainerRect:
    from ...backend.viewport.area import window_side_panel_bounds_for_area

    avoid = policy is not None and (
        policy.avoid_side_panels if policy.avoid_side_panels is not None else _resize_enabled(policy)
    )
    bounds = (
        None
        if area_key is None or not avoid
        else window_side_panel_bounds_for_area(
            window_pointer=area_key.window_pointer, area_pointer=area_key.area_pointer
        )
    )
    if bounds is not None:
        left = max(container.x, bounds[0])
        right = min(container.x + container.width, bounds[1])
        if left < right:
            return WebTitlebarContainerRect(left, container.y, right - left, container.height)
    return WebTitlebarContainerRect(container.x, container.y, container.width, container.height)


def record_recovery_container(
    record: WebWindowRecord, *, resize_policy: WebWindowSize | None = None
) -> WebTitlebarContainerRect | None:
    if not _record_allows_recovery(record) or record.area_key is None:
        return None
    container = _current_container_rect(record.area_key)
    return None if container is None else resize_container_for_area(record.area_key, container, resize_policy)


def recover_record_titlebar_in_current_area(
    record: WebWindowRecord,
    *,
    rect: WebWindowRect,
    resize_policy: WebWindowSize | None = None,
) -> WebWindowRect:
    """Keep the window's input handles reachable during a title-bar drag."""

    container_rect = record_recovery_container(record, resize_policy=resize_policy)
    if container_rect is None:
        return rect
    return recover_record_position(record, rect=rect, container_rect=container_rect, resize_policy=resize_policy)


def recover_record_position(
    record: WebWindowRecord,
    *,
    rect: WebWindowRect,
    container_rect: WebTitlebarContainerRectLike,
    resize_policy: WebWindowSize | None,
) -> WebWindowRect:
    padding = record_recovery_padding(record)
    if _resize_enabled(resize_policy):
        return recover_resizable_window(
            rect, container_rect=container_rect, scale_factor=record.scale_factor, padding=padding
        )
    if resize_policy is not None and resize_policy.avoid_side_panels:
        x = _recover_window_x(
            rect,
            container_rect,
            _resize_axis_bounds(container_rect.x, container_rect.width, rect.width, math.ceil(padding)),
            padding,
        )
        rect = WebWindowRect(x, rect.y, rect.width, rect.height)
    return recover_web_window_titlebar(rect, container_rect=container_rect, padding=padding)


def _resize_enabled(policy: WebWindowSize | None) -> bool:
    return policy is not None and (policy.resizable or policy.auto_fit)


def has_horizontal_recovery(policy: WebWindowSize | None) -> bool:
    return _resize_enabled(policy) or (policy is not None and policy.avoid_side_panels is True)


def sync_titlebar_recovery_windows(
    *,
    registry: WebWindowRegistry,
    container_for_area: Callable[[WebHostAreaKey], WebTitlebarContainerRect | None],
    geometry_port: WebHostTitlebarRecoveryPort,
    pending: dict[str, _PendingTitlebarRecovery],
    observed_environments: dict[str, _ObservedTitlebarEnvironment],
    now_monotonic: float,
    settle_seconds: float = TITLEBAR_RECOVERY_SETTLE_SECONDS,
) -> int:
    """Recover records after a settled display/Area change and return the update count."""

    updates = 0
    live_session_ids: set[str] = set()
    for record in registry.list_records():
        session_id = record.session_id
        if session_id is None:
            continue
        live_session_ids.add(session_id)
        if not _uses_titlebar_recovery(registry, record) or record.area_key is None:
            pending.pop(session_id, None)
            observed_environments.pop(session_id, None)
            continue
        container_rect = container_for_area(record.area_key)
        if container_rect is None:
            pending.pop(session_id, None)
            continue
        policy = registry.resize_policy(record)
        container_rect = resize_container_for_area(record.area_key, container_rect, policy)
        environment = _ObservedTitlebarEnvironment(
            container_rect=container_rect,
            scale_factor=record.scale_factor,
        )
        previous_environment = observed_environments.get(session_id)
        observed_environments[session_id] = environment
        candidate = pending.get(session_id)
        if previous_environment is None and not has_horizontal_recovery(policy):
            pending.pop(session_id, None)
            continue
        if previous_environment == environment and candidate is None:
            continue
        target = recover_record_position(record, rect=record.rect, container_rect=container_rect, resize_policy=policy)
        if target == record.rect:
            pending.pop(session_id, None)
            continue
        if candidate is None or candidate.target_rect != target:
            pending[session_id] = _PendingTitlebarRecovery(
                target_rect=target,
                first_seen_monotonic=now_monotonic,
            )
            continue
        if not _can_recover_position(record, now_monotonic - candidate.first_seen_monotonic, settle_seconds):
            continue
        applied = _apply_titlebar_recovery(
            registry=registry,
            geometry_port=geometry_port,
            record=record,
            session_id=session_id,
            target=target,
        )
        if applied:
            updates += 1
            pending.pop(session_id, None)
        else:
            pending[session_id] = _PendingTitlebarRecovery(
                target_rect=target,
                first_seen_monotonic=now_monotonic,
            )
    _discard_stale_titlebar_recovery_state(
        live_session_ids=live_session_ids,
        pending=pending,
        observed_environments=observed_environments,
    )
    return updates


def _can_recover_position(record: WebWindowRecord, elapsed: float, settle_seconds: float) -> bool:
    if elapsed < max(0.0, settle_seconds):
        return False
    from ..input.pointer import get_web_host_pointer_state
    from ..input.pointer.types import PointerSequenceOwnerKind

    owner = get_web_host_pointer_state().active_owner
    return not (
        owner is not None
        and owner.session_id == record.session_id
        and owner.kind in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}
    )


def _discard_stale_titlebar_recovery_state(
    *,
    live_session_ids: set[str],
    pending: dict[str, _PendingTitlebarRecovery],
    observed_environments: dict[str, _ObservedTitlebarEnvironment],
) -> None:
    for stale_session_id in set(pending) | set(observed_environments):
        if stale_session_id in live_session_ids:
            continue
        pending.pop(stale_session_id, None)
        observed_environments.pop(stale_session_id, None)


def _apply_titlebar_recovery(
    *,
    registry: WebWindowRegistry,
    geometry_port: WebHostTitlebarRecoveryPort,
    record: WebWindowRecord,
    session_id: str,
    target: WebWindowRect,
) -> bool:
    from ..input.pointer import get_web_host_pointer_state
    from ..input.pointer.scheduling import flush_pending_web_pointer_ordering_barrier

    flush_pending_web_pointer_ordering_barrier(
        get_web_host_pointer_state(),
        registry=registry,
    )
    current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
    if current is None or current.session_id != session_id or current.rect != record.rect:
        return False
    record = current
    try:
        session = geometry_port.update_visible_session_geometry(
            session_id,
            rect=target,
            css_viewport_size=record.viewport,
            pixel_size=record.pixel_size,
            scale_factor=record.scale_factor,
        )
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostTitlebarRecovery",
            exc,
            "failed to recover Web window titlebar after display or Area geometry change",
            throttle_key=f"WebHostTitlebarRecovery:geometry:{session_id}",
        )
        return False
    if not _session_matches_position(session, record=record, target=target):
        ignore_exception(
            "WebHostTitlebarRecovery",
            WebSessionError(
                WebSessionErrorCode.GEOMETRY_UPDATE_FAILED,
                "Web titlebar recovery did not apply to the target session.",
            ),
            "failed to recover Web window titlebar after display or Area geometry change",
            throttle_key=f"WebHostTitlebarRecovery:geometry_result:{session_id}",
        )
        return False
    updated = registry.update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
        manual_position=(float(session.rect.x), float(session.rect.y)),
    )
    sync_helper_surface_geometry(
        geometry_port,
        updated,
        owner_label="WebHostTitlebarRecovery",
    )
    return True


def _session_matches_position(
    session: WebSessionInfo,
    *,
    record: WebWindowRecord,
    target: WebWindowRect,
) -> bool:
    return (
        session.status not in _INACTIVE_SESSION_STATUSES
        and session.rect == target
        and session.css_viewport_size == record.viewport
        and session.pixel_size == record.pixel_size
        and abs(session.scale_factor - record.scale_factor) <= 0.001
    )


def ensure_web_host_titlebar_recovery_watcher(*, state: WebHostTitlebarRecoveryState | None = None) -> None:
    """Install the non-fatal Area-geometry watcher if needed."""

    active_state = _process_titlebar_recovery_state if state is None else state
    from ...backend import is_timer_registered, register_timer

    if active_state.timer_registered and active_state.timer_callback is not None:
        try:
            if is_timer_registered(active_state.timer_callback):
                return
        except RuntimeError:
            return
        active_state.timer_registered = False
        active_state.timer_callback = None

    def _tick() -> float | None:
        return _titlebar_recovery_timer_tick(active_state)

    try:
        register_timer(_tick, first_interval=TITLEBAR_RECOVERY_WATCH_INTERVAL_SECONDS, persistent=False)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostTitlebarRecovery",
            exc,
            "failed to register Web window titlebar recovery watcher",
            throttle_key="WebHostTitlebarRecovery:register_timer",
        )
        return
    active_state.timer_registered = True
    active_state.timer_callback = _tick


def uninstall_web_host_titlebar_recovery_watcher(*, state: WebHostTitlebarRecoveryState | None = None) -> None:
    """Remove the Area-geometry watcher and pending recovery state."""

    active_state = _process_titlebar_recovery_state if state is None else state
    callback = active_state.timer_callback
    active_state.pending.clear()
    active_state.observed_environments.clear()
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
            "WebHostTitlebarRecovery",
            exc,
            "failed to unregister Web window titlebar recovery watcher",
            throttle_key="WebHostTitlebarRecovery:unregister_timer",
        )


def _titlebar_recovery_timer_tick(state: WebHostTitlebarRecoveryState) -> float | None:
    registry = get_web_window_registry()
    if not any(record.session_id is not None for record in registry.list_records()):
        state.timer_registered = False
        state.timer_callback = None
        state.pending.clear()
        state.observed_environments.clear()
        return None
    sync_titlebar_recovery_windows(
        registry=registry,
        container_for_area=_current_container_rect,
        geometry_port=GatewayWebHostTitlebarRecoveryPort(),
        pending=state.pending,
        observed_environments=state.observed_environments,
        now_monotonic=time.monotonic(),
    )
    return TITLEBAR_RECOVERY_WATCH_INTERVAL_SECONDS


def _current_container_rect(area_key: WebHostAreaKey) -> WebTitlebarContainerRect | None:
    from ...backend import current_window_region_rect_for_area

    region = current_window_region_rect_for_area(
        window_pointer=area_key.window_pointer,
        area_pointer=area_key.area_pointer,
    )
    if region is None:
        return None
    return WebTitlebarContainerRect(x=0.0, y=0.0, width=float(region.width), height=float(region.height))


def _record_allows_recovery(record: WebWindowRecord) -> bool:
    placement = record.placement
    return placement is None or placement.overflow == "shift"


def record_recovery_padding(record: WebWindowRecord) -> float:
    placement = record.placement
    if placement is None:
        return TITLEBAR_RECOVERY_PADDING
    return float(placement.padding)


def _finite(value: float, *, fallback: float) -> float:
    number = float(value)
    return number if math.isfinite(number) else fallback


def _positive_finite(value: float, *, fallback: float) -> float:
    number = float(value)
    return number if math.isfinite(number) and number > 0.0 else fallback


__all__ = [
    "TITLEBAR_RECOVERY_PADDING",
    "TITLEBAR_RECOVERY_SETTLE_SECONDS",
    "TITLEBAR_RECOVERY_TOP_CLEARANCE",
    "TITLEBAR_RECOVERY_VISIBLE_HEIGHT",
    "TITLEBAR_RECOVERY_WATCH_INTERVAL_SECONDS",
    "GatewayWebHostTitlebarRecoveryPort",
    "WebHostTitlebarRecoveryPort",
    "WebHostTitlebarRecoveryState",
    "WebTitlebarContainerRect",
    "ensure_web_host_titlebar_recovery_watcher",
    "recover_record_titlebar_in_current_area",
    "recover_web_window_titlebar",
    "sync_titlebar_recovery_windows",
    "uninstall_web_host_titlebar_recovery_watcher",
]


def _uses_titlebar_recovery(registry: WebWindowRegistry, record: WebWindowRecord) -> bool:
    policy = registry.resize_policy(record)
    if policy is not None and policy.fill_area is True:
        return False
    return _record_allows_recovery(record) and not (
        policy is not None and policy.auto_fit and record.auto_display_scale
    )
