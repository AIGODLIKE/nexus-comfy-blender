"""Latest-value scheduling for captured Web and window-drag movement."""

from __future__ import annotations

from time import monotonic

from ....runtime.input.protocol import WEB_POINTER_BUTTON_LEFT, WEB_POINTER_BUTTON_NONE
from ...window.registry import WebHostAreaKey
from .types import (
    PendingWebPointerMove,
    PointerDragPhase,
    PointerSequenceOwnerKind,
    WebHostPointerState,
)

_DISPLAY_FPS_CAP = 144.0
_MAX_GATE_EARLY_TOLERANCE_SECONDS = 0.001


def pointer_move_capture_active(state: WebHostPointerState) -> bool:
    owner = state.active_owner
    if owner is None or owner.area_key is None or owner.session_id is None or owner.window_key is None:
        return False
    if owner.kind == PointerSequenceOwnerKind.WEB:
        return state.web_buttons != WEB_POINTER_BUTTON_NONE
    return (
        owner.kind in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}
        and state.drag_phase == PointerDragPhase.DRAGGING
        and bool(state.physical_buttons & WEB_POINTER_BUTTON_LEFT)
    )


def queue_latest_web_pointer_move(
    state: WebHostPointerState,
    *,
    window_x: float,
    window_y: float,
    modifiers: int,
    received_monotonic: float | None = None,
) -> bool:
    """Overwrite the active pointer capture's pending move.

    Returns whether a redraw still needs to be requested for the pending slot
    (either transitioning from empty or retrying a previously dropped redraw
    request).
    """

    owner = state.active_owner
    if owner is None or not pointer_move_capture_active(state):
        return False
    now = monotonic() if received_monotonic is None else float(received_monotonic)
    was_empty = pending_web_pointer_move(state) is None
    if was_empty:
        state.pending_web_move_redraw_requested = False
    state.pending_web_move = PendingWebPointerMove(
        generation=state.input_generation,
        owner=owner,
        window_x=float(window_x),
        window_y=float(window_y),
        modifiers=int(modifiers),
    )
    state.last_raw_web_move_monotonic = now
    return not state.pending_web_move_redraw_requested


def pending_web_pointer_move(state: WebHostPointerState) -> PendingWebPointerMove | None:
    pending = state.pending_web_move
    if pending is None:
        state.pending_web_move_redraw_requested = False
        return None
    if pending.generation != state.input_generation or pending.owner != state.active_owner:
        state.pending_web_move = None
        state.pending_web_move_redraw_requested = False
        return None
    return pending


def pending_web_pointer_move_area_keys(state: WebHostPointerState) -> tuple[WebHostAreaKey, ...]:
    pending = pending_web_pointer_move(state)
    if pending is None or pending.owner.area_key is None:
        return ()
    return (pending.owner.area_key,)


def web_pointer_move_gate_open(
    state: WebHostPointerState,
    *,
    display_refresh_hz: float | None,
    now: float | None = None,
) -> bool:
    current = monotonic() if now is None else float(now)
    interval = _display_interval(display_refresh_hz)
    if state.web_move_dispatch_interval_seconds != interval:
        return True
    deadline = state.next_web_move_dispatch_monotonic
    if deadline <= 0.0:
        return True
    tolerance = min(_MAX_GATE_EARLY_TOLERANCE_SECONDS, interval * 0.1)
    return current + tolerance >= deadline


def mark_web_pointer_move_dispatched(
    state: WebHostPointerState,
    pending: PendingWebPointerMove,
    *,
    display_refresh_hz: float | None = None,
    dispatched_monotonic: float | None = None,
    advance_display_phase: bool = True,
) -> None:
    if state.pending_web_move is pending:
        state.pending_web_move = None
        state.pending_web_move_redraw_requested = False
    current = monotonic() if dispatched_monotonic is None else float(dispatched_monotonic)
    interval = _display_interval(display_refresh_hz)
    previous_interval = state.web_move_dispatch_interval_seconds
    next_dispatch = state.next_web_move_dispatch_monotonic
    if previous_interval != interval or next_dispatch <= 0.0:
        next_dispatch = current + interval
    elif current >= next_dispatch:
        elapsed_intervals = int((current - next_dispatch) // interval) + 1
        next_dispatch += elapsed_intervals * interval
    elif advance_display_phase:
        next_dispatch += interval
    state.next_web_move_dispatch_monotonic = next_dispatch
    state.web_move_dispatch_interval_seconds = interval


def _display_interval(display_refresh_hz: float | None) -> float:
    refresh = 60.0 if display_refresh_hz is None else max(1.0, float(display_refresh_hz))
    return 1.0 / min(refresh, _DISPLAY_FPS_CAP)


__all__ = [
    "mark_web_pointer_move_dispatched",
    "pending_web_pointer_move",
    "pending_web_pointer_move_area_keys",
    "pointer_move_capture_active",
    "queue_latest_web_pointer_move",
    "web_pointer_move_gate_open",
]
