"""Shared helpers for formal Web host input forwarding modules."""

from __future__ import annotations

from typing import Protocol

from ..contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ..contracts.errors import WebSessionError, ignore_exception
from ..contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo


class _SessionGetter(Protocol):
    """Minimal port surface needed to read one host session."""

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


def no_helper_result(message: str) -> WebHelperProcessInfo:
    """Build the stopped-helper sentinel used when no command was dispatched."""

    return WebHelperProcessInfo(
        status=WebHelperStatus.STOPPED,
        pid=None,
        executable=None,
        working_dir=None,
        data_root=None,
        started_at_monotonic=None,
        last_exit_code=None,
        restart_count=0,
        message=message,
    )


def active_session_by_id(
    runtime: _SessionGetter,
    session_id: str,
    *,
    label: str,
    subject: str,
) -> WebSessionInfo | None:
    """Return one active session by id, defending against lookup failures."""

    try:
        session = runtime.get_session(session_id)
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            label,
            exc,
            f"failed to read Web host {subject} session",
            throttle_key=f"{label}:get_session:{session_id}",
        )
        return None
    if session is None or session.status in _INACTIVE_SESSION_STATUSES:
        return None
    return session


__all__ = [
    "active_session_by_id",
    "no_helper_result",
]
