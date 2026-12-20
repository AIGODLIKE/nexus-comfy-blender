"""Browser click-count reconstruction at the Blender modal boundary."""

from __future__ import annotations

from dataclasses import replace

from ...window.registry import WebWindowRecord
from .types import (
    PointerClickCandidate,
    PointerPressTransaction,
    WebHostPointerEvent,
    WebHostPointerHit,
    WebHostPointerState,
)


def resolve_web_click_event(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    *,
    state: WebHostPointerState,
) -> WebHostPointerEvent:
    """Resolve the click count for a newly pressed Web-owned button."""

    candidate = state.click_candidate
    state.click_candidate = None
    if event.click_count > 1:
        return event
    if candidate is None or event.event_time_ms is None:
        return event
    if not _candidate_matches(candidate, event, hit):
        return event
    return replace(event, click_count=2)


def remember_completed_web_click(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    transaction: PointerPressTransaction,
    *,
    state: WebHostPointerState,
    delivered: bool,
) -> None:
    """Remember a successful first click after its balanced release."""

    state.click_candidate = None
    if (
        not delivered
        or transaction.click_count != 1
        or transaction.down_time_ms is None
        or not _within_distance(
            transaction.down_x,
            transaction.down_y,
            hit.local_x,
            hit.local_y,
            event.double_click_distance,
        )
    ):
        return
    state.click_candidate = PointerClickCandidate(
        button=event.button,
        session_id=hit.session.session_id,
        window_key=_record_key(hit.record),
        down_x=transaction.down_x,
        down_y=transaction.down_y,
        down_time_ms=transaction.down_time_ms,
    )


def clear_click_candidate(state: WebHostPointerState) -> None:
    state.click_candidate = None


def discard_click_candidate_for_record(state: WebHostPointerState, record: WebWindowRecord) -> None:
    candidate = state.click_candidate
    if candidate is not None and candidate.window_key == _record_key(record):
        state.click_candidate = None


def _candidate_matches(
    candidate: PointerClickCandidate,
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
) -> bool:
    event_time_ms = event.event_time_ms
    if event_time_ms is None:
        return False
    if (
        candidate.button != event.button
        or candidate.session_id != hit.session.session_id
        or candidate.window_key != _record_key(hit.record)
    ):
        return False
    elapsed_ms = float(event_time_ms) - candidate.down_time_ms
    return 0.0 <= elapsed_ms < max(1.0, float(event.double_click_time_ms)) and _within_distance(
        candidate.down_x,
        candidate.down_y,
        hit.local_x,
        hit.local_y,
        event.double_click_distance,
    )


def _within_distance(
    first_x: float,
    first_y: float,
    second_x: float,
    second_y: float,
    threshold: float,
) -> bool:
    distance = max(0.0, float(threshold))
    return abs(float(second_x) - float(first_x)) <= distance and abs(float(second_y) - float(first_y)) <= distance


def _record_key(record: WebWindowRecord) -> tuple[str, str]:
    return (record.plugin_id, record.window_key)


__all__ = [
    "clear_click_candidate",
    "discard_click_candidate_for_record",
    "remember_completed_web_click",
    "resolve_web_click_event",
]
