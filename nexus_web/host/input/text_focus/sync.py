"""Sync helper-reported text focus into the platform IME binding."""

from __future__ import annotations

from typing import Protocol

from ....contracts.errors import ignore_exception
from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo
from ...window.registry import WebWindowRecord, WebWindowRegistry


class WebHostTextFocusSessionPort(Protocol):
    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


def sync_pumped_text_focus(
    registry: WebWindowRegistry,
    runtime: WebHostTextFocusSessionPort,
    session_id: str,
) -> None:
    record = _record_for_session(registry, session_id)
    if record is None:
        return
    try:
        session = runtime.get_session(session_id)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to read Web session text focus",
            throttle_key=f"WebHostDrawLoop:text_focus:{session_id}",
        )
        return
    if session is None or session.status in _TERMINAL_SESSION_STATUSES:
        return
    from ..pointer.state import get_web_host_pointer_state
    from .platform import sync_platform_text_focus

    sync_platform_text_focus(record, session, state=get_web_host_pointer_state())


def _record_for_session(registry: WebWindowRegistry, session_id: str) -> WebWindowRecord | None:
    for record in registry.list_records():
        if record.session_id == session_id:
            return record
    return None


__all__ = ["WebHostTextFocusSessionPort", "sync_pumped_text_focus"]
