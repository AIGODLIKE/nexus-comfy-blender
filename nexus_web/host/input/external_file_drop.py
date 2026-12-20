"""Host-owned Blender external file drop port, fallback, and native suppression."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ...contracts.session import WebSessionStatus
from ..window.registry import WebHostAreaKey, WebWindowRecord, get_web_window_registry
from . import external_files as _external_files
from .external_files import ExternalFileDropTarget, record_accepts_external_file_drop
from .pointer.state import get_web_host_pointer_state

if TYPE_CHECKING:
    from ...backend.resource_io.external_file_drop import ExternalFileDropAreaPoint, ExternalFileDropProbe

_DROP_TARGET_CACHE_SECONDS = 8.0
_RECENT_WEB_DROP_SUPPRESSION_SECONDS = 2.0
_SAME_TARGET_POINT_TOLERANCE_PX = 16.0


@dataclass(frozen=True, slots=True)
class _CachedDropTarget:
    plugin_id: str
    window_key: str
    area_key: WebHostAreaKey | None
    rect: tuple[float, float, float, float] | None
    area_point: tuple[float, float] | None
    session_id: str
    surface_id: str
    document_id: str
    connection_epoch: int
    client_point: tuple[float, float]
    monotonic: float


@dataclass(frozen=True, slots=True)
class _ResolvedDropTarget:
    target: ExternalFileDropTarget
    area_key: WebHostAreaKey | None
    area_point: tuple[float, float] | None
    evidence_monotonic: float


@dataclass(frozen=True, slots=True)
class _RecentWebDropSuppression:
    area_key: WebHostAreaKey
    rect: tuple[float, float, float, float] | None
    area_point: tuple[float, float] | None
    monotonic: float


_last_drop_target: _CachedDropTarget | None = None
_recent_web_drop_suppression: _RecentWebDropSuppression | None = None


class BlenderExternalFileDropPort:
    """Host-owned target selection, validation, cache, and dispatch port."""

    def poll_drop(self, *, probe: ExternalFileDropProbe) -> bool:
        resolved = _resolve_drop_target(probe)
        if resolved is None:
            _clear_pending_drop_target()
            return False
        _cache_drop_target(
            resolved.target,
            area_key=resolved.area_key,
            area_point=resolved.area_point,
            monotonic=resolved.evidence_monotonic,
        )
        return True

    def should_suppress_native_drop(self, *, probe: ExternalFileDropProbe) -> bool:
        resolved = _resolve_drop_target(probe)
        if resolved is not None:
            return True
        if probe.blocked_by_blender_ui or probe.coordinates_available:
            _clear_pending_drop_target()
        return _matches_recent_web_drop_suppression(probe)

    def dispatch_drop(self, *, paths: tuple[Path, ...]) -> bool:
        cached = _last_drop_target
        target = _cached_drop_target()
        _clear_pending_drop_target()
        if target is None or not paths:
            return False
        result = _external_files.dispatch_external_file_import(
            record=target.record,
            session=target.session,
            paths=paths,
            source="drop",
            client_point=target.client_point,
        )
        if result.targeted:
            _record_recent_web_drop_suppression(target, cached=cached)
        return result.targeted

    def clear(self) -> None:
        clear_external_file_drop_state()


def new_blender_external_file_drop_port() -> BlenderExternalFileDropPort:
    return BlenderExternalFileDropPort()


def clear_external_file_drop_state() -> None:
    global _last_drop_target, _recent_web_drop_suppression
    _last_drop_target = None
    _recent_web_drop_suppression = None


def _clear_pending_drop_target() -> None:
    global _last_drop_target
    _last_drop_target = None


def _resolve_drop_target(probe: ExternalFileDropProbe) -> _ResolvedDropTarget | None:
    if probe.blocked_by_blender_ui:
        return None
    if probe.coordinates_available:
        point = probe.point
        if point is None or point.over_blocking_panel:
            return None
        target = _target_at_backend_point(point)
        if target is None:
            return None
        area_key = WebHostAreaKey(window_pointer=point.window_pointer, area_pointer=point.area_pointer)
        return _ResolvedDropTarget(
            target=target,
            area_key=area_key,
            area_point=(point.x, point.y),
            evidence_monotonic=time.monotonic(),
        )
    return _fallback_drop_target(probe)


def _target_at_backend_point(point: ExternalFileDropAreaPoint) -> ExternalFileDropTarget | None:
    return _external_files.external_file_drop_target_at_area_point(
        area_key=WebHostAreaKey(window_pointer=point.window_pointer, area_pointer=point.area_pointer),
        x=point.x,
        y=point.y,
    )


def _fallback_drop_target(probe: ExternalFileDropProbe) -> _ResolvedDropTarget | None:
    if probe.non_bindable_area or probe.window_pointer is None:
        return None
    state = get_web_host_pointer_state()
    now = time.monotonic()
    return (
        _cached_drop_target_for_probe(probe, state=state, now=now)
        or _last_pointer_drop_target(probe, state=state, now=now)
        or _hovered_window_drop_target(probe, state=state, now=now)
    )


def _probe_matches_area_key(probe: ExternalFileDropProbe, area_key: WebHostAreaKey) -> bool:
    if probe.non_bindable_area or probe.window_pointer is None or probe.window_pointer != area_key.window_pointer:
        return False
    return probe.area_pointer is None or probe.area_pointer == area_key.area_pointer


def _monotonic_value(value: object) -> float | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return float(value)


def _recent_pointer_monotonic(state: object, *, now: float) -> float | None:
    timestamp = _monotonic_value(getattr(state, "last_event_monotonic", None))
    if timestamp is None:
        return None
    age = now - timestamp
    return timestamp if 0.0 <= age <= _DROP_TARGET_CACHE_SECONDS else None


def _cached_drop_target_for_probe(
    probe: ExternalFileDropProbe,
    *,
    state: object,
    now: float,
) -> _ResolvedDropTarget | None:
    cached = _last_drop_target
    if cached is None or cached.area_key is None or not _probe_matches_area_key(probe, cached.area_key):
        return None
    pointer_ts = _monotonic_value(getattr(state, "last_event_monotonic", None))
    if pointer_ts is not None and pointer_ts > cached.monotonic:
        return None
    if now - cached.monotonic > _DROP_TARGET_CACHE_SECONDS:
        return None
    target = _cached_drop_target()
    if target is None:
        return None
    return _ResolvedDropTarget(
        target=target,
        area_key=cached.area_key,
        area_point=cached.area_point,
        evidence_monotonic=cached.monotonic,
    )


def _last_pointer_drop_target(
    probe: ExternalFileDropProbe,
    *,
    state: object,
    now: float,
) -> _ResolvedDropTarget | None:
    if bool(getattr(state, "last_over_blocking_panel", False)):
        return None
    pointer_ts = _recent_pointer_monotonic(state, now=now)
    if pointer_ts is None:
        return None
    area_key = getattr(state, "last_area_key", None)
    if not isinstance(area_key, WebHostAreaKey) or not _probe_matches_area_key(probe, area_key):
        return None
    x = float(getattr(state, "last_x", 0.0))
    y = float(getattr(state, "last_y", 0.0))
    target = _external_files.external_file_drop_target_at_area_point(area_key=area_key, x=x, y=y)
    if target is None:
        return None
    return _ResolvedDropTarget(
        target=target,
        area_key=area_key,
        area_point=(x, y),
        evidence_monotonic=pointer_ts,
    )


def _hovered_window_drop_target(
    probe: ExternalFileDropProbe,
    *,
    state: object,
    now: float,
) -> _ResolvedDropTarget | None:
    if bool(getattr(state, "last_over_blocking_panel", False)):
        return None
    pointer_ts = _recent_pointer_monotonic(state, now=now)
    if pointer_ts is None:
        return None
    raw_hovered_key: object = getattr(state, "hover_window_key", None)
    if not isinstance(raw_hovered_key, tuple):
        return None
    hovered_values = cast(tuple[object, ...], raw_hovered_key)
    if len(hovered_values) != 2:
        return None
    plugin_id, window_key = hovered_values
    if not isinstance(plugin_id, str) or not isinstance(window_key, str):
        return None
    registry = get_web_window_registry()
    record = registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None or record.area_key is None or not _probe_matches_area_key(probe, record.area_key):
        return None
    if not _record_accepts_drop_in_area(record, area_key=record.area_key):
        return None
    x = float(record.rect.x) + float(record.rect.width) / 2.0
    y = float(record.rect.y) + float(record.rect.height) / 2.0
    target = _external_files.external_file_drop_target_at_area_point(
        area_key=record.area_key,
        x=x,
        y=y,
        registry=registry,
    )
    if target is None or (target.record.plugin_id, target.record.window_key) != (plugin_id, window_key):
        return None
    return _ResolvedDropTarget(
        target=target,
        area_key=record.area_key,
        area_point=None,
        evidence_monotonic=pointer_ts,
    )


def _matches_recent_web_drop_suppression(probe: ExternalFileDropProbe) -> bool:
    suppression = _recent_web_drop_suppression
    if suppression is None or probe.blocked_by_blender_ui:
        return False
    if time.monotonic() - suppression.monotonic > _RECENT_WEB_DROP_SUPPRESSION_SECONDS:
        return False
    if probe.coordinates_available:
        return _suppression_matches_point(suppression, probe.point)
    return _suppression_matches_unavailable_probe(suppression, probe)


def _suppression_matches_point(
    suppression: _RecentWebDropSuppression,
    point: ExternalFileDropAreaPoint | None,
) -> bool:
    if point is None or point.over_blocking_panel:
        return False
    if (point.window_pointer, point.area_pointer) != (
        suppression.area_key.window_pointer,
        suppression.area_key.area_pointer,
    ):
        return False
    if suppression.rect is not None and not _point_in_rect(point.x, point.y, suppression.rect):
        return False
    if suppression.area_point is not None:
        return _within_same_target_tolerance(point.x, point.y, suppression.area_point)
    return True


def _suppression_matches_unavailable_probe(
    suppression: _RecentWebDropSuppression,
    probe: ExternalFileDropProbe,
) -> bool:
    if not _probe_matches_area_key(probe, suppression.area_key):
        return False
    state = get_web_host_pointer_state()
    pointer_ts = _monotonic_value(getattr(state, "last_event_monotonic", None))
    if pointer_ts is None or pointer_ts <= suppression.monotonic:
        return True
    if bool(getattr(state, "last_over_blocking_panel", False)):
        return False
    if getattr(state, "last_area_key", None) != suppression.area_key:
        return False
    last_x = float(getattr(state, "last_x", 0.0))
    last_y = float(getattr(state, "last_y", 0.0))
    if suppression.rect is not None and not _point_in_rect(last_x, last_y, suppression.rect):
        return False
    if suppression.area_point is not None:
        return _within_same_target_tolerance(last_x, last_y, suppression.area_point)
    return True


def _record_recent_web_drop_suppression(
    target: ExternalFileDropTarget,
    *,
    cached: _CachedDropTarget | None,
) -> None:
    global _recent_web_drop_suppression
    area_key = _record_area_key(target.record) or (cached.area_key if cached is not None else None)
    if area_key is None:
        _recent_web_drop_suppression = None
        return
    rect = _record_rect_bounds(target.record) or (cached.rect if cached is not None else None)
    area_point = cached.area_point if cached is not None else None
    _recent_web_drop_suppression = _RecentWebDropSuppression(
        area_key=area_key,
        rect=rect,
        area_point=area_point,
        monotonic=time.monotonic(),
    )


def _record_area_key(record: object) -> WebHostAreaKey | None:
    area_key = getattr(record, "area_key", None)
    return area_key if isinstance(area_key, WebHostAreaKey) else None


def _record_rect_bounds(record: object) -> tuple[float, float, float, float] | None:
    rect = getattr(record, "rect", None)
    if rect is None:
        return None
    values = (
        getattr(rect, "x", None),
        getattr(rect, "y", None),
        getattr(rect, "width", None),
        getattr(rect, "height", None),
    )
    if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in values):
        return None
    x, y, width, height = cast(tuple[int | float, int | float, int | float, int | float], values)
    return (float(x), float(y), float(width), float(height))


def _point_in_rect(x: float, y: float, rect: tuple[float, float, float, float]) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x <= rx + rw and ry <= y <= ry + rh


def _within_same_target_tolerance(x: float, y: float, origin: tuple[float, float]) -> bool:
    dx = x - origin[0]
    dy = y - origin[1]
    return dx * dx + dy * dy <= _SAME_TARGET_POINT_TOLERANCE_PX * _SAME_TARGET_POINT_TOLERANCE_PX


def _record_accepts_drop_in_area(record: WebWindowRecord, *, area_key: WebHostAreaKey) -> bool:
    return record.session_id is not None and record.area_key == area_key and record_accepts_external_file_drop(record)


def _cache_drop_target(
    target: ExternalFileDropTarget,
    *,
    area_key: WebHostAreaKey | None = None,
    area_point: tuple[float, float] | None = None,
    monotonic: float | None = None,
) -> None:
    global _last_drop_target
    document_id = target.session.document_id
    if document_id is None:
        _last_drop_target = None
        return
    resolved_area_key = area_key or _record_area_key(target.record)
    _last_drop_target = _CachedDropTarget(
        plugin_id=target.record.plugin_id,
        window_key=target.record.window_key,
        area_key=resolved_area_key,
        rect=_record_rect_bounds(target.record),
        area_point=area_point,
        session_id=target.session.session_id,
        surface_id=target.session.surface_id,
        document_id=document_id,
        connection_epoch=target.session.connection_epoch,
        client_point=target.client_point,
        monotonic=time.monotonic() if monotonic is None else monotonic,
    )


def _cached_drop_target() -> ExternalFileDropTarget | None:
    cached = _last_drop_target
    if cached is None or time.monotonic() - cached.monotonic > _DROP_TARGET_CACHE_SECONDS:
        return None
    registry = get_web_window_registry()
    record = registry.get(plugin_id=cached.plugin_id, window_key=cached.window_key)
    if (
        record is None
        or record.session_id != cached.session_id
        or record.surface_id != cached.surface_id
        or not record_accepts_external_file_drop(record)
    ):
        return None
    from ...runtime.gateway.sessions import get_session

    session = get_session(cached.session_id)
    if (
        session is None
        or session.status != WebSessionStatus.RUNNING
        or session.surface_id != cached.surface_id
        or session.document_id != cached.document_id
        or session.connection_epoch != cached.connection_epoch
    ):
        return None
    return ExternalFileDropTarget(record=record, session=session, client_point=cached.client_point)


__all__ = [
    "BlenderExternalFileDropPort",
    "clear_external_file_drop_state",
    "new_blender_external_file_drop_port",
]
