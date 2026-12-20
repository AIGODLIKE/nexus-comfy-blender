"""Formal Web host keyboard focus and forwarding."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ....contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ....contracts.errors import WebSessionError, ignore_exception
from ....contracts.session import WebSessionInfo
from ....contracts.types import WebInputEvent
from ....runtime.input.keyboard import (
    WebKeyboardCommand,
    WebKeyboardInputKind,
    build_keyboard_key_command,
    build_keyboard_text_command,
)
from ....runtime.input.protocol import WEB_POINTER_MODIFIER_CTRL, WEB_POINTER_MODIFIER_META
from ..._port_helpers import active_session_by_id, no_helper_result
from ...window.registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry
from ..pointer import WebHostPointerState, get_web_host_pointer_state
from .ledger import (
    WebHostKeyboardLedger,
    discard_keyboard_key,
    discard_keyboard_suppressed_key,
    get_web_host_keyboard_ledger,
    keyboard_ledger_has_key,
    keyboard_ledger_has_suppressed_key,
    record_keyboard_key_down,
    record_keyboard_suppressed_key,
)
from .port import GatewayWebHostKeyboardPort, WebHostKeyboardPort

_NO_HELPER_RESULT = no_helper_result("No Web keyboard command was dispatched.")


class _KeyboardRouteDisposition(StrEnum):
    PASS_THROUGH = "pass_through"
    CONSUME = "consume"
    FORWARD = "forward"


@dataclass(frozen=True, slots=True)
class _KeyboardSuppressionTransition:
    key_name: str
    held: bool


@dataclass(frozen=True, slots=True)
class _KeyboardRouteDecision:
    disposition: _KeyboardRouteDisposition
    commands: tuple[WebKeyboardCommand, ...] = ()
    suppression_transition: _KeyboardSuppressionTransition | None = None


_PASS_THROUGH_ROUTE = _KeyboardRouteDecision(_KeyboardRouteDisposition.PASS_THROUGH)
_CONSUME_ROUTE = _KeyboardRouteDecision(_KeyboardRouteDisposition.CONSUME)


@dataclass(frozen=True, slots=True)
class WebHostKeyboardDispatchResult:
    """Summary of one keyboard dispatch pass."""

    focused_record: WebWindowRecord | None = None
    session: WebSessionInfo | None = None
    command: WebKeyboardCommand | None = None
    helper_result: WebHelperProcessInfo = _NO_HELPER_RESULT
    consumed: bool = False
    passed_through: bool = True
    failed: bool = False


def _apply_suppression_transition(
    ledger: WebHostKeyboardLedger,
    *,
    session_id: str,
    transition: _KeyboardSuppressionTransition,
) -> None:
    if transition.held:
        record_keyboard_suppressed_key(ledger, session_id=session_id, key_name=transition.key_name)
    else:
        discard_keyboard_suppressed_key(ledger, session_id=session_id, key_name=transition.key_name)


def _quarantine_failed_key_down(
    ledger: WebHostKeyboardLedger,
    *,
    session_id: str,
    command: WebKeyboardCommand,
) -> None:
    if command.kind == WebKeyboardInputKind.KEY_DOWN:
        record_keyboard_suppressed_key(ledger, session_id=session_id, key_name=command.payload)


def dispatch_web_host_keyboard_event(
    event: WebInputEvent,
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostKeyboardPort | None = None,
    state: WebHostPointerState | None = None,
    ledger: WebHostKeyboardLedger | None = None,
) -> WebHostKeyboardDispatchResult:
    """Forward one keyboard event to the focused formal Web window."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostKeyboardPort() if runtime is None else runtime
    active_state = get_web_host_pointer_state() if state is None else state
    active_ledger = get_web_host_keyboard_ledger() if ledger is None else ledger
    _flush_pointer_ordering_barrier(active_state, registry=active_registry)
    focus = _focused_target(
        registry=active_registry,
        runtime=active_runtime,
        state=active_state,
        ledger=active_ledger,
    )
    if focus is None:
        return WebHostKeyboardDispatchResult()
    record, session = focus
    key_command = build_keyboard_key_command(event)
    paste_result = _dispatch_external_file_paste_if_needed(event, key_command, record=record, session=session)
    if paste_result is not None:
        return paste_result
    route = _route_for_event(event, key_command, session_id=session.session_id, ledger=active_ledger)
    if route.disposition == _KeyboardRouteDisposition.PASS_THROUGH:
        return WebHostKeyboardDispatchResult(focused_record=record, session=session)
    if route.disposition == _KeyboardRouteDisposition.CONSUME:
        if route.suppression_transition is not None:
            _apply_suppression_transition(
                active_ledger,
                session_id=session.session_id,
                transition=route.suppression_transition,
            )
        return WebHostKeyboardDispatchResult(
            focused_record=record,
            session=session,
            consumed=True,
            passed_through=False,
        )
    commands = route.commands
    attempted_command = commands[0]
    try:
        helper_result = _NO_HELPER_RESULT
        for command in commands:
            attempted_command = command
            helper_result = active_runtime.dispatch_keyboard_input(session.session_id, command)
            if helper_result.status != WebHelperStatus.RUNNING:
                _quarantine_failed_key_down(
                    active_ledger,
                    session_id=session.session_id,
                    command=command,
                )
                break
            _apply_ledger_transition(active_ledger, session_id=session.session_id, command=command)
    except (RuntimeError, WebSessionError) as exc:
        _quarantine_failed_key_down(
            active_ledger,
            session_id=session.session_id,
            command=attempted_command,
        )
        ignore_exception(
            "WebHostKeyboard",
            exc,
            "failed to forward Web host keyboard input",
            throttle_key=f"WebHostKeyboard:dispatch:{session.session_id}:{commands[0].kind.value}",
        )
        return WebHostKeyboardDispatchResult(
            focused_record=record,
            session=session,
            command=commands[0],
            helper_result=_NO_HELPER_RESULT,
            consumed=True,
            passed_through=False,
            failed=True,
        )
    failed = helper_result.status != WebHelperStatus.RUNNING
    return WebHostKeyboardDispatchResult(
        focused_record=record,
        session=session,
        command=commands[0],
        helper_result=helper_result,
        consumed=True,
        passed_through=False,
        failed=failed,
    )


def _flush_pointer_ordering_barrier(
    state: WebHostPointerState,
    *,
    registry: WebWindowRegistry,
) -> None:
    from ..pointer.scheduling import flush_pending_web_pointer_ordering_barrier

    flush_pending_web_pointer_ordering_barrier(state, registry=registry)


def _apply_ledger_transition(ledger: WebHostKeyboardLedger, *, session_id: str, command: WebKeyboardCommand) -> None:
    if command.kind == WebKeyboardInputKind.KEY_DOWN:
        record_keyboard_key_down(ledger, session_id=session_id, key_name=command.payload)
    elif command.kind == WebKeyboardInputKind.KEY_UP:
        discard_keyboard_key(ledger, session_id=session_id, key_name=command.payload)


_IME_OWNED_CONTROL_KEYS = frozenset({"SPACE", "RET", "NUMPAD_ENTER"})


def _consume_ime_owned_key(event: WebInputEvent) -> bool | None:
    if event.key not in _IME_OWNED_CONTROL_KEYS or not (event.is_key_press or event.raw_value == "RELEASE"):
        return None
    from ..ime.platform_binding import get_web_host_ime_binding

    binding = get_web_host_ime_binding()
    if event.key == "SPACE":
        return binding.consume_space_key(pressed=event.is_key_press)
    return binding.consume_enter_key(
        pressed=event.is_key_press,
        numpad=event.key == "NUMPAD_ENTER",
    )


def _route_for_event(
    event: WebInputEvent,
    key_command: WebKeyboardCommand | None,
    *,
    session_id: str,
    ledger: WebHostKeyboardLedger,
) -> _KeyboardRouteDecision:
    if event.raw_type == "TEXTINPUT":
        return _route_textinput(event)
    ime_key_owned = _consume_ime_owned_key(event)
    if event.is_key_press:
        return _route_key_press(
            event,
            key_command,
            session_id=session_id,
            ledger=ledger,
            ime_key_owned=ime_key_owned,
        )
    if event.raw_value == "RELEASE":
        return _route_key_release(key_command, session_id=session_id, ledger=ledger)
    return _PASS_THROUGH_ROUTE


def _route_textinput(event: WebInputEvent) -> _KeyboardRouteDecision:
    if not event.unicode:
        return _PASS_THROUGH_ROUTE
    if _ime_owns_textinput(event.unicode):
        return _CONSUME_ROUTE
    text_command = build_keyboard_text_command(event)
    if text_command is None:
        return _PASS_THROUGH_ROUTE
    return _KeyboardRouteDecision(_KeyboardRouteDisposition.FORWARD, (text_command,))


def _route_key_press(
    event: WebInputEvent,
    key_command: WebKeyboardCommand | None,
    *,
    session_id: str,
    ledger: WebHostKeyboardLedger,
    ime_key_owned: bool | None,
) -> _KeyboardRouteDecision:
    has_meta = key_command is not None and bool(key_command.modifiers & WEB_POINTER_MODIFIER_META)
    text_command = None if has_meta else build_keyboard_text_command(event)
    blocked = _ime_blocks_raw_text_input() if ime_key_owned is None else ime_key_owned
    if ime_key_owned is not None and key_command is not None and event.key in _IME_OWNED_CONTROL_KEYS:
        # Repeats retain the first host press's ownership, including after a
        # native release that is still queued ahead of Blender's release.
        if keyboard_ledger_has_suppressed_key(ledger, session_id=session_id, key_name=key_command.payload):
            blocked = True
        elif keyboard_ledger_has_key(ledger, session_id=session_id, key_name=key_command.payload):
            blocked = False
    if blocked and _is_raw_text_gesture(event, text_command):
        # Composition is in progress: silence both channels for plain-text
        # gestures (letters/digits/punctuation/space) so the page never sees
        # a candidate keystroke, but editing/navigation/function keys (e.g.
        # Backspace to edit a candidate, Ctrl+C) must keep working -- they
        # never reach this branch since they never produce a text command
        # and are not SPACE.
        if key_command is None:
            return _CONSUME_ROUTE
        transition = _KeyboardSuppressionTransition(key_name=key_command.payload, held=True)
        return _KeyboardRouteDecision(
            _KeyboardRouteDisposition.CONSUME,
            suppression_transition=transition,
        )
    commands = tuple(command for command in (key_command, text_command) if command is not None)
    if not commands:
        return _PASS_THROUGH_ROUTE
    return _KeyboardRouteDecision(_KeyboardRouteDisposition.FORWARD, commands)


def _route_key_release(
    key_command: WebKeyboardCommand | None,
    *,
    session_id: str,
    ledger: WebHostKeyboardLedger,
) -> _KeyboardRouteDecision:
    # Never gated on the current IME state: releases settle the ownership
    # established by their matching presses, regardless of whether the IME
    # is still composing now.
    if key_command is None:
        return _PASS_THROUGH_ROUTE
    key_name = key_command.payload
    if keyboard_ledger_has_key(ledger, session_id=session_id, key_name=key_name):
        return _KeyboardRouteDecision(_KeyboardRouteDisposition.FORWARD, (key_command,))
    if keyboard_ledger_has_suppressed_key(ledger, session_id=session_id, key_name=key_name):
        transition = _KeyboardSuppressionTransition(key_name=key_name, held=False)
        return _KeyboardRouteDecision(
            _KeyboardRouteDisposition.CONSUME,
            suppression_transition=transition,
        )
    return _PASS_THROUGH_ROUTE


def _is_raw_text_gesture(event: WebInputEvent, text_command: WebKeyboardCommand | None) -> bool:
    # Mirrors the pre-existing IME composition gate: only "plain text" gestures
    # are silenced while a candidate window is open. Space and Enter are control
    # keys on the wire (their character is helper-supplied), but commit/confirm
    # text in IME composition, so they are gated alongside text commands.
    if text_command is not None and text_command.payload:
        return True
    return event.key in _IME_OWNED_CONTROL_KEYS


def _focused_target(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostKeyboardPort,
    state: WebHostPointerState,
    ledger: WebHostKeyboardLedger,
) -> tuple[WebWindowRecord, WebSessionInfo] | None:
    if state.focused_window_key is None or state.focused_session_id is None:
        return None
    plugin_id, window_key = state.focused_window_key
    record = registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None or record.session_id != state.focused_session_id:
        _clear_focus(registry=registry, runtime=runtime, state=state, ledger=ledger, target_live=False)
        return None
    session = _active_session_by_id(runtime, state.focused_session_id)
    if session is None:
        _clear_focus(registry=registry, runtime=runtime, state=state, ledger=ledger, target_live=False)
        return None
    from ..text_focus import sync_platform_text_focus

    sync_platform_text_focus(record, session, state=state)
    return record, session


def _active_session_by_id(runtime: WebHostKeyboardPort, session_id: str) -> WebSessionInfo | None:
    return active_session_by_id(runtime, session_id, label="WebHostKeyboard", subject="keyboard")


def _clear_focus(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostKeyboardPort,
    state: WebHostPointerState,
    ledger: WebHostKeyboardLedger,
    target_live: bool,
) -> None:
    from ..cleanup import clear_web_host_focus

    clear_web_host_focus(
        registry=registry,
        state=state,
        keyboard_runtime=runtime,
        keyboard_ledger=ledger,
        target_live=target_live,
    )


def _ime_owns_textinput(char: str) -> bool:
    # Committed IME text reaches the page via the platform IME result callback, so
    # consume its echoed Blender TEXTINPUT (dedup) to avoid double insertion;
    # while composing, consume raw pinyin TEXTINPUT for the same reason. These
    # events are IME-owned even though they intentionally produce no helper
    # command, so they must never pass through to Blender.
    from ..ime.platform_binding import get_web_host_ime_binding

    binding = get_web_host_ime_binding()
    if binding.consume_deduped_system_textinput(char):
        return True
    return binding.should_block_raw_text_input()


def _ime_blocks_raw_text_input() -> bool:
    from ..ime.platform_binding import get_web_host_ime_binding

    return get_web_host_ime_binding().should_block_raw_text_input()


def _dispatch_external_file_paste_if_needed(
    event: WebInputEvent,
    key_command: WebKeyboardCommand | None,
    *,
    record: WebWindowRecord,
    session: WebSessionInfo,
) -> WebHostKeyboardDispatchResult | None:
    if (
        key_command is None
        or key_command.kind != WebKeyboardInputKind.KEY_DOWN
        or key_command.payload != "v"
        or event.has_alt
        or event.has_shift
        or not (
            event.has_primary_shortcut_modifier
            or key_command.modifiers & (WEB_POINTER_MODIFIER_CTRL | WEB_POINTER_MODIFIER_META)
        )
    ):
        return None
    clipboard_content_detected = False
    try:
        from ....backend import current_clipboard_file_paths, read_clipboard_bitmap_png
        from ..external_files import (
            dispatch_clipboard_bitmap_paste,
            dispatch_external_file_import,
            record_accepts_bitmap_paste,
        )

        # Clipboard file paths take priority (drag/file paste is host-owned). A
        # raw bitmap is only taken over when the window opts in via paste_image;
        # otherwise Ctrl+V stays with the page so a canvas handling the browser
        # paste event (e.g. tldraw) keeps working.
        paths = current_clipboard_file_paths()
        if paths:
            clipboard_content_detected = True
            dispatch_external_file_import(
                record=record, session=session, paths=paths, source="paste", client_point=None
            )
            return _consumed_paste_result(record, session)
        if record_accepts_bitmap_paste(record):
            png_bytes = read_clipboard_bitmap_png()
            if png_bytes:
                clipboard_content_detected = True
                dispatch_clipboard_bitmap_paste(record=record, session=session, png_bytes=png_bytes)
                return _consumed_paste_result(record, session)
        return None
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostKeyboard",
            exc,
            "failed to dispatch external file paste",
            throttle_key=f"WebHostKeyboard:external_file_paste:{session.session_id}",
        )
        return WebHostKeyboardDispatchResult(
            focused_record=record,
            session=session,
            helper_result=_NO_HELPER_RESULT,
            consumed=clipboard_content_detected,
            passed_through=not clipboard_content_detected,
            failed=True,
        )


def _consumed_paste_result(record: WebWindowRecord, session: WebSessionInfo) -> WebHostKeyboardDispatchResult:
    return WebHostKeyboardDispatchResult(
        focused_record=record,
        session=session,
        helper_result=_NO_HELPER_RESULT,
        consumed=True,
        passed_through=False,
    )


__all__ = [
    "WebHostKeyboardDispatchResult",
    "dispatch_web_host_keyboard_event",
]
