"""Shared helper surface-geometry synchronization for host input paths."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from ....contracts.availability import WebHelperProcessInfo
from ....contracts.errors import WebSessionError, ignore_exception
from ....contracts.types import WebSurfaceScreenGeometry
from ..._port_helpers import no_helper_result
from ..registry import WebWindowRecord
from .geometry import helper_surface_geometry_for_record

_NO_SURFACE_GEOMETRY_RESULT = no_helper_result("No helper surface geometry was dispatched.")


def _pending_record_map() -> dict[tuple[str, str], WebWindowRecord]:
    return {}


class WebHostSurfaceGeometryPort(Protocol):
    """Runtime operation needed to publish screen geometry to the helper."""

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo: ...


@dataclass(slots=True)
class WebHostSurfaceGeometryScheduler:
    """Coalesce helper surface-geometry updates until an explicit flush point."""

    _pending_records: dict[tuple[str, str], WebWindowRecord] = field(default_factory=_pending_record_map)

    def mark_dirty(self, record: WebWindowRecord) -> None:
        if record.session_id is None:
            return
        self._pending_records[(record.plugin_id, record.window_key)] = record

    def discard(self, record: WebWindowRecord) -> None:
        self.discard_key((record.plugin_id, record.window_key))

    def discard_key(self, key: tuple[str, str]) -> None:
        self._pending_records.pop(key, None)

    def clear(self) -> None:
        self._pending_records.clear()

    def flush_record(
        self,
        runtime: WebHostSurfaceGeometryPort,
        record: WebWindowRecord,
        *,
        owner_label: str,
    ) -> WebHelperProcessInfo | None:
        pending_record = self._pending_records.get((record.plugin_id, record.window_key))
        if pending_record is None or pending_record.session_id is None:
            return None
        geometry = helper_surface_geometry_for_record(pending_record)
        if geometry is None:
            return None
        self.discard(pending_record)
        return _sync_helper_surface_geometry(
            runtime,
            pending_record,
            geometry,
            owner_label=owner_label,
        )


def sync_helper_surface_geometry(
    runtime: WebHostSurfaceGeometryPort,
    record: WebWindowRecord,
    *,
    owner_label: str,
    geometry: WebSurfaceScreenGeometry | None = None,
) -> WebHelperProcessInfo | None:
    if record.session_id is None:
        return None
    geometry = helper_surface_geometry_for_record(record) if geometry is None else geometry
    if geometry is None:
        return None
    return _sync_helper_surface_geometry(
        runtime,
        record,
        geometry,
        owner_label=owner_label,
    )


def _sync_helper_surface_geometry(
    runtime: WebHostSurfaceGeometryPort,
    record: WebWindowRecord,
    geometry: WebSurfaceScreenGeometry,
    *,
    owner_label: str,
) -> WebHelperProcessInfo | None:
    if record.session_id is None:
        return None
    try:
        return runtime.sync_visible_session_surface_geometry(record.session_id, geometry)
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            owner_label,
            exc,
            "failed to update helper surface screen geometry",
            throttle_key=f"{owner_label}:surface_geometry:{record.session_id}",
        )
        return _NO_SURFACE_GEOMETRY_RESULT


__all__ = [
    "WebHostSurfaceGeometryPort",
    "WebHostSurfaceGeometryScheduler",
    "sync_helper_surface_geometry",
]
