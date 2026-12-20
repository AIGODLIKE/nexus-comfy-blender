"""Process-wide Web refresh budget.

All visible Web sessions share one global refresh budget so a
plugin cannot open an unbounded number of pages and starve the rest
of the surface. The process-wide instance is held in a shared slot by
:func:`get_process_refresh_budget` and injected into the runtime session
store, so the cap survives store re-creation instead of silently resetting
to a fresh per-store budget. A store built without an injected budget falls
back to a private one (used in tests). The budget is a simple counter: each
visible session acquires one slot when it is created, and the slot is released
when the session closes.

The budget is *independent* of the native bridge's own slot limit.
The native bridge can still fail with ``slot_limit_reached`` when the
CEF process is exhausted; this budget catches the more common case
where a plugin keeps opening new windows without waiting for
existing ones to settle.

Plugin-level performance isolation is not promised: every visible
session enters the same FIFO and the same maximum.
"""

from __future__ import annotations

import threading
from typing import cast

from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...identity.resolution import shared_namespace
from ...sharing.owner_state import get_or_create_owned_state

DEFAULT_REFRESH_BUDGET: int = 8

_BUDGET_NAMESPACE = shared_namespace("session")
_BUDGET_NAME = "refresh_budget"


class RefreshBudget:
    """Process-wide budget that owns the ``active_sessions`` counter.

    Uses a closure-held :class:`threading.Lock` and ``set`` rather than
    ``@dataclass(slots=True)`` mutable fields so the runtime
    attributes can be assigned in ``__init__`` without breaking the
    frozen-after-creation contract that dataclass slots imply.
    """

    def __init__(self, max_active: int = DEFAULT_REFRESH_BUDGET) -> None:
        if max_active < 1:
            raise ValueError(f"Web refresh budget must be at least 1, got {max_active}.")
        self.max_active = max_active
        self._lock = threading.Lock()
        self._active_session_ids: set[str] = set()

    def acquire(self, session_id: str) -> None:
        """Reserve one refresh slot for ``session_id``.

        Raises :class:`WebSessionError` with code
        ``refresh_budget_exceeded`` when the budget is full.
        """

        if not session_id:
            raise ValueError("RefreshBudget.acquire requires a non-empty session_id.")
        with self._lock:
            if len(self._active_session_ids) >= self.max_active:
                raise WebSessionError(
                    WebSessionErrorCode.REFRESH_BUDGET_EXCEEDED,
                    (
                        f"Web refresh budget is full ({self.max_active} active). "
                        "Close an existing window before opening a new one."
                    ),
                )
            self._active_session_ids.add(session_id)

    def release(self, session_id: str) -> bool:
        """Return one refresh slot. Returns ``True`` if the slot was held."""

        with self._lock:
            if session_id in self._active_session_ids:
                self._active_session_ids.discard(session_id)
                return True
            return False

    def active_count(self) -> int:
        with self._lock:
            return len(self._active_session_ids)


def get_process_refresh_budget() -> RefreshBudget:
    """Return the process-shared visible-session refresh budget.

    The cap is process-wide by contract, so the budget must outlive any single
    WebSessionStore. It lives in a process-shared slot (mirroring the helper
    pool) instead of being constructed per store, so the global limit survives
    store re-creation rather than resetting to a fresh per-store cap.
    """

    budget = cast(
        object,
        get_or_create_owned_state(
            namespace=_BUDGET_NAMESPACE,
            name=_BUDGET_NAME,
            state_kind="runtime.session.refresh_budget",
            state_abi=1,
            factory=lambda: RefreshBudget(max_active=DEFAULT_REFRESH_BUDGET),
        ),
    )
    if not isinstance(budget, RefreshBudget):
        raise RuntimeError("Nexus UI Web refresh budget shared slot is invalid.")
    return budget


__all__ = [
    "DEFAULT_REFRESH_BUDGET",
    "RefreshBudget",
    "get_process_refresh_budget",
]
