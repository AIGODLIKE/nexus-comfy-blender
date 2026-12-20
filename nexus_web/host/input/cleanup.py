"""Cross-domain input settlement for host focus and lifecycle boundaries."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..window.registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .keyboard.ledger import (
    WebHostKeyboardLedger,
    discard_web_host_keyboard_ledger,
    flush_all_web_host_keyboard_ledgers,
    flush_web_host_keyboard_ledger,
    reset_web_host_keyboard_ledgers,
)
from .keyboard.port import WebHostKeyboardPort
from .pointer.settlement import settle_active_web_host_pointer
from .pointer.state import (
    clear_web_host_focus_state,
    clear_web_host_ime_state,
    discard_web_host_pointer_record,
    get_web_host_pointer_state,
    record_key,
    reset_web_host_pointer_state,
)
from .pointer.transactions import pointer_owner_matches_record
from .pointer.types import (
    WebHostPointerDispatchResult,
    WebHostPointerEventKind,
    WebHostPointerPort,
    WebHostPointerState,
)
from .text_focus import unbind_platform_text_focus


@dataclass(frozen=True, slots=True)
class WebHostInputCleanupResult:
    """Commands attempted while settling one input boundary."""

    pointer_result: WebHostPointerDispatchResult


@dataclass(frozen=True, slots=True)
class WebHostInputDependencies:
    """Optional input dependencies passed through host orchestration boundaries."""

    pointer_runtime: WebHostPointerPort | None = None
    pointer_state: WebHostPointerState | None = None
    keyboard_runtime: WebHostKeyboardPort | None = None
    keyboard_ledger: WebHostKeyboardLedger | None = None


def clear_web_host_focus(
    *,
    registry: WebWindowRegistry | None = None,
    state: WebHostPointerState | None = None,
    keyboard_runtime: WebHostKeyboardPort | None = None,
    keyboard_ledger: WebHostKeyboardLedger | None = None,
    target_live: bool = True,
) -> None:
    """Release the focused session's keyboard/IME ownership, then clear facts."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_state = get_web_host_pointer_state() if state is None else state
    session_id = active_state.focused_session_id
    if session_id is not None:
        if target_live:
            flush_web_host_keyboard_ledger(
                session_id=session_id,
                runtime=keyboard_runtime,
                ledger=keyboard_ledger,
            )
        else:
            discard_web_host_keyboard_ledger(session_id=session_id, ledger=keyboard_ledger)
    active_registry.blur_all()
    clear_web_host_focus_state(active_state)
    unbind_platform_text_focus()


def settle_web_host_record_input(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry | None = None,
    pointer_runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
    keyboard_runtime: WebHostKeyboardPort | None = None,
    keyboard_ledger: WebHostKeyboardLedger | None = None,
    preserve_focus: bool,
) -> WebHostInputCleanupResult:
    """Settle a still-live record before document replacement or close."""

    from ..drag.session import cancel_for_record

    cancel_for_record(record)
    active_registry = get_web_window_registry() if registry is None else registry
    active_state = get_web_host_pointer_state() if state is None else state
    _flush_pending_web_pointer_move(
        active_state,
        registry=active_registry,
        pointer_runtime=pointer_runtime,
        target_record=record,
    )
    pointer_result = settle_active_web_host_pointer(
        registry=active_registry,
        runtime=pointer_runtime,
        state=active_state,
        target_record=record,
    )
    if record.session_id is not None:
        flush_web_host_keyboard_ledger(
            session_id=record.session_id,
            runtime=keyboard_runtime,
            ledger=keyboard_ledger,
        )
    key = record_key(record)
    owns_focus = active_state.focused_window_key == key
    owns_ime = active_state.ime_window_key == key
    if owns_ime:
        clear_web_host_ime_state(active_state)
        unbind_platform_text_focus()
    if owns_focus and not preserve_focus:
        active_registry.blur_all()
        clear_web_host_focus_state(active_state)
        unbind_platform_text_focus()
    if record.session_id is not None:
        from .web_cursor import release_web_cursor_for_session

        release_web_cursor_for_session(record.session_id, safe_default=False)
    return WebHostInputCleanupResult(pointer_result=pointer_result)


def invalidate_web_host_record_input(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry | None = None,
    state: WebHostPointerState | None = None,
    keyboard_ledger: WebHostKeyboardLedger | None = None,
) -> None:
    """Discard a dead record locally without sending commands to its session."""

    from ..drag.session import cancel_for_record

    cancel_for_record(record)
    active_registry = get_web_window_registry() if registry is None else registry
    active_state = get_web_host_pointer_state() if state is None else state
    key = record_key(record)
    stale_session_ids = {record.session_id}
    if active_state.focused_window_key == key:
        stale_session_ids.add(active_state.focused_session_id)
    if active_state.ime_window_key == key:
        stale_session_ids.add(active_state.ime_session_id)
    for session_id in stale_session_ids:
        if session_id is not None:
            discard_web_host_keyboard_ledger(session_id=session_id, ledger=keyboard_ledger)
    if active_state.focused_window_key == key:
        active_registry.blur_all()
        clear_web_host_focus_state(active_state)
        unbind_platform_text_focus()
    elif active_state.ime_window_key == key:
        clear_web_host_ime_state(active_state)
        unbind_platform_text_focus()
    discard_web_host_pointer_record(record, state=active_state)
    if record.session_id is not None:
        from .web_cursor import release_web_cursor_for_session

        release_web_cursor_for_session(record.session_id, safe_default=True)


def blur_all_web_host_input(
    *,
    registry: WebWindowRegistry | None = None,
    pointer_runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
    keyboard_runtime: WebHostKeyboardPort | None = None,
    keyboard_ledger: WebHostKeyboardLedger | None = None,
) -> WebHostInputCleanupResult:
    """Settle pointer input and release the single focused Web target."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_state = get_web_host_pointer_state() if state is None else state
    _flush_pending_web_pointer_move(
        active_state,
        registry=active_registry,
        pointer_runtime=pointer_runtime,
    )
    pointer_result = settle_active_web_host_pointer(
        registry=active_registry,
        runtime=pointer_runtime,
        state=active_state,
    )
    clear_web_host_focus(
        registry=active_registry,
        state=active_state,
        keyboard_runtime=keyboard_runtime,
        keyboard_ledger=keyboard_ledger,
    )
    return WebHostInputCleanupResult(
        pointer_result=replace(pointer_result, event_kind=WebHostPointerEventKind.BLUR),
    )


def deactivate_all_web_host_input(
    *,
    registry: WebWindowRegistry | None = None,
    pointer_runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
    keyboard_runtime: WebHostKeyboardPort | None = None,
    keyboard_ledger: WebHostKeyboardLedger | None = None,
) -> WebHostInputCleanupResult:
    """Best-effort settle live targets, then unconditionally reset local state."""

    from ..drag.session import finish_drag

    finish_drag("cancelled", "input_deactivated")
    active_registry = get_web_window_registry() if registry is None else registry
    active_state = get_web_host_pointer_state() if state is None else state
    try:
        _flush_pending_web_pointer_move(
            active_state,
            registry=active_registry,
            pointer_runtime=pointer_runtime,
        )
        pointer_result = settle_active_web_host_pointer(
            registry=active_registry,
            runtime=pointer_runtime,
            state=active_state,
        )
    finally:
        try:
            flush_all_web_host_keyboard_ledgers(runtime=keyboard_runtime, ledger=keyboard_ledger)
        finally:
            reset_web_host_keyboard_ledgers(ledger=keyboard_ledger)
            active_registry.blur_all()
            try:
                unbind_platform_text_focus()
            finally:
                try:
                    reset_web_host_pointer_state(state=active_state)
                finally:
                    from .web_cursor import reset_all_web_host_cursors

                    reset_all_web_host_cursors(safe_default=True)
    return WebHostInputCleanupResult(pointer_result=pointer_result)


def _flush_pending_web_pointer_move(
    state: WebHostPointerState,
    *,
    registry: WebWindowRegistry,
    pointer_runtime: WebHostPointerPort | None,
    target_record: WebWindowRecord | None = None,
) -> None:
    owner = state.active_owner
    if owner is None or owner.area_key is None:
        return
    if target_record is not None and not pointer_owner_matches_record(state, target_record):
        return
    from .events.pointer_adapter import flush_pending_web_pointer_move_for_draw

    flush_pending_web_pointer_move_for_draw(
        area_key=owner.area_key,
        display_refresh_hz=None,
        registry=registry,
        pointer_runtime=pointer_runtime,
        state=state,
        force=True,
    )


def reset_all_web_host_input(
    *,
    registry: WebWindowRegistry | None = None,
    state: WebHostPointerState | None = None,
    keyboard_ledger: WebHostKeyboardLedger | None = None,
) -> None:
    """Reset an unreliable/terminal input stream without target IO."""

    from ..drag.session import finish_drag

    finish_drag("cancelled", "input_reset")
    active_registry = get_web_window_registry() if registry is None else registry
    active_state = get_web_host_pointer_state() if state is None else state
    reset_web_host_keyboard_ledgers(ledger=keyboard_ledger)
    active_registry.blur_all()
    try:
        unbind_platform_text_focus()
    finally:
        try:
            reset_web_host_pointer_state(state=active_state)
        finally:
            from .web_cursor import reset_all_web_host_cursors

            reset_all_web_host_cursors(safe_default=True)


__all__ = [
    "WebHostInputCleanupResult",
    "WebHostInputDependencies",
    "blur_all_web_host_input",
    "clear_web_host_focus",
    "deactivate_all_web_host_input",
    "invalidate_web_host_record_input",
    "reset_all_web_host_input",
    "settle_web_host_record_input",
]
