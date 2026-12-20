"""Consume retained page failures only after the existing teardown completes."""

from __future__ import annotations

from typing import Protocol

from ....contracts.errors import WebSessionErrorCode
from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo
from ...helper.page_faults import PageFault
from ...helper.ports import HelperSessionRegistryPort
from ..state.store import WebSessionStore
from ..surface.lifecycle import VisibleSurfaceLifecycle


class _MarkSessionError(Protocol):
    def __call__(self, session_id: str, *, code: WebSessionErrorCode, message: str) -> WebSessionInfo: ...


class PageFaultConsumer:
    def __init__(
        self,
        registry: HelperSessionRegistryPort,
        store: WebSessionStore,
        lifecycle: VisibleSurfaceLifecycle,
        mark_error: _MarkSessionError,
    ) -> None:
        self._registry = registry
        self._store = store
        self._lifecycle = lifecycle
        self._mark_error = mark_error
        self._cleaned: set[PageFault] = set()
        self.has_pending_faults = False

    def collect(self) -> None:
        faults = self._registry.read_page_faults()
        self.has_pending_faults = bool(faults)
        self._cleaned.intersection_update(faults)
        for fault in faults:
            if fault in self._cleaned:
                self._registry.acknowledge_page_fault(fault)
                continue
            session = self._store.get_session(fault.surface_id)
            if self._is_stale(fault, session):
                self._cleaned.add(fault)
                self._registry.acknowledge_page_fault(fault)
                continue
            message = f"Web page communication failed: {fault.reason}"
            if session is not None and session.status not in _TERMINAL_SESSION_STATUSES:
                self._mark_error(session.session_id, code=WebSessionErrorCode.HELPER_UNAVAILABLE, message=message)
            self._store.record_terminal_page_fault(fault.surface_id, message)
            if self._lifecycle.can_acknowledge_page_fault(fault.surface_id):
                self._cleaned.add(fault)
                self._registry.acknowledge_page_fault(fault)

    def _is_stale(self, fault: PageFault, session: WebSessionInfo | None) -> bool:
        helper = self._registry.helper_for_session(fault.surface_id)
        page = self._store.current_page_generation(fault.surface_id)
        context = self._store.current_context_identity(fault.surface_id)
        stale = (helper is not None and not helper.owns_page_fault(fault)) or (
            page is not None
            and (
                (page[0] == fault.epoch and fault.page_generation < page[1])
                or (helper is None and page[0] != fault.epoch)
                or (
                    page == (fault.epoch, fault.page_generation)
                    and context is not None
                    and context[0] != fault.document_id
                )
            )
        )
        return stale or (helper is None and session is not None and session.status not in _TERMINAL_SESSION_STATUSES)
