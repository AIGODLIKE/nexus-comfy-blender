"""Short host redraw leases for page-internal animation."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Protocol

from ..window.registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry

_DEFAULT_TTL_SECONDS = 0.65
_MAX_TTL_SECONDS = 2.0
_DEFAULT_FPS = 60.0
_MIN_FPS = 1.0
_MAX_FPS = 144.0


@dataclass(frozen=True, slots=True)
class WebHostAnimationRedrawLease:
    """Short-lived host redraw request owned by one visible Web session."""

    session_id: str
    expires_at_monotonic: float
    fps: float


@dataclass(frozen=True, slots=True)
class WebHostAnimationRedrawActivity:
    """Active redraw targets and timer interval for animation leases."""

    area_keys: tuple[WebHostAreaKey, ...]
    interval_seconds: float


class WebHostAnimationRedrawState(Protocol):
    animation_redraw_leases: dict[str, WebHostAnimationRedrawLease]


def new_animation_redraw_leases() -> dict[str, WebHostAnimationRedrawLease]:
    return {}


def request_animation_redraw_lease(
    state: WebHostAnimationRedrawState,
    *,
    session_id: str,
    ttl_seconds: float | None = None,
    fps: float | None = None,
    now: float | None = None,
) -> WebHostAnimationRedrawLease | None:
    """Request a short high-frequency redraw lease for a page-internal animation."""

    if not session_id:
        raise ValueError("session_id must be non-empty.")
    current_time = time.monotonic() if now is None else now
    ttl = _clamped_ttl(ttl_seconds)
    if ttl <= 0.0:
        state.animation_redraw_leases.pop(session_id, None)
        return None
    lease = WebHostAnimationRedrawLease(
        session_id=session_id,
        expires_at_monotonic=current_time + ttl,
        fps=_clamped_fps(fps),
    )
    state.animation_redraw_leases[session_id] = lease
    return lease


def clear_animation_redraw_lease(state: WebHostAnimationRedrawState, *, session_id: str) -> None:
    """Drop one session's page-animation redraw lease, if present."""

    if session_id:
        state.animation_redraw_leases.pop(session_id, None)


def animation_redraw_activity(
    state: WebHostAnimationRedrawState,
    registry: WebWindowRegistry,
    *,
    fallback_interval_seconds: float,
    records: tuple[WebWindowRecord, ...] | None = None,
    now: float | None = None,
) -> WebHostAnimationRedrawActivity:
    current_time = time.monotonic() if now is None else now
    active_records = tuple(record for record in (registry.list_records() if records is None else records))
    leases = _active_leases(state, active_records=active_records, now=current_time)
    if not leases:
        return WebHostAnimationRedrawActivity(area_keys=(), interval_seconds=fallback_interval_seconds)
    area_keys = _area_keys(active_records, leases)
    if not area_keys:
        return WebHostAnimationRedrawActivity(area_keys=(), interval_seconds=fallback_interval_seconds)
    return WebHostAnimationRedrawActivity(
        area_keys=area_keys,
        interval_seconds=1.0 / max(lease.fps for lease in leases),
    )


def _active_leases(
    state: WebHostAnimationRedrawState,
    *,
    active_records: tuple[WebWindowRecord, ...],
    now: float,
) -> tuple[WebHostAnimationRedrawLease, ...]:
    if not state.animation_redraw_leases:
        return ()
    registered = {record.session_id for record in active_records if record.session_id is not None}
    active: list[WebHostAnimationRedrawLease] = []
    expired: list[str] = []
    for session_id, lease in tuple(state.animation_redraw_leases.items()):
        if lease.expires_at_monotonic <= now or session_id not in registered:
            expired.append(session_id)
            continue
        active.append(lease)
    for session_id in expired:
        state.animation_redraw_leases.pop(session_id, None)
    return tuple(active)


def _area_keys(
    records: tuple[WebWindowRecord, ...],
    leases: tuple[WebHostAnimationRedrawLease, ...],
) -> tuple[WebHostAreaKey, ...]:
    lease_session_ids = {lease.session_id for lease in leases}
    seen: set[WebHostAreaKey] = set()
    area_keys: list[WebHostAreaKey] = []
    for record in records:
        if record.session_id not in lease_session_ids or record.area_key is None or record.area_key in seen:
            continue
        seen.add(record.area_key)
        area_keys.append(record.area_key)
    return tuple(area_keys)


def _clamped_ttl(value: float | None) -> float:
    if value is None:
        return _DEFAULT_TTL_SECONDS
    number = float(value)
    if not math.isfinite(number):
        return _DEFAULT_TTL_SECONDS
    return max(0.0, min(number, _MAX_TTL_SECONDS))


def _clamped_fps(value: float | None) -> float:
    if value is None:
        return _DEFAULT_FPS
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        return _DEFAULT_FPS
    return max(_MIN_FPS, min(number, _MAX_FPS))


__all__ = [
    "WebHostAnimationRedrawActivity",
    "WebHostAnimationRedrawLease",
    "animation_redraw_activity",
    "clear_animation_redraw_lease",
    "new_animation_redraw_leases",
    "request_animation_redraw_lease",
]
