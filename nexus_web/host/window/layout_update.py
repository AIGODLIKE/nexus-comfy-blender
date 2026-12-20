"""In-place host layout updates for open Web windows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

from ...contracts.availability import WebHelperProcessInfo
from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ...contracts.thread_affinity import assert_main_thread
from ...contracts.types import WebSurfaceScreenGeometry
from ...contracts.window import (
    WebBackingPixelSize,
    WebViewportSize,
    WebWindowPlacement,
    WebWindowRect,
    WebWindowSize,
)
from ...runtime.geometry import expected_web_window_pixel_size
from ...runtime.source.page_validation import (
    validate_auto_fit_placement,
    validate_window_placement,
    validate_window_size,
)
from ...runtime.source.size_limits import MAX_WEB_WINDOW_AREA
from ...runtime.source.value_validation import validate_integer_pair
from ..draw_loop.backend import BlenderWebHostLoopBackend
from ..draw_loop.types import WebHostLoopBackend
from ..input.cleanup import settle_web_host_record_input
from ..input.pointer import get_web_host_pointer_state
from ..input.pointer.scheduling import flush_pending_web_pointer_ordering_barrier
from ..input.pointer.types import PointerSequenceOwnerKind
from .area_lifecycle import reconcile_current_web_host_area_layout
from .fill_layout import (
    clear_fill_layout_target,
    current_window_display_scale,
    effective_window_display_scale,
    fill_window_geometry,
    is_fill_area_policy,
    tag_window_area_redraw,
)
from .placement import fit_window_geometry, resolve_web_window_placement
from .registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .surface_geometry import sync_helper_surface_geometry
from .titlebar_recovery import (
    WebTitlebarContainerRect,
    _current_container_rect,
    has_horizontal_recovery,
    recover_record_position,
    resize_container_for_area,
)


class WebHostLayoutUpdatePort(Protocol):
    """Runtime operations needed to apply in-place Web window layout updates."""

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


class GatewayWebHostLayoutUpdatePort:
    """Default layout-update port backed by ``nexus_web.runtime.gateway``."""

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
class WebHostLayoutUpdateEnvironment:
    """Optional host dependencies injected by layout-update callers and tests."""

    registry: WebWindowRegistry | None = None
    geometry_port: WebHostLayoutUpdatePort | None = None
    backend: WebHostLoopBackend | None = None
    container_for_area: Callable[[WebHostAreaKey], WebTitlebarContainerRect | None] | None = None
    scale_for_window: Callable[[int | None], float | None] | None = None
    reconcile_area: bool = True


@dataclass(frozen=True, slots=True)
class _ResolvedLayout:
    rect: WebWindowRect
    viewport: WebViewportSize
    pixel_size: WebBackingPixelSize
    scale_factor: float
    policy: WebWindowSize | None
    placement: WebWindowPlacement | None
    manual_position: tuple[float, float] | None
    preferred_viewport: WebViewportSize | None


def update_web_window_layout(
    *,
    plugin_id: str,
    client_key: str,
    window_key: str,
    size: WebWindowSize | tuple[int, int] | None = None,
    placement: WebWindowPlacement | None = None,
    edge_resize: bool | None = None,
    environment: WebHostLayoutUpdateEnvironment | None = None,
) -> WebSessionInfo:
    """Update an open Web window's size, fill mode, or placement without reloading."""

    assert_main_thread("WebWindowLayout", "update_web_window_layout")
    if size is None and placement is None:
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, "set_window_layout() requires size or placement.")
    env = WebHostLayoutUpdateEnvironment() if environment is None else environment
    validated_placement = None if placement is None else validate_window_placement(placement)
    validated_size = _validate_size_argument(size, edge_resize=edge_resize)
    active_registry = get_web_window_registry() if env.registry is None else env.registry
    port = GatewayWebHostLayoutUpdatePort() if env.geometry_port is None else env.geometry_port
    record = _require_owned_record(active_registry, plugin_id=plugin_id, client_key=client_key, window_key=window_key)
    if env.reconcile_area:
        active_backend = BlenderWebHostLoopBackend() if env.backend is None else env.backend
        reconcile_current_web_host_area_layout(registry=active_registry, backend=active_backend)
        record = _require_owned_record(
            active_registry, plugin_id=plugin_id, client_key=client_key, window_key=window_key
        )
    record = _settle_window_input_before_layout(active_registry, record)
    session_id = record.session_id
    if session_id is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING,
            f"WebWindow session is missing: {plugin_id}/{window_key}.",
        )
    resolved = _resolve_layout(
        active_registry,
        record,
        size=validated_size,
        placement=validated_placement,
        container_for_area=env.container_for_area or _current_container_rect,
        scale_for_window=env.scale_for_window or current_window_display_scale,
    )
    session = port.update_visible_session_geometry(
        session_id,
        rect=resolved.rect,
        css_viewport_size=resolved.viewport,
        pixel_size=resolved.pixel_size,
        scale_factor=resolved.scale_factor,
    )
    if session.status in _INACTIVE_SESSION_STATUSES:
        raise WebSessionError(
            WebSessionErrorCode.GEOMETRY_UPDATE_FAILED,
            session.message or "Web window layout update did not apply to an active session.",
        )
    return _commit_layout_update(active_registry, port, record=record, resolved=resolved, session=session)


def _commit_layout_update(
    registry: WebWindowRegistry,
    port: WebHostLayoutUpdatePort,
    *,
    record: WebWindowRecord,
    resolved: _ResolvedLayout,
    session: WebSessionInfo,
) -> WebSessionInfo:
    clear_fill_layout_target(session.session_id, record_key=(record.plugin_id, record.window_key))
    if resolved.policy != registry.resize_policy(record):
        registry.set_resize_policy(record, resolved.policy)
    if resolved.preferred_viewport is not None:
        registry.set_preferred_viewport(record, resolved.preferred_viewport)
    registry.begin_resize_layout(record, session, force=session.css_viewport_size != record.viewport)
    registry.update_placement(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        placement=resolved.placement,
        manual_position=resolved.manual_position,
    )
    updated = registry.update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
        manual_position=resolved.manual_position,
    )
    sync_helper_surface_geometry(port, updated, owner_label="WebWindowLayout")
    if not updated.hidden:
        tag_window_area_redraw(updated)
    return session


def _require_owned_record(
    registry: WebWindowRegistry,
    *,
    plugin_id: str,
    client_key: str,
    window_key: str,
) -> WebWindowRecord:
    record = registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_NOT_REGISTERED,
            f"WebWindow is not registered: {plugin_id}/{window_key}.",
        )
    if record.client_key != client_key:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_CLIENT_MISMATCH,
            f"WebWindow belongs to another Nexus Web client: {plugin_id}/{window_key}.",
        )
    if record.session_id is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING,
            f"WebWindow session is missing: {plugin_id}/{window_key}.",
        )
    return record


def _settle_window_input_before_layout(registry: WebWindowRegistry, record: WebWindowRecord) -> WebWindowRecord:
    pointer_state = get_web_host_pointer_state()
    owner = pointer_state.active_owner
    if (
        owner is not None
        and owner.session_id == record.session_id
        and owner.kind in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}
    ):
        settle_web_host_record_input(record, registry=registry, state=pointer_state, preserve_focus=True)
    flush_pending_web_pointer_ordering_barrier(pointer_state, registry=registry)
    refreshed = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
    if refreshed is None or refreshed.session_id is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING,
            f"WebWindow session is missing: {record.plugin_id}/{record.window_key}.",
        )
    return refreshed


def _validate_size_argument(
    size: WebWindowSize | tuple[int, int] | None,
    *,
    edge_resize: bool | None,
) -> WebWindowSize | tuple[int, int] | None:
    if size is None:
        return None
    if isinstance(size, WebWindowSize):
        validated = validate_window_size(size)
        if edge_resize is not None and (type(edge_resize) is not bool or edge_resize != validated.resizable):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SIZE,
                "Window edge resize intent must match its size declaration.",
            )
        return validated
    width, height = validate_integer_pair(size, label="set_window_layout.size", owner="WebWindow")
    if width * height > MAX_WEB_WINDOW_AREA:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            f"Web window area must be at most {MAX_WEB_WINDOW_AREA} pixels, got {width * height}.",
        )
    return (width, height)


def _resolve_layout(
    registry: WebWindowRegistry,
    record: WebWindowRecord,
    *,
    size: WebWindowSize | tuple[int, int] | None,
    placement: WebWindowPlacement | None,
    container_for_area: Callable[[WebHostAreaKey], WebTitlebarContainerRect | None],
    scale_for_window: Callable[[int | None], float | None],
) -> _ResolvedLayout:
    scale = effective_window_display_scale(record, scale_for_window)
    container = None if record.area_key is None else container_for_area(record.area_key)
    current_policy = registry.resize_policy(record)
    if isinstance(size, WebWindowSize):
        if size.fill_area is True:
            return _resolve_fill_layout(record, size, placement=placement, scale=scale, container=container)
        return _resolve_declared_floating_layout(record, size, placement=placement, scale=scale, container=container)
    if is_fill_area_policy(current_policy):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "Cannot apply tuple size or placement to a window_fill() window; pass web.window_size(...) first.",
        )
    if isinstance(size, tuple):
        return _resolve_tuple_size_layout(
            record, current_policy, size, placement=placement, scale=scale, container=container
        )
    assert placement is not None
    return _resolve_placement_only_layout(record, current_policy, placement, scale=scale, container=container)


def _resolve_fill_layout(
    record: WebWindowRecord,
    size: WebWindowSize,
    *,
    placement: WebWindowPlacement | None,
    scale: float,
    container: WebTitlebarContainerRect | None,
) -> _ResolvedLayout:
    if placement is not None:
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, "window_fill() cannot be combined with placement.")
    policy = replace(size, resizable=False)
    geometry = fill_window_geometry(policy, scale_factor=scale, container=container, area_key=record.area_key)
    if geometry is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
            "A window_fill() window requires an available target editor region.",
        )
    rect, viewport = geometry
    pixels = expected_web_window_pixel_size(viewport, scale)
    return _ResolvedLayout(rect, viewport, pixels, scale, policy, None, None, None)


def _resolve_declared_floating_layout(
    record: WebWindowRecord,
    size: WebWindowSize,
    *,
    placement: WebWindowPlacement | None,
    scale: float,
    container: WebTitlebarContainerRect | None,
) -> _ResolvedLayout:
    effective_placement = placement if placement is not None else record.placement
    validate_auto_fit_placement(size, effective_placement)
    policy = (
        size
        if (
            size.resizable
            or size.auto_fit
            or size.avoid_side_panels is not None
            or size.minimum is not None
            or size.maximum is not None
        )
        else None
    )
    preferred = WebViewportSize(*size.initial)
    if size.auto_fit:
        if container is None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
                "An auto-fit window requires an available target editor region.",
            )
        usable = resize_container_for_area(record.area_key, container, size)
        fitted = fit_window_geometry(record, size, preferred, scale_factor=scale, container=usable)
        if fitted is None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
                "An auto-fit window requires an available target editor region.",
            )
        _, viewport = fitted
    else:
        viewport = preferred
    pixels = expected_web_window_pixel_size(viewport, scale)
    rect, manual_position = _resolve_floating_rect(
        record,
        pixels=pixels,
        policy=policy,
        placement=placement,
        effective_placement=effective_placement,
        container=container,
        scale=scale,
    )
    return _ResolvedLayout(rect, viewport, pixels, scale, policy, effective_placement, manual_position, preferred)


def _resolve_tuple_size_layout(
    record: WebWindowRecord,
    policy: WebWindowSize | None,
    size: tuple[int, int],
    *,
    placement: WebWindowPlacement | None,
    scale: float,
    container: WebTitlebarContainerRect | None,
) -> _ResolvedLayout:
    _validate_tuple_against_bounds(size, policy)
    effective_placement = placement if placement is not None else record.placement
    if policy is not None:
        validate_auto_fit_placement(policy, effective_placement)
    preferred = WebViewportSize(size[0], size[1])
    if policy is not None and policy.auto_fit and container is not None:
        usable = resize_container_for_area(record.area_key, container, policy)
        fitted = fit_window_geometry(record, policy, preferred, scale_factor=scale, container=usable)
        viewport = preferred if fitted is None else fitted[1]
    else:
        viewport = preferred
    pixels = expected_web_window_pixel_size(viewport, scale)
    rect, manual_position = _resolve_floating_rect(
        record,
        pixels=pixels,
        policy=policy,
        placement=placement,
        effective_placement=effective_placement,
        container=container,
        scale=scale,
    )
    return _ResolvedLayout(rect, viewport, pixels, scale, policy, effective_placement, manual_position, preferred)


def _resolve_placement_only_layout(
    record: WebWindowRecord,
    policy: WebWindowSize | None,
    placement: WebWindowPlacement,
    *,
    scale: float,
    container: WebTitlebarContainerRect | None,
) -> _ResolvedLayout:
    if policy is not None:
        validate_auto_fit_placement(policy, placement)
    viewport = record.viewport
    pixels = expected_web_window_pixel_size(viewport, scale)
    rect, manual_position = _resolve_floating_rect(
        record,
        pixels=pixels,
        policy=policy,
        placement=placement,
        effective_placement=placement,
        container=container,
        scale=scale,
    )
    return _ResolvedLayout(rect, viewport, pixels, scale, policy, placement, manual_position, None)


def _validate_tuple_against_bounds(size: tuple[int, int], policy: WebWindowSize | None) -> None:
    if policy is None:
        return
    if policy.minimum is not None and (size[0] < policy.minimum[0] or size[1] < policy.minimum[1]):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "set_window_layout() size must be at least the window minimum size.",
        )
    if policy.maximum is not None and (size[0] > policy.maximum[0] or size[1] > policy.maximum[1]):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "set_window_layout() size must not exceed the window maximum size.",
        )


def _resolve_floating_rect(
    record: WebWindowRecord,
    *,
    pixels: WebBackingPixelSize,
    policy: WebWindowSize | None,
    placement: WebWindowPlacement | None,
    effective_placement: WebWindowPlacement | None,
    container: WebTitlebarContainerRect | None,
    scale: float,
) -> tuple[WebWindowRect, tuple[float, float] | None]:
    constrained = effective_placement is None or effective_placement.overflow == "shift"
    usable: WebTitlebarContainerRect | None
    if placement is not None:
        if container is None:
            if placement.mode == "position" and placement.position is not None:
                x, y = round(placement.position[0]), round(placement.position[1])
                return WebWindowRect(x, y, pixels.width, pixels.height), (float(x), float(y))
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_CONTAINER,
                "Relative window_placement() requires an available target editor region.",
            )
        usable = resize_container_for_area(record.area_key, container, policy) if constrained else container
        resolved = resolve_web_window_placement(
            container_rect=usable if policy is not None and policy.avoid_side_panels is True else container,
            window_size=(float(pixels.width), float(pixels.height)),
            placement=placement,
        )
        rect = resolved.rect
        manual_position = resolved.manual_position
    else:
        # Preserve top-left anchor while changing dimensions in place.
        rect = WebWindowRect(
            x=record.rect.x,
            y=record.rect.y + record.rect.height - pixels.height,
            width=pixels.width,
            height=pixels.height,
        )
        manual_position = (float(rect.x), float(rect.y))
        usable = None if container is None else resize_container_for_area(record.area_key, container, policy)
    if constrained and container is not None and usable is not None and has_horizontal_recovery(policy):
        temp = replace(record, placement=effective_placement, scale_factor=scale)
        rect = recover_record_position(temp, rect=rect, container_rect=usable, resize_policy=policy)
        manual_position = (float(rect.x), float(rect.y))
    return rect, manual_position


__all__ = [
    "GatewayWebHostLayoutUpdatePort",
    "WebHostLayoutUpdateEnvironment",
    "WebHostLayoutUpdatePort",
    "update_web_window_layout",
]
