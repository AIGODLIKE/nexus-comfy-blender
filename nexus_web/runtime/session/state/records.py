"""Private Web session records and identities."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from ....contracts.errors import WebSessionErrorCode
from ....contracts.interaction import WebDocumentMetrics, WebDragSnapshot, WebHitSnapshot, WebTextFocusSnapshot
from ....contracts.session import WebSessionRequest, WebSessionStatus, WebSlotInfo, WebSlotStatus
from ....contracts.window import WebWindowRect

_SHARED_HELPER_KEY = "shared"


@dataclass(slots=True)
class SessionRecord:
    session_id: str
    client_key: str
    request: WebSessionRequest
    helper_key: str
    browser_state_key: str
    surface_id: str
    status: WebSessionStatus
    slot_id: int | None
    slot_snapshot: WebSlotInfo
    browser_id: int | None
    document_id: str | None
    connection_epoch: int
    current_url: str | None
    title: str | None
    can_go_back: bool
    can_go_forward: bool
    loading: bool
    hidden: bool
    created_at_monotonic: float
    updated_at_monotonic: float
    error_code: WebSessionErrorCode | None
    message: str
    refresh_budget_lease_id: str | None
    window_key: str | None = None
    document_metrics: WebDocumentMetrics | None = None
    hit_snapshot: WebHitSnapshot | None = None
    drag_snapshot: WebDragSnapshot | None = None
    text_focus: WebTextFocusSnapshot | None = None
    popup_rect: WebWindowRect | None = None
    # Dedicated first-frame deadline anchor: set only while WAITING_FIRST_FRAME,
    # cleared on every other transition. The watchdog measures against this
    # instead of updated_at_monotonic so unrelated activity cannot postpone it.
    waiting_first_frame_since_monotonic: float | None = None
    first_frame_received: bool = False
    awaiting_geometry_frame: bool = False
    layout_generation: int = 0
    layout_request_sent: int = 0
    geometry_requested_monotonic: float = 0.0
    context_document_id: str | None = None
    context_token: str | None = None
    context_trusted: bool = False
    context_helper_epoch: int | None = None
    page_fault_identity: tuple[int, int] | None = None


def new_session_id() -> str:
    return f"ses_{uuid.uuid4().hex}"


def empty_slot_info() -> WebSlotInfo:
    return WebSlotInfo(
        slot_id=None,
        status=WebSlotStatus.EMPTY,
        message="Web session has no slot.",
    )
