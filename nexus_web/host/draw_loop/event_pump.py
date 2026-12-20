"""WebUI helper event pump for visible host sessions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast

from ...contracts.errors import ignore_exception
from ...contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo
from ...runtime.helper.frame_ready import HelperFrameReady
from ..input.text_focus import sync_pumped_text_focus
from ..window.registry import WebWindowRegistry, get_web_window_registry, registered_session_ids
from .port import GatewayWebHostLoopPort


class WebHostEventPumpPort(Protocol):
    def pump_webui_messages(self, session_id: str) -> int: ...

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


@dataclass(frozen=True, slots=True)
class WebHostFrameReady:
    session_id: str
    frame_sequence: int
    helper_epoch: int


@dataclass(frozen=True, slots=True)
class WebHostPumpResult:
    """Summary of one helper event pump pass."""

    active_session_ids: tuple[str, ...]
    pumped_messages: int
    failed_sessions: tuple[str, ...] = ()
    frame_ready: tuple[WebHostFrameReady, ...] = ()


def frame_ready_for_sessions(
    result: WebHostPumpResult,
    session_ids: tuple[str, ...],
) -> WebHostPumpResult:
    """Keep visual notifications only for sessions currently visible in Blender."""

    visible = frozenset(session_ids)
    frame_ready = tuple(item for item in result.frame_ready if item.session_id in visible)
    if frame_ready == result.frame_ready:
        return result
    return WebHostPumpResult(
        active_session_ids=result.active_session_ids,
        pumped_messages=result.pumped_messages,
        failed_sessions=result.failed_sessions,
        frame_ready=frame_ready,
    )


def pump_web_host_events(
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostEventPumpPort | None = None,
    session_ids: tuple[str, ...] | None = None,
) -> WebHostPumpResult:
    """Pump queued WebUI helper events for registered visible Web windows."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostLoopPort() if runtime is None else runtime
    target_session_ids = registered_session_ids(active_registry) if session_ids is None else session_ids
    if not target_session_ids:
        _flush_deferred_provider_transition()
        return WebHostPumpResult(active_session_ids=(), pumped_messages=0)
    pumped_messages = 0
    failed_sessions: list[str] = []
    frame_ready: list[WebHostFrameReady] = []
    for session_id in target_session_ids:
        try:
            session = active_runtime.get_session(session_id)
        except RuntimeError as exc:
            failed_sessions.append(session_id)
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to read active Web session for event pump",
                throttle_key=f"WebHostDrawLoop:get_session:{session_id}",
            )
            continue
        if session is None or session.status in _TERMINAL_SESSION_STATUSES:
            continue
        try:
            pumped_messages += max(0, active_runtime.pump_webui_messages(session_id))
        except RuntimeError as exc:
            failed_sessions.append(session_id)
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to pump WebUI helper events",
                throttle_key=f"WebHostDrawLoop:pump_webui_messages:{session_id}",
            )
            continue
        take_frame_ready_candidate = getattr(active_runtime, "take_frame_ready", None)
        take_frame_ready = (
            cast(Callable[[str], HelperFrameReady | None], take_frame_ready_candidate)
            if callable(take_frame_ready_candidate)
            else None
        )
        try:
            ready = take_frame_ready(session_id) if take_frame_ready is not None else None
        except RuntimeError as exc:
            failed_sessions.append(session_id)
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to read helper frame-ready notification",
                throttle_key=f"WebHostDrawLoop:take_frame_ready:{session_id}",
            )
            ready = None
        if ready is not None:
            frame_ready.append(
                WebHostFrameReady(
                    session_id=session_id,
                    frame_sequence=ready.frame_sequence,
                    helper_epoch=ready.helper_epoch,
                )
            )
        sync_pumped_text_focus(active_registry, active_runtime, session_id)
    from ..input.web_cursor import sync_active_web_cursor

    sync_active_web_cursor()
    _flush_deferred_provider_transition()
    return WebHostPumpResult(
        active_session_ids=target_session_ids,
        pumped_messages=pumped_messages,
        failed_sessions=tuple(failed_sessions),
        frame_ready=tuple(frame_ready),
    )


def _flush_deferred_provider_transition() -> None:
    from ..resource_io.operations import flush_resource_operation_provider_transition

    try:
        flush_resource_operation_provider_transition()
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to resume provider transition after native Resource IO completion",
            throttle_key="WebHostDrawLoop:provider_transition_wakeup",
        )


__all__ = [
    "WebHostEventPumpPort",
    "WebHostFrameReady",
    "WebHostPumpResult",
    "frame_ready_for_sessions",
    "pump_web_host_events",
]
