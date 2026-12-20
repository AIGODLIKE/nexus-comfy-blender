"""Lightweight timing records for Web startup diagnostics."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeAlias, cast

from ..contracts.errors import ignore_exception
from ..contracts.json import JSONScalar, JSONValue

TimingDetailValue: TypeAlias = JSONScalar
TimingDetail: TypeAlias = Mapping[str, TimingDetailValue]
TimingJSONValue: TypeAlias = JSONValue

_TIMING_EXCEPTIONS = (OSError, TypeError, ValueError)


def _new_session_started_at() -> dict[str, float]:
    return {}


@dataclass(frozen=True, slots=True)
class WebTimingEvent:
    """Immutable context for one timing record."""

    event: str
    runtime_id: str
    helper_key: str
    session_id: str | None = None
    browser_state_key: str | None = None
    source_kind: str | None = None
    started_at_monotonic: float | None = None
    detail: TimingDetail | None = None


def write_timing_event(
    path: Path,
    timing: WebTimingEvent,
) -> None:
    """Append one best-effort Web timing event."""

    now_monotonic = time.monotonic()
    elapsed_ms = (
        None
        if timing.started_at_monotonic is None
        else max(0.0, (now_monotonic - timing.started_at_monotonic) * 1000.0)
    )
    payload = {
        "event": timing.event,
        "runtime_id": timing.runtime_id,
        "helper_key": timing.helper_key,
        "session_id": timing.session_id,
        "browser_state_key": timing.browser_state_key,
        "source_kind": timing.source_kind,
        "monotonic_ms": round(now_monotonic * 1000.0, 3),
        "wall_time_ms": round(time.time() * 1000.0, 3),
        "elapsed_ms": None if elapsed_ms is None else round(elapsed_ms, 3),
        "detail": dict(timing.detail or {}),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    payload,
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            handle.write("\n")
    except _TIMING_EXCEPTIONS as exc:
        ignore_exception(
            "WebTiming",
            exc,
            "failed to append Web timing event",
            throttle_key=f"WebTiming:write:{timing.event}",
        )


def write_session_timing_summary(
    path: Path,
    *,
    runtime_id: str,
    helper_key: str,
    session_id: str,
    browser_state_key: str,
    source_kind: str,
) -> None:
    """Append a compact per-session timing summary when enough events exist."""

    events = _session_event_wall_times(path, session_id=session_id)
    opened_at = events.get("visible_open_begin")
    if opened_at is None:
        return
    detail: dict[str, TimingDetailValue] = {}
    for event, label in (
        ("native_slot_ready", "native_slot_ms"),
        ("create_surface_ack", "create_surface_ms"),
        ("page_load_end", "page_load_ms"),
        ("helper_first_paint", "helper_first_paint_ms"),
        ("host_first_frame_received", "host_first_frame_ms"),
        ("session_running", "session_running_ms"),
    ):
        event_time = events.get(event)
        if event_time is not None:
            detail[label] = round(max(0.0, event_time - opened_at), 3)
    if not detail:
        return
    write_timing_event(
        path,
        WebTimingEvent(
            event="session_timing_summary",
            runtime_id=runtime_id,
            helper_key=helper_key,
            session_id=session_id,
            browser_state_key=browser_state_key,
            source_kind=source_kind,
            detail=detail,
        ),
    )


@dataclass(slots=True)
class WebTimingTracker:
    """Track host-side timing bases and write JSONL records."""

    runtime_id: str
    _session_started_at: dict[str, float] = field(default_factory=_new_session_started_at)

    def mark(
        self,
        path: Path,
        *,
        event: str,
        helper_key: str,
        session_id: str | None = None,
        browser_state_key: str | None = None,
        source_kind: str | None = None,
        detail: TimingDetail | None = None,
    ) -> None:
        """Write an event using the session open time as elapsed base."""

        started_at = self._session_started_at.get(session_id) if session_id is not None else None
        if session_id is not None and event == "visible_open_begin":
            started_at = time.monotonic()
            self._session_started_at[session_id] = started_at
        write_timing_event(
            path,
            WebTimingEvent(
                event=event,
                runtime_id=self.runtime_id,
                helper_key=helper_key,
                session_id=session_id,
                browser_state_key=browser_state_key,
                source_kind=source_kind,
                started_at_monotonic=started_at,
                detail=detail,
            ),
        )

    def forget(self, session_id: str) -> None:
        """Forget timing state for a finished session."""

        self._session_started_at.pop(session_id, None)


def _session_event_wall_times(path: Path, *, session_id: str) -> dict[str, float]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        ignore_exception(
            "WebTiming",
            exc,
            "failed to read Web timing events",
            throttle_key=f"WebTiming:read:{session_id}",
        )
        return {}
    events: dict[str, float] = {}
    reported_decode_error = False
    for line in lines:
        try:
            raw = cast(TimingJSONValue, json.loads(line))
        except json.JSONDecodeError as exc:
            if not reported_decode_error:
                reported_decode_error = True
                ignore_exception(
                    "WebTiming",
                    exc,
                    "failed to parse one Web timing line",
                    throttle_key=f"WebTiming:decode:{session_id}",
                )
            continue
        if not isinstance(raw, dict):
            continue
        if raw.get("session_id") != session_id:
            continue
        event = raw.get("event")
        # wall_time_ms rather than monotonic_ms: the summary computes deltas
        # between events that may have been written in different process runs
        # (e.g. helper restart), so monotonic clocks from separate processes
        # are not comparable.
        wall_time = raw.get("wall_time_ms")
        if isinstance(event, str) and isinstance(wall_time, (int, float)):
            events[event] = float(wall_time)
    return events


__all__ = [
    "TimingDetail",
    "TimingDetailValue",
    "WebTimingEvent",
    "WebTimingTracker",
    "write_session_timing_summary",
    "write_timing_event",
]
