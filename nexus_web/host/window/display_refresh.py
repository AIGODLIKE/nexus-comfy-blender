"""Per-window display refresh lookup and helper-surface synchronization."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ...backend.viewport.display import normalize_display_refresh_hz, web_frame_rate_for_refresh_hz
from ...contracts.availability import WebHelperStatus
from ...contracts.errors import WebSessionError, ignore_exception
from ...contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ...contracts.types import WebSurfaceScreenGeometry
from .._port_helpers import active_session_by_id
from .registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .surface_geometry.sync import WebHostSurfaceGeometryPort, sync_helper_surface_geometry

DISPLAY_REFRESH_WATCH_INTERVAL_SECONDS = 0.25
DISPLAY_REFRESH_STABLE_SAMPLES = 2
DISPLAY_REFRESH_EPSILON_HZ = 0.5


class WebHostDisplayRefreshBackend(Protocol):
    def current_display_refresh_hz(self, *, area_key: WebHostAreaKey | None = None) -> float | None: ...


class WebHostDisplayRefreshPort(Protocol):
    """Surface-update port so the watcher is testable without a runtime."""

    def update_visible_session_frame_rate(
        self,
        session_id: str,
        *,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebSessionInfo: ...


class _DisplaySurfacePort(WebHostSurfaceGeometryPort, Protocol):
    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


class GatewayWebHostDisplayRefreshPort:
    """Default port backed by the internal runtime gateway."""

    def update_visible_session_frame_rate(
        self,
        session_id: str,
        *,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebSessionInfo:
        from ...runtime.gateway.sessions import update_visible_session_frame_rate

        return update_visible_session_frame_rate(
            session_id,
            display_refresh_hz=display_refresh_hz,
            cef_target_fps=cef_target_fps,
        )


@dataclass(frozen=True, slots=True)
class _PendingDisplayRefresh:
    display_refresh_hz: float | None
    cef_target_fps: int
    stable_samples: int


@dataclass(frozen=True, slots=True)
class _SurfaceGeometrySnapshot:
    connection_epoch: int
    geometry: WebSurfaceScreenGeometry


@dataclass(frozen=True, slots=True)
class _PendingSurfaceGeometry:
    snapshot: _SurfaceGeometrySnapshot
    stable_samples: int


def _new_pending_display_refreshes() -> dict[str, _PendingDisplayRefresh]:
    return {}


def _new_pending_surface_geometries() -> dict[str, _PendingSurfaceGeometry]:
    return {}


def _new_applied_surface_geometries() -> dict[str, _SurfaceGeometrySnapshot]:
    return {}


@dataclass(slots=True)
class WebHostDisplayRefreshState:
    """Timer bookkeeping for the per-window refresh watcher."""

    timer_registered: bool = False
    timer_callback: Callable[[], float | None] | None = None
    pending: dict[str, _PendingDisplayRefresh] = field(default_factory=_new_pending_display_refreshes)
    pending_geometry: dict[str, _PendingSurfaceGeometry] = field(default_factory=_new_pending_surface_geometries)
    applied_geometry: dict[str, _SurfaceGeometrySnapshot] = field(default_factory=_new_applied_surface_geometries)


_process_display_refresh_state = WebHostDisplayRefreshState()


def web_host_display_refresh_hz(
    backend: WebHostDisplayRefreshBackend | None,
    *,
    area_key: WebHostAreaKey | None,
) -> float | None:
    if backend is None:
        return None
    try:
        return backend.current_display_refresh_hz(area_key=area_key)
    except (RuntimeError, TypeError, ValueError) as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to query display refresh rate",
            throttle_key="WebHostDrawLoop:display_refresh",
        )
        return None


def sync_display_refresh_windows(
    *,
    registry: WebWindowRegistry,
    refresh_for_window: Callable[[int | None], float | None],
    frame_rate_port: WebHostDisplayRefreshPort,
    pending: dict[str, _PendingDisplayRefresh],
    stable_samples: int = DISPLAY_REFRESH_STABLE_SAMPLES,
) -> int:
    """Run one watcher pass and return how many surfaces were updated."""

    updates = 0
    live_session_ids: set[str] = set()
    for record in registry.list_records():
        session_id = record.session_id
        if session_id is None:
            continue
        live_session_ids.add(session_id)
        window_pointer = None if record.area_key is None else record.area_key.window_pointer
        refresh_hz = _valid_refresh_hz(refresh_for_window(window_pointer))
        cef_target_fps = web_frame_rate_for_refresh_hz(refresh_hz)
        if _record_matches_target(record, refresh_hz=refresh_hz, cef_target_fps=cef_target_fps):
            pending.pop(session_id, None)
            continue
        candidate = pending.get(session_id)
        samples = 1
        if candidate is not None and _pending_matches_target(
            candidate,
            refresh_hz=refresh_hz,
            cef_target_fps=cef_target_fps,
        ):
            samples = candidate.stable_samples + 1
        pending[session_id] = _PendingDisplayRefresh(
            display_refresh_hz=refresh_hz,
            cef_target_fps=cef_target_fps,
            stable_samples=samples,
        )
        if samples < stable_samples:
            continue
        if _apply_display_refresh_update(
            registry=registry,
            frame_rate_port=frame_rate_port,
            record=record,
            session_id=session_id,
            refresh_hz=refresh_hz,
            cef_target_fps=cef_target_fps,
        ):
            updates += 1
        pending.pop(session_id, None)
    for stale_session_id in tuple(pending):
        if stale_session_id not in live_session_ids:
            pending.pop(stale_session_id, None)
    return updates


def _sync_display_surface_geometry(
    *,
    registry: WebWindowRegistry,
    state: WebHostDisplayRefreshState,
    geometry_for_record: Callable[[WebWindowRecord], WebSurfaceScreenGeometry | None],
    runtime: _DisplaySurfacePort,
) -> int:
    """Notify settled screen-position changes even at identical DPI and refresh."""

    updates = 0
    live_session_ids: set[str] = set()
    for record in registry.list_records():
        session_id = record.session_id
        if session_id is None:
            continue
        live_session_ids.add(session_id)
        geometry = geometry_for_record(record)
        if geometry is None:
            state.pending_geometry.pop(session_id, None)
            continue
        session = active_session_by_id(runtime, session_id, label="WebHostDisplayRefresh", subject="screen geometry")
        if session is None:
            state.pending_geometry.pop(session_id, None)
            state.applied_geometry.pop(session_id, None)
            continue
        snapshot = _SurfaceGeometrySnapshot(session.connection_epoch, geometry)
        if snapshot == state.applied_geometry.get(session_id):
            state.pending_geometry.pop(session_id, None)
            continue
        previous = state.pending_geometry.get(session_id)
        samples = previous.stable_samples + 1 if previous is not None and previous.snapshot == snapshot else 1
        state.pending_geometry[session_id] = _PendingSurfaceGeometry(snapshot, samples)
        if samples < DISPLAY_REFRESH_STABLE_SAMPLES:
            continue
        result = sync_helper_surface_geometry(runtime, record, owner_label="WebHostDisplayRefresh", geometry=geometry)
        if result is not None and result.status == WebHelperStatus.RUNNING:
            state.applied_geometry[session_id] = snapshot
            state.pending_geometry.pop(session_id, None)
            updates += 1
    for mapping in (state.pending_geometry, state.applied_geometry):
        for session_id in tuple(mapping):
            if session_id not in live_session_ids:
                mapping.pop(session_id, None)
    return updates


def _apply_display_refresh_update(
    *,
    registry: WebWindowRegistry,
    frame_rate_port: WebHostDisplayRefreshPort,
    record: WebWindowRecord,
    session_id: str,
    refresh_hz: float | None,
    cef_target_fps: int,
) -> bool:
    try:
        session = frame_rate_port.update_visible_session_frame_rate(
            session_id,
            display_refresh_hz=refresh_hz,
            cef_target_fps=cef_target_fps,
        )
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostDisplayRefresh",
            exc,
            "failed to update Web surface frame rate for display change",
            throttle_key="WebHostDisplayRefresh:update_frame_rate",
        )
        return False
    if (
        session.status in _INACTIVE_SESSION_STATUSES
        or session.cef_target_fps != cef_target_fps
        or not _refresh_matches(session.display_refresh_hz, refresh_hz)
    ):
        return False
    registry.update_frame_rate(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        display_refresh_hz=refresh_hz,
        cef_target_fps=cef_target_fps,
    )
    return True


def ensure_web_host_display_refresh_watcher(*, state: WebHostDisplayRefreshState | None = None) -> None:
    """Install the per-window refresh watcher timer if needed."""

    active_state = _process_display_refresh_state if state is None else state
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
        return _display_refresh_timer_tick(active_state)

    try:
        register_timer(_tick, first_interval=DISPLAY_REFRESH_WATCH_INTERVAL_SECONDS, persistent=False)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDisplayRefresh",
            exc,
            "failed to register Web host display refresh watcher timer",
            throttle_key="WebHostDisplayRefresh:register_timer",
        )
        return
    active_state.timer_registered = True
    active_state.timer_callback = _tick


def uninstall_web_host_display_refresh_watcher(*, state: WebHostDisplayRefreshState | None = None) -> None:
    """Remove the watcher timer and pending stability samples."""

    active_state = _process_display_refresh_state if state is None else state
    callback = active_state.timer_callback
    active_state.pending.clear()
    active_state.pending_geometry.clear()
    active_state.applied_geometry.clear()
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
            "WebHostDisplayRefresh",
            exc,
            "failed to unregister Web host display refresh watcher timer",
            throttle_key="WebHostDisplayRefresh:unregister_timer",
        )


def _display_refresh_timer_tick(state: WebHostDisplayRefreshState) -> float | None:
    registry = get_web_window_registry()
    if not any(record.session_id is not None for record in registry.list_records()):
        state.timer_registered = False
        state.timer_callback = None
        state.pending.clear()
        state.pending_geometry.clear()
        state.applied_geometry.clear()
        return None
    from ...backend import current_display_refresh_hz

    sync_display_refresh_windows(
        registry=registry,
        refresh_for_window=lambda window_pointer: current_display_refresh_hz(window_pointer=window_pointer),
        frame_rate_port=GatewayWebHostDisplayRefreshPort(),
        pending=state.pending,
    )
    from ..input.pointer.runtime import GatewayWebHostPointerPort
    from .surface_geometry.geometry import observed_helper_surface_geometry_for_record

    _sync_display_surface_geometry(
        registry=registry,
        state=state,
        geometry_for_record=observed_helper_surface_geometry_for_record,
        runtime=GatewayWebHostPointerPort(),
    )
    return DISPLAY_REFRESH_WATCH_INTERVAL_SECONDS


def _valid_refresh_hz(value: float | None) -> float | None:
    return normalize_display_refresh_hz(value)


def _refresh_matches(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return left is right
    return abs(left - right) <= DISPLAY_REFRESH_EPSILON_HZ


def _record_matches_target(
    record: WebWindowRecord,
    *,
    refresh_hz: float | None,
    cef_target_fps: int,
) -> bool:
    return record.cef_target_fps == cef_target_fps and _refresh_matches(
        record.display_refresh_hz,
        refresh_hz,
    )


def _pending_matches_target(
    pending: _PendingDisplayRefresh,
    *,
    refresh_hz: float | None,
    cef_target_fps: int,
) -> bool:
    return pending.cef_target_fps == cef_target_fps and _refresh_matches(
        pending.display_refresh_hz,
        refresh_hz,
    )


__all__ = [
    "DISPLAY_REFRESH_EPSILON_HZ",
    "DISPLAY_REFRESH_STABLE_SAMPLES",
    "DISPLAY_REFRESH_WATCH_INTERVAL_SECONDS",
    "GatewayWebHostDisplayRefreshPort",
    "WebHostDisplayRefreshBackend",
    "WebHostDisplayRefreshPort",
    "WebHostDisplayRefreshState",
    "ensure_web_host_display_refresh_watcher",
    "sync_display_refresh_windows",
    "uninstall_web_host_display_refresh_watcher",
    "web_host_display_refresh_hz",
]
