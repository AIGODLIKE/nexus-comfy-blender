"""Shared state lifecycle for Web host pointer routing."""

from __future__ import annotations

from typing import cast

from ....identity.resolution import shared_namespace
from ....runtime.input.protocol import WEB_POINTER_MODIFIER_NONE
from ....sharing import get_or_create_owned_state
from ...window.registry import WebWindowRecord
from .clicks import clear_click_candidate, discard_click_candidate_for_record
from .transactions import clear_pointer_sequence, pointer_owner_matches_record, quarantine_pointer_sequence
from .types import WebHostPointerState

_HOST_NAMESPACE = shared_namespace("host")
_POINTER_STATE_NAME = "pointer"


def get_web_host_pointer_state() -> WebHostPointerState:
    """Return the process-shared Web host pointer state."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_POINTER_STATE_NAME,
            state_kind="host.pointer",
            state_abi=1,
            factory=WebHostPointerState,
        ),
    )
    if isinstance(raw, WebHostPointerState):
        return raw
    raise RuntimeError("Nexus Web host pointer state slot is invalid.")


def reset_web_host_pointer_state(*, state: WebHostPointerState | None = None) -> WebHostPointerState:
    """Atomically clear all process-local pointer, focus, and IME state."""

    active_state = get_web_host_pointer_state() if state is None else state
    clear_pointer_sequence(active_state)
    clear_click_candidate(active_state)
    clear_web_host_focus_state(active_state)
    clear_web_host_ime_state(active_state)
    active_state.hover_session_id = None
    active_state.hover_window_key = None
    active_state.pending_blender_ui_exit_area_key = None
    active_state.surface_geometry_scheduler.clear()
    active_state.last_area_key = None
    active_state.last_over_blocking_panel = False
    active_state.last_event_monotonic = None
    active_state.last_x = 0.0
    active_state.last_y = 0.0
    active_state.last_window_x = None
    active_state.last_window_y = None
    active_state.last_modifiers = WEB_POINTER_MODIFIER_NONE
    active_state.input_generation += 1
    active_state.pending_web_move = None
    active_state.pending_web_move_redraw_requested = False
    active_state.last_raw_web_move_monotonic = 0.0
    active_state.next_web_move_dispatch_monotonic = 0.0
    active_state.web_move_dispatch_interval_seconds = 0.0
    return active_state


def discard_web_host_pointer_record(
    record: WebWindowRecord,
    *,
    state: WebHostPointerState | None = None,
) -> WebHostPointerState:
    """Discard local record state without sending runtime commands."""

    active_state = get_web_host_pointer_state() if state is None else state
    key = record_key(record)
    if pointer_owner_matches_record(active_state, record):
        quarantine_pointer_sequence(active_state)
    discard_click_candidate_for_record(active_state, record)
    if active_state.hover_window_key == key:
        active_state.hover_session_id = None
        active_state.hover_window_key = None
    if active_state.focused_window_key == key:
        clear_web_host_focus_state(active_state)
    if active_state.ime_window_key == key:
        clear_web_host_ime_state(active_state)
    active_state.surface_geometry_scheduler.discard(record)
    return active_state


def clear_web_host_focus_state(state: WebHostPointerState) -> None:
    """Clear only process-local focus facts; IO belongs to input cleanup."""

    state.focused_session_id = None
    state.focused_window_key = None
    clear_web_host_ime_state(state)


def clear_web_host_ime_state(state: WebHostPointerState) -> None:
    state.ime_session_id = None
    state.ime_window_key = None
    state.ime_rect_min_sequence = None


def record_key(record: WebWindowRecord) -> tuple[str, str]:
    return (record.plugin_id, record.window_key)


__all__ = [
    "clear_web_host_focus_state",
    "clear_web_host_ime_state",
    "discard_web_host_pointer_record",
    "get_web_host_pointer_state",
    "reset_web_host_pointer_state",
]
