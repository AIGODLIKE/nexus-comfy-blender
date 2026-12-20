"""Pure pointer-sequence transactions for the formal Web host."""

from __future__ import annotations

from dataclasses import replace
from time import monotonic

from ....runtime.input.protocol import WEB_POINTER_BUTTON_LEFT
from ...window.registry import WebWindowRecord
from .types import (
    PointerDragPhase,
    PointerPressTransaction,
    PointerSequenceOwner,
    PointerSequenceOwnerKind,
    WebHostPointerState,
)

_WINDOW_DRAG_THRESHOLD_SQUARED = 9.0


def begin_pointer_sequence(
    state: WebHostPointerState,
    *,
    owner: PointerSequenceOwner,
    button: int,
    click_count: int,
    down_x: float,
    down_y: float,
    web_down_delivered: bool,
    down_time_ms: float | None = None,
) -> bool:
    """Begin one sequence and its first button transaction."""

    if state.active_owner is not None or state.active_presses:
        return False
    state.input_generation += 1
    state.pending_web_move = None
    state.pending_web_move_redraw_requested = False
    state.next_web_move_dispatch_monotonic = 0.0
    state.web_move_dispatch_interval_seconds = 0.0
    state.last_raw_web_move_monotonic = monotonic()
    state.active_owner = owner
    recorded = record_pointer_press(
        state,
        button=button,
        click_count=click_count,
        down_x=down_x,
        down_y=down_y,
        web_down_delivered=web_down_delivered,
        down_time_ms=down_time_ms,
    )
    if not recorded:
        state.active_owner = None
    return recorded


def record_pointer_press(
    state: WebHostPointerState,
    *,
    button: int,
    click_count: int,
    down_x: float,
    down_y: float,
    web_down_delivered: bool,
    down_time_ms: float | None = None,
) -> bool:
    """Record one newly pressed physical button without replacing duplicates."""

    if button <= 0 or button in state.active_presses:
        return False
    state.active_presses[button] = PointerPressTransaction(
        click_count=max(1, int(click_count)),
        down_x=float(down_x),
        down_y=float(down_y),
        down_time_ms=None if down_time_ms is None else float(down_time_ms),
        web_down_delivered=bool(web_down_delivered),
    )
    return True


def mark_web_down_delivered(state: WebHostPointerState, *, button: int) -> None:
    transaction = state.active_presses.get(button)
    if transaction is None or transaction.web_down_delivered:
        return
    state.active_presses[button] = replace(transaction, web_down_delivered=True)


def mark_web_down_settled(state: WebHostPointerState, *, button: int) -> None:
    transaction = state.active_presses.get(button)
    if transaction is None or not transaction.web_down_delivered:
        return
    state.active_presses[button] = replace(transaction, web_down_delivered=False)


def finish_pointer_press(state: WebHostPointerState, *, button: int) -> PointerPressTransaction | None:
    """Finish exactly one button and clear ownership only after the final release."""

    transaction = state.active_presses.pop(button, None)
    if state.active_presses:
        if button == WEB_POINTER_BUTTON_LEFT and state.active_owner is not None:
            if state.active_owner.kind in {
                PointerSequenceOwnerKind.WINDOW_DRAG,
                PointerSequenceOwnerKind.WINDOW_RESIZE,
            }:
                clear_drag_phase(state)
        return transaction
    clear_pointer_sequence(state)
    return transaction


def quarantine_pointer_sequence(state: WebHostPointerState) -> None:
    """Retain physical presses while preventing delivery to an invalid target."""

    if not state.active_presses:
        clear_pointer_sequence(state)
        return
    state.active_owner = PointerSequenceOwner(kind=PointerSequenceOwnerKind.CONSUMED)
    state.input_generation += 1
    state.pending_web_move = None
    state.pending_web_move_redraw_requested = False
    for button, transaction in tuple(state.active_presses.items()):
        if transaction.web_down_delivered:
            state.active_presses[button] = replace(transaction, web_down_delivered=False)
    clear_delivered_web_point(state)
    clear_drag_phase(state)


def clear_pointer_sequence(state: WebHostPointerState) -> None:
    state.input_generation += 1
    state.pending_web_move = None
    state.pending_web_move_redraw_requested = False
    state.active_presses.clear()
    state.active_owner = None
    clear_delivered_web_point(state)
    clear_drag_phase(state)


def clear_delivered_web_point(state: WebHostPointerState) -> None:
    state.last_delivered_web_local_x = None
    state.last_delivered_web_local_y = None


def clear_drag_phase(state: WebHostPointerState) -> None:
    state.resize_origin = None
    state.drag_phase = PointerDragPhase.NONE
    state.drag_origin_x = 0.0
    state.drag_origin_y = 0.0
    state.drag_origin_rect_x = 0.0
    state.drag_origin_rect_y = 0.0


def arm_window_drag(
    state: WebHostPointerState,
    *,
    button: int,
    down_x: float,
    down_y: float,
    rect_x: float,
    rect_y: float,
) -> None:
    if button != WEB_POINTER_BUTTON_LEFT:
        clear_drag_phase(state)
        return
    state.drag_phase = PointerDragPhase.ARMED
    state.drag_origin_x = float(down_x)
    state.drag_origin_y = float(down_y)
    state.drag_origin_rect_x = float(rect_x)
    state.drag_origin_rect_y = float(rect_y)


def update_window_drag_phase(state: WebHostPointerState, *, x: float, y: float) -> PointerDragPhase:
    if state.drag_phase != PointerDragPhase.ARMED:
        return state.drag_phase
    delta_x = float(x) - state.drag_origin_x
    delta_y = float(y) - state.drag_origin_y
    if delta_x * delta_x + delta_y * delta_y >= _WINDOW_DRAG_THRESHOLD_SQUARED:
        state.drag_phase = PointerDragPhase.DRAGGING
    return state.drag_phase


def pointer_owner_matches_record(state: WebHostPointerState, record: WebWindowRecord) -> bool:
    owner = state.active_owner
    return owner is not None and owner.window_key == (record.plugin_id, record.window_key)


def delivered_press_sequence(state: WebHostPointerState) -> tuple[tuple[int, PointerPressTransaction], ...]:
    return tuple(
        (button, transaction)
        for button, transaction in reversed(tuple(state.active_presses.items()))
        if transaction.web_down_delivered
    )


__all__ = [
    "arm_window_drag",
    "begin_pointer_sequence",
    "clear_drag_phase",
    "clear_delivered_web_point",
    "clear_pointer_sequence",
    "delivered_press_sequence",
    "finish_pointer_press",
    "mark_web_down_delivered",
    "mark_web_down_settled",
    "pointer_owner_matches_record",
    "quarantine_pointer_sequence",
    "record_pointer_press",
    "update_window_drag_phase",
]
