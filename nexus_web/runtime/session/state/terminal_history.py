"""Bounded retention of terminal Web-session diagnostics."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from ....contracts.session import _TERMINAL_SESSION_STATUSES
from .records import SessionRecord


def _new_session_ids() -> deque[str]:
    return deque()


@dataclass(slots=True)
class TerminalSessionHistory:
    max_records: int
    session_ids: deque[str] = field(default_factory=_new_session_ids)

    def retain(self, record: SessionRecord, sessions: dict[str, SessionRecord]) -> None:
        self.note(record)
        self.prune(sessions)

    def note(self, record: SessionRecord) -> None:
        if record.status not in _TERMINAL_SESSION_STATUSES:
            return
        try:
            self.session_ids.remove(record.session_id)
        except ValueError:
            pass
        self.session_ids.append(record.session_id)

    def prune(self, sessions: dict[str, SessionRecord]) -> None:
        while len(self.session_ids) > self.max_records:
            session_id = self.session_ids.popleft()
            record = sessions.get(session_id)
            if record is None or record.status not in _TERMINAL_SESSION_STATUSES:
                continue
            sessions.pop(session_id, None)


__all__ = ["TerminalSessionHistory"]
