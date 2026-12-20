"""Web session state coordination."""

from __future__ import annotations

import time
from collections.abc import Callable, Collection
from dataclasses import replace
from typing import Protocol

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.interaction import WebDocumentMetrics, WebDragSnapshot, WebHitSnapshot, WebTextFocusSnapshot
from ....contracts.session import (
    _TERMINAL_SESSION_STATUSES,
    WebSessionInfo,
    WebSessionRequest,
    WebSessionStatus,
    WebSessionSummary,
)
from ....contracts.window import WebWindowRect
from ...geometry import WebSessionGeometry
from ...window_target import WebWindowTarget, normalize_window_key
from . import transitions
from .records import _SHARED_HELPER_KEY, SessionRecord, empty_slot_info, new_session_id
from .request_validation import browser_state_key, validate_session_request
from .slot_table import SlotLease, WebSlotTable
from .snapshots import context_identity, session_info, session_summary
from .terminal_history import TerminalSessionHistory

# 8 slots: conservative before configure_max_slots() reports native capacity,
# avoiding allocations beyond a bridge that has not completed its self-check.
_DEFAULT_MAX_SLOTS = 8
_DEFAULT_MAX_TERMINAL_SESSIONS = 12


class _RefreshBudgetLike(Protocol):
    def acquire(self, session_id: str) -> None: ...

    def release(self, session_id: str) -> bool: ...


class WebSessionStore:
    """Coordinate session transitions, slot ownership, and refresh leases.

    INTENTIONAL_COORDINATOR: state transitions, slot storage, snapshots, and
    terminal-history retention remain delegated to focused modules.
    """

    def __init__(
        self,
        *,
        max_slots: int = _DEFAULT_MAX_SLOTS,
        max_terminal_sessions: int = _DEFAULT_MAX_TERMINAL_SESSIONS,
        refresh_budget: _RefreshBudgetLike | None = None,
    ) -> None:
        self._slots = WebSlotTable(max_slots=max_slots)
        self._sessions: dict[str, SessionRecord] = {}
        self._terminal_history = TerminalSessionHistory(max_records=max(0, max_terminal_sessions))
        # Use the shared default capacity when no refresh budget is injected.
        from ..refresh_budget import DEFAULT_REFRESH_BUDGET, RefreshBudget

        self._refresh_budget: _RefreshBudgetLike = (
            RefreshBudget(max_active=DEFAULT_REFRESH_BUDGET) if refresh_budget is None else refresh_budget
        )

    def configure_max_slots(self, max_slots: int) -> None:
        self._slots.configure_max_slots(max_slots)

    def quarantined_slot_count(self) -> int:
        return self._slots.quarantined_count()

    def create_waiting_session(
        self,
        request: WebSessionRequest,
        *,
        unavailable_slot_ids: Collection[int] = (),
    ) -> WebSessionInfo:
        """Create an empty session and reserve a bridge slot."""

        validate_session_request(request)
        browser_key = browser_state_key(request)
        window_key = normalize_window_key(request.window_key)
        session_id = new_session_id()
        self._refresh_budget.acquire(session_id)
        lease = self._slots.reserve(
            session_id,
            unavailable_slot_ids=unavailable_slot_ids,
        )
        if lease is None:
            self._release_refresh_budget_id(session_id)
            raise WebSessionError(WebSessionErrorCode.SLOT_LIMIT_REACHED, "Web slot limit reached.")

        slot_snapshot = self._slots.snapshot(slot_id=lease.slot_id, session_id=session_id)
        if slot_snapshot is None:
            self._slots.release(lease)
            self._release_refresh_budget_id(session_id)
            raise WebSessionError(WebSessionErrorCode.SLOT_STATE_ERROR, "Web slot reservation was not recorded.")

        now = time.monotonic()
        record = SessionRecord(
            session_id=session_id,
            client_key=request.client_key,
            request=request,
            helper_key=_SHARED_HELPER_KEY,
            browser_state_key=browser_key,
            surface_id=session_id,
            status=WebSessionStatus.NEW,
            slot_id=lease.slot_id,
            slot_snapshot=slot_snapshot,
            browser_id=None,
            document_id=None,
            connection_epoch=1,
            current_url=request.source.value,
            title=None,
            can_go_back=False,
            can_go_forward=False,
            loading=True,
            hidden=False,
            created_at_monotonic=now,
            updated_at_monotonic=now,
            error_code=None,
            message="Web session created.",
            refresh_budget_lease_id=session_id,
            window_key=window_key,
        )
        self._sessions[session_id] = record

        transitions.transition(record, WebSessionStatus.CHECKING, "Web session preflight passed.")
        transitions.transition(record, WebSessionStatus.STARTING_HELPER, "Nexus UI Web helper is ready.")
        transitions.transition(record, WebSessionStatus.STARTING_SLOT, "Web slot is reserved.")
        running_snapshot = self._slots.mark_running(lease)
        if running_snapshot is None:
            self._sessions.pop(session_id, None)
            self._slots.release(lease)
            self._release_refresh_budget(record)
            raise WebSessionError(WebSessionErrorCode.SLOT_STATE_ERROR, "Web slot reservation did not reach running.")
        record.slot_snapshot = running_snapshot
        transitions.transition(
            record,
            WebSessionStatus.WAITING_FIRST_FRAME,
            "Web session is waiting for the first frame; frame transport is not connected yet.",
        )
        return self._info(record)

    def create_slot_pending_session(self, request: WebSessionRequest) -> WebSessionInfo:
        """Create a non-terminal session that is waiting in the physical-slot FIFO."""

        validate_session_request(request)
        session_id = new_session_id()
        self._refresh_budget.acquire(session_id)
        now = time.monotonic()
        record = SessionRecord(
            session_id=session_id,
            client_key=request.client_key,
            request=request,
            helper_key=_SHARED_HELPER_KEY,
            browser_state_key=browser_state_key(request),
            surface_id=session_id,
            status=WebSessionStatus.NEW,
            slot_id=None,
            slot_snapshot=empty_slot_info(),
            browser_id=None,
            document_id=None,
            connection_epoch=1,
            current_url=request.source.value,
            title=None,
            can_go_back=False,
            can_go_forward=False,
            loading=True,
            hidden=False,
            created_at_monotonic=now,
            updated_at_monotonic=now,
            error_code=None,
            message="Web session created.",
            refresh_budget_lease_id=session_id,
            window_key=normalize_window_key(request.window_key),
        )
        self._sessions[session_id] = record
        transitions.transition(record, WebSessionStatus.CHECKING, "Web session preflight passed.")
        transitions.transition(record, WebSessionStatus.STARTING_HELPER, "Nexus UI Web helper is ready.")
        transitions.transition(
            record,
            WebSessionStatus.STARTING_SLOT,
            "Web session is waiting for a physical slot to finish teardown.",
        )
        return self._info(record)

    def reserve_pending_slot(
        self,
        session_id: str,
        *,
        unavailable_slot_ids: Collection[int] = (),
    ) -> WebSessionInfo | None:
        """Atomically assign one safe physical slot to a queued session."""

        record = self._require_session(session_id)
        if record.status != WebSessionStatus.STARTING_SLOT or record.slot_id is not None:
            return None
        lease = self._slots.reserve(
            session_id,
            unavailable_slot_ids=unavailable_slot_ids,
        )
        if lease is None:
            return None
        snapshot = self._slots.snapshot(slot_id=lease.slot_id, session_id=session_id)
        if snapshot is None:
            self._slots.release(lease)
            raise WebSessionError(
                WebSessionErrorCode.SLOT_STATE_ERROR,
                "Web slot reservation was not recorded.",
            )
        running = self._slots.mark_running(lease)
        if running is None:
            self._slots.release(lease)
            raise WebSessionError(
                WebSessionErrorCode.SLOT_STATE_ERROR,
                "Web slot reservation did not reach running.",
            )
        record.slot_id = lease.slot_id
        record.slot_snapshot = running
        transitions.transition(
            record,
            WebSessionStatus.WAITING_FIRST_FRAME,
            "Web session obtained a physical slot and is waiting for its first frame.",
        )
        return self._info(record)

    def update_slot_pending_request(
        self,
        session_id: str,
        request: WebSessionRequest,
    ) -> WebSessionInfo:
        """Replace the latest intent while preserving its FIFO identity."""

        validate_session_request(request)
        record = self._require_session(session_id)
        if record.status != WebSessionStatus.STARTING_SLOT or record.slot_id is not None:
            return self._info(record)
        record.request = request
        record.client_key = request.client_key
        record.browser_state_key = browser_state_key(request)
        record.current_url = request.source.value
        record.window_key = normalize_window_key(request.window_key)
        record.updated_at_monotonic = time.monotonic()
        record.message = "Web session waiting intent was updated in place."
        return self._info(record)

    def create_error_session(
        self, request: WebSessionRequest, *, code: WebSessionErrorCode, message: str
    ) -> WebSessionInfo:
        """Record an isolated failed session without occupying a slot."""

        validate_session_request(request)
        now = time.monotonic()
        session_id = new_session_id()
        record = SessionRecord(
            session_id=session_id,
            client_key=request.client_key,
            request=request,
            helper_key=_SHARED_HELPER_KEY,
            browser_state_key=browser_state_key(request),
            surface_id=session_id,
            status=WebSessionStatus.ERROR,
            slot_id=None,
            slot_snapshot=empty_slot_info(),
            browser_id=None,
            document_id=None,
            connection_epoch=1,
            current_url=request.source.value,
            title=None,
            can_go_back=False,
            can_go_forward=False,
            loading=False,
            hidden=False,
            created_at_monotonic=now,
            updated_at_monotonic=now,
            error_code=code,
            message=message,
            refresh_budget_lease_id=None,
            window_key=normalize_window_key(request.window_key),
        )
        self._sessions[record.session_id] = record
        self._terminal_history.retain(record, self._sessions)
        return self._info(record)

    def close(self, session_id: str, *, release_slot: bool = True) -> WebSessionInfo:
        """Close one session; repeated close calls return the closed record."""

        record = self._sessions.get(session_id)
        if record is None:
            raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web session was not found.")
        if record.status == WebSessionStatus.CLOSED:
            return self._info(record)
        if record.status == WebSessionStatus.ERROR:
            if release_slot:
                self._release_slot(record)
            self._release_refresh_budget(record)
            if release_slot:
                self._terminal_history.retain(record, self._sessions)
            return self._info(record)

        transitions.begin_close(record)
        if release_slot:
            self._release_slot(record)
        self._release_refresh_budget(record)
        transitions.finish_close(record)
        if release_slot:
            self._terminal_history.retain(record, self._sessions)
        return self._info(record)

    def list_sessions(self) -> tuple[WebSessionInfo, ...]:
        return tuple(self._info(record) for record in self._sessions.values())

    def list_active_sessions(self) -> tuple[WebSessionInfo, ...]:
        return tuple(
            self._info(record) for record in self._sessions.values() if record.status not in _TERMINAL_SESSION_STATUSES
        )

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        record = self._sessions.get(session_id)
        if record is None:
            return None
        return self._info(record)

    def first_frame_wait_started_monotonic(self, session_id: str) -> float | None:
        """Return the bounded first-frame deadline anchor, if the session exists."""
        record = self._sessions.get(session_id)
        return None if record is None else record.waiting_first_frame_since_monotonic

    def mark_first_frame_ready(self, session_id: str, message: str) -> WebSessionInfo | None:
        """Promote a waiting session after the native bridge draws its first frame."""

        record = self._require_session(session_id)
        if not transitions.mark_first_frame_ready(record, message):
            return None
        return self._info(record)

    def mark_surface_create_requested(self, session_id: str, message: str) -> WebSessionInfo:
        """Mark a visible session as waiting for the helper create ack."""

        record = self._require_session(session_id)
        transitions.mark_surface_create_requested(record, message)
        return self._info(record)

    def mark_surface_created(self, session_id: str, message: str) -> WebSessionInfo:
        """Promote a session after the helper accepted create_surface."""

        record = self._require_session(session_id)
        transitions.mark_surface_created(record, message)
        return self._info(record)

    def activate_context(
        self,
        session_id: str,
        *,
        document_id: str,
        context_token: str,
        url: str,
        trusted: bool,
        helper_epoch: int,
    ) -> WebSessionInfo:
        """Adopt the renderer-created main-frame document identity."""

        record = self._require_session(session_id)
        if record.status in _TERMINAL_SESSION_STATUSES:
            return self._info(record)
        transitions.activate_context(
            record,
            document_id=document_id,
            context_token=context_token,
            url=url,
            trusted=trusted,
            helper_epoch=helper_epoch,
        )
        return self._info(record)

    def remember_page_generation(self, session_id: str, *, helper_epoch: int, page_generation: int) -> None:
        self._require_session(session_id).page_fault_identity = helper_epoch, page_generation

    def current_page_generation(self, session_id: str) -> tuple[int, int] | None:
        record = self._sessions.get(session_id)
        return record.page_fault_identity if record is not None else None

    def release_context(
        self,
        session_id: str,
        *,
        document_id: str,
        context_token: str,
        helper_epoch: int,
    ) -> bool:
        """Clear only the renderer context that is still current."""

        record = self._require_session(session_id)
        if record.status in _TERMINAL_SESSION_STATUSES:
            return False
        return transitions.release_context(
            record,
            document_id=document_id,
            context_token=context_token,
            helper_epoch=helper_epoch,
        )

    def context_matches(
        self,
        session_id: str,
        *,
        context_token: str | None,
        helper_epoch: int | None,
    ) -> bool:
        record = self._sessions.get(session_id)
        return (
            record is not None
            and record.context_trusted
            and context_token is not None
            and helper_epoch is not None
            and record.context_token == context_token
            and record.context_helper_epoch == helper_epoch
        )

    def current_context_identity(self, session_id: str) -> tuple[str, str, int] | None:
        return context_identity(self._sessions.get(session_id))

    def bump_connection_epoch(self, session_id: str) -> WebSessionInfo:
        """Assign a fresh connection epoch after a surface transport reset."""

        record = self._require_session(session_id)
        if record.status in _TERMINAL_SESSION_STATUSES:
            return self._info(record)
        transitions.bump_connection_epoch(record)
        return self._info(record)

    def update_browser_state(
        self,
        session_id: str,
        *,
        current_url: str | None = None,
        title: str | None = None,
        can_go_back: bool | None = None,
        can_go_forward: bool | None = None,
        loading: bool | None = None,
    ) -> WebSessionInfo:
        """Update browser chrome state published by the helper."""

        record = self._require_session(session_id)
        if record.status in _TERMINAL_SESSION_STATUSES:
            return self._info(record)
        transitions.update_browser_state(
            record,
            current_url=current_url,
            title=title,
            can_go_back=can_go_back,
            can_go_forward=can_go_forward,
            loading=loading,
        )
        return self._info(record)

    def mark_session_error(
        self,
        session_id: str,
        *,
        code: WebSessionErrorCode,
        message: str,
        release_slot: bool = True,
    ) -> WebSessionInfo:
        """Move one session to isolated error state and release its slot."""
        record = self._require_session(session_id)
        if record.status in _TERMINAL_SESSION_STATUSES:
            return self._info(record)
        if release_slot:
            self._fault_slot(record, message)
        self._release_refresh_budget(record)
        transitions.mark_error(record, code=code, message=message)
        if release_slot:
            self._terminal_history.retain(record, self._sessions)
        return self._info(record)

    def record_terminal_page_fault(self, session_id: str, message: str) -> None:
        transitions.record_terminal_page_fault(self._sessions.get(session_id), message)

    def finish_physical_slot(
        self,
        session_id: str,
        *,
        quarantined: bool = False,
        terminal_error_code: WebSessionErrorCode | None = None,
        message: str = "Web physical slot teardown completed.",
    ) -> WebSessionInfo:
        """Release or quarantine a terminal session's retained physical slot."""
        record = self._require_session(session_id)
        lease = self._lease_for(record)
        if lease is None:
            self._terminal_history.retain(record, self._sessions)
            return self._info(record)
        snapshot = self._slots.quarantine(lease, message) if quarantined else self._slots.release(lease)
        if snapshot is not None:
            transitions.finish_physical_slot(record, snapshot, terminal_error_code, message)
        info = self._info(record)
        self._terminal_history.retain(record, self._sessions)
        return info

    def update_geometry(
        self,
        session_id: str,
        geometry: WebSessionGeometry,
        *,
        requires_new_frame: bool,
        message: str,
    ) -> WebSessionInfo:
        """Update session geometry after the helper has accepted the new backing size."""

        record = self._require_session(session_id)
        transitions.update_geometry(record, geometry, requires_new_frame=requires_new_frame, message=message)
        return self._info(record)

    def update_frame_rate(
        self,
        session_id: str,
        *,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebSessionInfo:
        """Store the display truth after the helper accepted a surface target."""

        record = self._require_session(session_id)
        request = replace(
            record.request,
            display_refresh_hz=display_refresh_hz,
            cef_target_fps=cef_target_fps,
        )
        validate_session_request(request)
        record.request = request
        record.updated_at_monotonic = time.monotonic()
        record.message = "Nexus UI Web surface frame rate updated."
        return self._info(record)

    def record_geometry_frame_progress(self, session_id: str) -> None:
        transitions.record_geometry_frame_progress(self._require_session(session_id))

    def send_pending_layout_request(self, session_id: str, send: Callable[[int], bool]) -> None:
        transitions.send_pending_layout_request(self._require_session(session_id), send)

    def update_interaction_snapshot(
        self,
        session_id: str,
        *,
        document_metrics: WebDocumentMetrics,
        hit_snapshot: WebHitSnapshot,
        drag_snapshot: WebDragSnapshot,
        layout_generation: int = 0,
    ) -> bool:
        """Store one trusted document hit/drag snapshot."""

        record = self._require_session(session_id)
        return transitions.update_interaction_snapshot(
            record,
            document_metrics=document_metrics,
            hit_snapshot=hit_snapshot,
            drag_snapshot=drag_snapshot,
            layout_generation=layout_generation,
        )

    def update_text_focus(self, session_id: str, *, text_focus: WebTextFocusSnapshot) -> WebSessionInfo:
        """Store the latest helper-reported text focus state."""

        record = self._require_session(session_id)
        transitions.update_text_focus(record, text_focus=text_focus)
        return self._info(record)

    def update_popup_rect(self, session_id: str, *, popup_rect: WebWindowRect | None) -> WebSessionInfo:
        """Store the latest helper-reported native popup rectangle."""

        record = self._require_session(session_id)
        transitions.update_popup_rect(record, popup_rect=popup_rect)
        return self._info(record)

    def summary(self) -> WebSessionSummary:
        return session_summary(self._sessions.values(), self._slots)

    def mark_helper_unavailable(self, message: str) -> None:
        """Move active sessions to isolated error state when helper disappears."""

        changed = False
        for record in self._sessions.values():
            if record.status in _TERMINAL_SESSION_STATUSES:
                continue
            self._fault_slot(record, message)
            self._release_refresh_budget(record)
            transitions.mark_error(record, code=WebSessionErrorCode.HELPER_CLOSED, message=message)
            self._terminal_history.note(record)
            changed = True
        if changed:
            self._terminal_history.prune(self._sessions)

    def find_active_window_session(
        self,
        target: WebWindowTarget,
    ) -> WebSessionInfo | None:
        for record in self._sessions.values():
            if record.status in _TERMINAL_SESSION_STATUSES:
                continue
            if record.window_key != target.window_key:
                continue
            if record.request.plugin_id != target.plugin_id:
                continue
            return self._info(record)
        return None

    def _require_session(self, session_id: str) -> SessionRecord:
        record = self._sessions.get(session_id)
        if record is None:
            raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web session was not found.")
        return record

    def _release_slot(self, record: SessionRecord) -> None:
        lease = self._lease_for(record)
        if lease is None:
            return
        snapshot = self._slots.release(lease)
        if snapshot is not None:
            record.slot_snapshot = snapshot

    def _release_refresh_budget_id(self, lease_id: str | None) -> None:
        if lease_id is None:
            return
        self._refresh_budget.release(lease_id)

    def _release_refresh_budget(self, record: SessionRecord) -> None:
        self._release_refresh_budget_id(record.refresh_budget_lease_id)
        record.refresh_budget_lease_id = None

    def _fault_slot(self, record: SessionRecord, message: str) -> None:
        lease = self._lease_for(record)
        if lease is None:
            return
        snapshot = self._slots.fault(lease, message)
        if snapshot is not None:
            record.slot_snapshot = snapshot

    def _lease_for(self, record: SessionRecord) -> SlotLease | None:
        if record.slot_id is None:
            return None
        return SlotLease(session_id=record.session_id, slot_id=record.slot_id)

    def _info(self, record: SessionRecord) -> WebSessionInfo:
        return session_info(record, self._slots)


__all__ = ["WebSessionStore"]
