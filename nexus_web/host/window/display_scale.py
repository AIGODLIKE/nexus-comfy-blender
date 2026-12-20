"""Keep auto-scaled Web windows in sync with their display's scale.

A slow host timer compares each auto-scaled window's session scale with the
current truth for the window's display (interface-scale preference x the
display's OS scale). When the user changes Blender's interface scale or drags
the Blender window onto a display with a different scale, the affected Web
windows are rebuilt through the ordinary geometry-update path so the backing
texture stays 1:1 with the framebuffer.

Automatic windows, including official demos, have one scale writer here.
Opt-in viewport fitting shares this watcher and retains the preferred size
while adapting the actual viewport to the available editor space.
Callers may supply a dimensionless multiplier; they must not derive another
display scale or run a competing geometry-update loop. Explicit fixed-scale
plans remain outside automatic display following.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ...contracts.errors import WebSessionError, WebSessionErrorCode, ignore_exception
from ...contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ...contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect
from ...runtime.geometry import expected_web_window_pixel_size
from .registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry

DISPLAY_SCALE_WATCH_INTERVAL_SECONDS = 0.5
# A display switch arrives as a burst while Blender re-evaluates window DPI,
# and every rescale costs a helper surface resize plus one frame of latency.
# Requiring the drift to hold steady briefly turns the burst into one rescale.
DISPLAY_SCALE_SETTLE_SECONDS = 0.4
DISPLAY_SCALE_EPSILON = 1e-3


class WebHostDisplayScaleGeometryPort(Protocol):
    """Geometry-update port so the watcher is testable without a runtime."""

    def update_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
    ) -> WebSessionInfo: ...


class GatewayWebHostDisplayScaleGeometryPort:
    """Default port backed by ``nexus_web.runtime.gateway``."""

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


@dataclass(frozen=True, slots=True)
class _PendingDisplayScale:
    target_scale: float
    first_seen_monotonic: float
    rect: WebWindowRect
    viewport: WebViewportSize


def _new_pending_display_scales() -> dict[str, _PendingDisplayScale]:
    return {}


def _new_scale_multipliers() -> dict[str, float]:
    return {}


@dataclass(slots=True)
class WebHostDisplayScaleState:
    """Timer bookkeeping for the display-scale watcher."""

    timer_registered: bool = False
    timer_callback: Callable[[], float | None] | None = None
    pending: dict[str, _PendingDisplayScale] = field(default_factory=_new_pending_display_scales)
    multipliers: dict[str, float] = field(default_factory=_new_scale_multipliers)


_process_display_scale_state = WebHostDisplayScaleState()


def validate_display_scale_multiplier(multiplier: float) -> None:
    if isinstance(multiplier, bool) or not math.isfinite(multiplier) or multiplier <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
            "WebWindow display scale multiplier must be a positive finite number.",
        )


def set_web_window_scale_multiplier(
    *,
    registry: WebWindowRegistry,
    session_id: str,
    multiplier: float,
    state: WebHostDisplayScaleState | None = None,
) -> None:
    """Store owner-local intent without changing cross-copy window record fields."""

    validate_display_scale_multiplier(multiplier)
    record = next((item for item in registry.list_records() if item.session_id == session_id), None)
    if record is None:
        raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web session was not found.")
    if not record.auto_display_scale:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
            "A fixed-scale Web window cannot accept an automatic scale multiplier.",
        )
    active_state = _process_display_scale_state if state is None else state
    if multiplier == 1.0:
        active_state.multipliers.pop(session_id, None)
    else:
        active_state.multipliers[session_id] = multiplier
    ensure_web_host_display_scale_watcher(state=active_state)


def display_scale_multiplier_for_session(
    session_id: str,
    *,
    state: WebHostDisplayScaleState | None = None,
) -> float:
    """Return the active display-scale multiplier for ``session_id``."""

    active_state = _process_display_scale_state if state is None else state
    return active_state.multipliers.get(session_id, 1.0)


def multiplied_display_scale(display_scale: float, multiplier: float) -> float:
    """Use the same scale composition for the first frame and later updates."""

    validate_display_scale_multiplier(multiplier)
    scale = display_scale * multiplier
    if not math.isfinite(scale) or scale <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN, "WebWindow display scale must be positive and finite."
        )
    return scale


def sync_auto_display_scale_windows(
    *,
    registry: WebWindowRegistry,
    scale_for_window: Callable[[int | None], float | None],
    geometry_port: WebHostDisplayScaleGeometryPort,
    pending: dict[str, _PendingDisplayScale],
    now_monotonic: float,
    settle_seconds: float = DISPLAY_SCALE_SETTLE_SECONDS,
    multipliers: dict[str, float] | None = None,
) -> int:
    """Run one watcher pass and return how many sessions were rescaled."""

    active_multipliers = {} if multipliers is None else multipliers
    updates = 0
    live_session_ids: set[str] = set()
    for record in registry.list_records():
        session_id = record.session_id
        if session_id is None or not record.auto_display_scale:
            continue
        live_session_ids.add(session_id)
        candidate = _changed_display_target(registry, record, scale_for_window, active_multipliers.get(session_id, 1.0))
        if candidate is None:
            pending.pop(session_id, None)
            continue
        target, rect, viewport = candidate
        entry = pending.get(session_id)
        if not _pending_matches(entry, target, rect, viewport):
            pending[session_id] = _PendingDisplayScale(target, now_monotonic, rect, viewport)
            continue
        assert entry is not None
        if now_monotonic - entry.first_seen_monotonic < settle_seconds:
            continue
        applied = _apply_display_scale_update(
            registry=registry,
            geometry_port=geometry_port,
            record=record,
            session_id=session_id,
            target=target,
        )
        updates += int(applied)
        pending.pop(session_id, None)
    pending_keys = pending.keys() - live_session_ids
    for stale_session_id in pending_keys:
        pending.pop(stale_session_id)
    multiplier_keys = active_multipliers.keys() - live_session_ids
    for stale_session_id in multiplier_keys:
        active_multipliers.pop(stale_session_id)
    return updates


def _pending_matches(
    entry: _PendingDisplayScale | None, scale: float, rect: WebWindowRect, viewport: WebViewportSize
) -> bool:
    return (
        entry is not None
        and abs(entry.target_scale - scale) <= DISPLAY_SCALE_EPSILON
        and entry.rect == rect
        and entry.viewport == viewport
    )


def _changed_display_target(
    registry: WebWindowRegistry,
    record: WebWindowRecord,
    scale_for_window: Callable[[int | None], float | None],
    multiplier: float,
) -> tuple[float, WebWindowRect, WebViewportSize] | None:
    policy = registry.resize_policy(record)
    if record.hidden and policy is not None and (policy.auto_fit or policy.fill_area is True):
        return None
    target = scale_for_window(None if record.area_key is None else record.area_key.window_pointer)
    if target is None or not math.isfinite(target) or target <= 0.0:
        return None
    target = multiplied_display_scale(target, multiplier)
    if abs(target - record.scale_factor) <= DISPLAY_SCALE_EPSILON:
        target = record.scale_factor
    geometry = _target_geometry(registry, record, target)
    if geometry is None:
        return None
    rect, viewport = geometry
    if (
        abs(target - record.scale_factor) <= DISPLAY_SCALE_EPSILON
        and viewport == record.viewport
        and rect == record.rect
    ):
        return None
    return target, rect, viewport


def _target_geometry(
    registry: WebWindowRegistry, record: WebWindowRecord, scale: float
) -> tuple[WebWindowRect, WebViewportSize] | None:
    policy = registry.resize_policy(record)
    if policy is not None and policy.fill_area is True:
        from .fill_layout import fill_window_geometry
        from .titlebar_recovery import _current_container_rect

        container = None if record.area_key is None else _current_container_rect(record.area_key)
        return fill_window_geometry(policy, scale_factor=scale, container=container, area_key=record.area_key)
    if policy is not None and policy.auto_fit:
        from .placement import fit_window_geometry
        from .titlebar_recovery import record_recovery_container

        container = record_recovery_container(record, resize_policy=policy)
        return fit_window_geometry(
            record, policy, registry.preferred_viewport(record), scale_factor=scale, container=container
        )
    pixels = expected_web_window_pixel_size(record.viewport, scale)
    return WebWindowRect(record.rect.x, record.rect.y, pixels.width, pixels.height), record.viewport


def _apply_display_scale_update(
    *,
    registry: WebWindowRegistry,
    geometry_port: WebHostDisplayScaleGeometryPort,
    record: WebWindowRecord,
    session_id: str,
    target: float,
) -> bool:
    from ..input.pointer import get_web_host_pointer_state
    from ..input.pointer.scheduling import flush_pending_web_pointer_ordering_barrier
    from ..input.pointer.types import PointerSequenceOwnerKind

    owner = get_web_host_pointer_state().active_owner
    policy = registry.resize_policy(record)
    if (
        policy is not None
        and policy.auto_fit
        and owner is not None
        and owner.session_id == session_id
        and owner.kind in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}
    ):
        return False
    flush_pending_web_pointer_ordering_barrier(
        get_web_host_pointer_state(),
        registry=registry,
    )
    # The ordering barrier may apply a queued drag. Rescale its current position.
    current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
    if current is None or current.session_id != session_id or not current.auto_display_scale:
        return False
    if isinstance(geometry_port, GatewayWebHostDisplayScaleGeometryPort):
        from ...runtime.gateway.sessions import visible_resize_pending

        if visible_resize_pending(session_id):
            return False
    record = current
    geometry = _target_geometry(registry, record, target)
    if geometry is None:
        return False
    rect, viewport = geometry
    pixel_size = expected_web_window_pixel_size(viewport, target)
    try:
        session = geometry_port.update_visible_session_geometry(
            session_id,
            rect=rect,
            css_viewport_size=viewport,
            pixel_size=pixel_size,
            scale_factor=target,
        )
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostDisplayScale",
            exc,
            "failed to rescale Web window for display change",
            throttle_key="WebHostDisplayScale:update_geometry",
        )
        return False
    if not _session_matches_rescale(
        session,
        rect=rect,
        css_viewport_size=viewport,
        pixel_size=pixel_size,
        scale_factor=target,
    ):
        ignore_exception(
            "WebHostDisplayScale",
            WebSessionError(
                WebSessionErrorCode.GEOMETRY_UPDATE_FAILED,
                "Web display-scale update did not apply to the target session.",
            ),
            "failed to rescale Web window for display change",
            throttle_key=f"WebHostDisplayScale:update_geometry_result:{session_id}",
        )
        return False
    registry.begin_resize_layout(record, session, force=viewport != record.viewport)
    updated = registry.update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=rect,
        pixel_size=pixel_size,
        scale_factor=target,
        viewport=viewport,
    )
    if isinstance(geometry_port, GatewayWebHostDisplayScaleGeometryPort):
        from ..input.pointer.runtime import GatewayWebHostPointerPort
        from .surface_geometry import sync_helper_surface_geometry

        sync_helper_surface_geometry(GatewayWebHostPointerPort(), updated, owner_label="WebHostDisplayScale")
    return True


def restore_auto_fit_window(record: WebWindowRecord) -> WebWindowRecord:
    from ...backend import current_web_window_display_scale

    registry = get_web_window_registry()
    scale = current_web_window_display_scale(
        window_pointer=None if record.area_key is None else record.area_key.window_pointer
    )
    if record.session_id is None:
        return record
    target = multiplied_display_scale(scale, _process_display_scale_state.multipliers.get(record.session_id, 1.0))
    if not _apply_display_scale_update(
        registry=registry,
        geometry_port=GatewayWebHostDisplayScaleGeometryPort(),
        record=record,
        session_id=record.session_id,
        target=target,
    ):
        raise WebSessionError(
            WebSessionErrorCode.GEOMETRY_UPDATE_FAILED, "The hidden auto-fit window could not be restored."
        )
    return registry.get(plugin_id=record.plugin_id, window_key=record.window_key) or record


def _session_matches_rescale(
    session: WebSessionInfo,
    *,
    rect: WebWindowRect,
    css_viewport_size: WebViewportSize,
    pixel_size: WebBackingPixelSize,
    scale_factor: float,
) -> bool:
    return (
        session.status not in _INACTIVE_SESSION_STATUSES
        and session.rect == rect
        and session.css_viewport_size == css_viewport_size
        and session.pixel_size == pixel_size
        and abs(session.scale_factor - scale_factor) <= DISPLAY_SCALE_EPSILON
    )


def ensure_web_host_display_scale_watcher(*, state: WebHostDisplayScaleState | None = None) -> None:
    """Install the watcher timer if it is not already running."""

    active_state = _process_display_scale_state if state is None else state
    from ...backend import is_timer_registered, register_timer

    if active_state.timer_registered and active_state.timer_callback is not None:
        try:
            if is_timer_registered(active_state.timer_callback):
                return
        except RuntimeError:
            return
        # Blender dropped the non-persistent timer (e.g. across file load);
        # fall through and register a fresh callback.
        active_state.timer_registered = False
        active_state.timer_callback = None

    def _tick() -> float | None:
        return _display_scale_timer_tick(active_state)

    try:
        register_timer(_tick, first_interval=DISPLAY_SCALE_WATCH_INTERVAL_SECONDS, persistent=False)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDisplayScale",
            exc,
            "failed to register Web host display scale watcher timer",
            throttle_key="WebHostDisplayScale:register_timer",
        )
        return
    active_state.timer_registered = True
    active_state.timer_callback = _tick


def uninstall_web_host_display_scale_watcher(*, state: WebHostDisplayScaleState | None = None) -> None:
    """Remove the watcher timer and drop pending sync bookkeeping."""

    active_state = _process_display_scale_state if state is None else state
    callback = active_state.timer_callback
    active_state.pending.clear()
    active_state.multipliers.clear()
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
            "WebHostDisplayScale",
            exc,
            "failed to unregister Web host display scale watcher timer",
            throttle_key="WebHostDisplayScale:unregister_timer",
        )


def _display_scale_timer_tick(state: WebHostDisplayScaleState) -> float | None:
    registry = get_web_window_registry()
    if not _has_auto_scale_records(registry):
        # Self-terminate on idle; opening the next auto-scaled window
        # re-installs the timer.
        state.timer_registered = False
        state.timer_callback = None
        state.pending.clear()
        state.multipliers.clear()
        return None
    from ...backend import current_web_window_display_scale

    def _scale_for_window(window_pointer: int | None) -> float | None:
        return current_web_window_display_scale(window_pointer=window_pointer)

    sync_auto_display_scale_windows(
        registry=registry,
        scale_for_window=_scale_for_window,
        geometry_port=GatewayWebHostDisplayScaleGeometryPort(),
        pending=state.pending,
        multipliers=state.multipliers,
        now_monotonic=time.monotonic(),
    )
    return DISPLAY_SCALE_WATCH_INTERVAL_SECONDS


def _has_auto_scale_records(registry: WebWindowRegistry) -> bool:
    return any(record.auto_display_scale and record.session_id is not None for record in registry.list_records())


__all__ = [
    "DISPLAY_SCALE_EPSILON",
    "DISPLAY_SCALE_SETTLE_SECONDS",
    "DISPLAY_SCALE_WATCH_INTERVAL_SECONDS",
    "GatewayWebHostDisplayScaleGeometryPort",
    "WebHostDisplayScaleGeometryPort",
    "WebHostDisplayScaleState",
    "display_scale_multiplier_for_session",
    "ensure_web_host_display_scale_watcher",
    "sync_auto_display_scale_windows",
    "uninstall_web_host_display_scale_watcher",
]
