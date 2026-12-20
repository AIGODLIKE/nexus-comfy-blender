"""Formal Web host IME composition and candidate positioning."""

from __future__ import annotations

from ....contracts.availability import WebHelperStatus
from ....contracts.errors import WebSessionError, ignore_exception
from ....contracts.session import WebSessionInfo
from ....runtime.input.ime.commands import WebIMECommand, WebIMEInputKind
from ....runtime.input.ime.text_ranges import utf16_offset
from ...window.registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry
from ..pointer import WebHostPointerState, clear_web_host_ime_state, get_web_host_pointer_state
from .candidate import (
    COMPOSITION_RECT_SOURCES,
    COMPOSITION_SEED_RECT_SOURCES,
    IDLE_PROBE_RECT_SOURCES,
    PROBE_RECT_SOURCES,
    composition_pre_dispatch_rect,
    refresh_composition_candidate_rect,
    refresh_web_host_ime_candidate_rect,
)
from .contracts import (
    _NO_HELPER_RESULT,
    WebHostIMECandidateRect,
    WebHostIMEDispatchResult,
    WebHostIMEPort,
    WebHostIMEProbeResult,
)
from .port import GatewayWebHostIMEPort
from .target import clear_focus, dispatch_target_for_command, record_key

_TERMINAL_IME_INPUT_KINDS: frozenset[WebIMEInputKind] = frozenset(
    {
        WebIMEInputKind.COMMIT,
        WebIMEInputKind.FINISH,
        WebIMEInputKind.CANCEL,
    }
)


def set_web_host_ime_composition(
    text: str,
    *,
    selection_from: int | None = None,
    selection_to: int | None = None,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostIMEPort | None = None,
    state: WebHostPointerState | None = None,
) -> WebHostIMEDispatchResult:
    """Set or cancel composition, converting Python selection indices for CEF."""

    if not text:
        return dispatch_web_host_ime_command(
            WebIMECommand(kind=WebIMEInputKind.CANCEL),
            registry=registry,
            runtime=runtime,
            state=state,
            refresh_candidate_rect=False,
        )
    command = WebIMECommand(
        kind=WebIMEInputKind.SET_COMPOSITION,
        text=text,
        selection_from=_selection_index(selection_from, text),
        selection_to=_selection_index(selection_to, text),
    )
    return dispatch_web_host_ime_command(
        command,
        registry=registry,
        runtime=runtime,
        state=state,
        refresh_candidate_rect=True,
    )


def commit_web_host_ime_text(
    text: str,
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostIMEPort | None = None,
    state: WebHostPointerState | None = None,
) -> WebHostIMEDispatchResult:
    """Commit one IME result into the focused Web window."""

    if not text:
        return WebHostIMEDispatchResult()
    return dispatch_web_host_ime_command(
        WebIMECommand(kind=WebIMEInputKind.COMMIT, text=text),
        registry=registry,
        runtime=runtime,
        state=state,
        refresh_candidate_rect=False,
    )


def dispatch_web_host_ime_command(
    command: WebIMECommand,
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostIMEPort | None = None,
    state: WebHostPointerState | None = None,
    refresh_candidate_rect: bool = True,
) -> WebHostIMEDispatchResult:
    """Forward one IME command to the active formal Web IME target."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostIMEPort() if runtime is None else runtime
    active_state = get_web_host_pointer_state() if state is None else state
    from ..pointer.scheduling import flush_pending_web_pointer_ordering_barrier

    flush_pending_web_pointer_ordering_barrier(active_state, registry=active_registry)
    focus = dispatch_target_for_command(
        command,
        registry=active_registry,
        runtime=active_runtime,
        state=active_state,
    )
    if focus is None:
        return WebHostIMEDispatchResult(command=command)
    record, session = focus
    pre_dispatch_rect = composition_pre_dispatch_rect(
        command,
        refresh_candidate_rect=refresh_candidate_rect,
        runtime=active_runtime,
        session_id=session.session_id,
    )
    if pre_dispatch_rect is not None and pre_dispatch_rect.failed:
        return _failed_dispatch_result(record=record, session=session, command=command)
    try:
        helper_result = active_runtime.dispatch_ime_input(session.session_id, command)
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostIME",
            exc,
            "failed to forward Web host IME input",
            throttle_key=f"WebHostIME:dispatch:{session.session_id}:{command.kind.value}",
        )
        return _failed_dispatch_result(record=record, session=session, command=command)
    failed = helper_result.status != WebHelperStatus.RUNNING
    probe = None
    if failed:
        clear_focus(registry=active_registry, state=active_state)
    elif command.kind == WebIMEInputKind.SET_COMPOSITION:
        active_state.ime_session_id = session.session_id
        active_state.ime_window_key = record_key(record)
        probe = refresh_composition_candidate_rect(
            refresh_candidate_rect=refresh_candidate_rect,
            pre_dispatch_rect=pre_dispatch_rect,
            registry=active_registry,
            runtime=active_runtime,
            state=active_state,
        )
    elif command.kind in _TERMINAL_IME_INPUT_KINDS:
        clear_web_host_ime_state(active_state)
    candidate_rect = None if probe is None else probe.candidate_rect
    probe_failed = False if probe is None else probe.failed
    return WebHostIMEDispatchResult(
        focused_record=record,
        session=session,
        command=command,
        helper_result=helper_result,
        probe_result=probe,
        candidate_rect=candidate_rect,
        consumed=not failed,
        passed_through=failed,
        failed=failed or probe_failed,
    )


def _failed_dispatch_result(
    *,
    record: WebWindowRecord,
    session: WebSessionInfo,
    command: WebIMECommand,
) -> WebHostIMEDispatchResult:
    return WebHostIMEDispatchResult(
        focused_record=record,
        session=session,
        command=command,
        helper_result=_NO_HELPER_RESULT,
        consumed=False,
        passed_through=True,
        failed=True,
    )


def _selection_index(value: int | None, text: str) -> int | None:
    if value is None:
        return None
    return utf16_offset(text, int(value))


__all__ = [
    "COMPOSITION_RECT_SOURCES",
    "COMPOSITION_SEED_RECT_SOURCES",
    "GatewayWebHostIMEPort",
    "IDLE_PROBE_RECT_SOURCES",
    "PROBE_RECT_SOURCES",
    "WebHostIMECandidateRect",
    "WebHostIMEDispatchResult",
    "WebHostIMEPort",
    "WebHostIMEProbeResult",
    "commit_web_host_ime_text",
    "dispatch_web_host_ime_command",
    "refresh_web_host_ime_candidate_rect",
    "set_web_host_ime_composition",
]
