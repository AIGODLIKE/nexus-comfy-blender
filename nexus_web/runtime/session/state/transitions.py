"""Session lifecycle mutations that do not own bridge slots."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.interaction import WebDocumentMetrics, WebDragSnapshot, WebHitSnapshot, WebTextFocusSnapshot
from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionStatus, WebSlotInfo
from ....contracts.window import WebWindowRect
from ...geometry import WebSessionGeometry, validate_web_session_geometry
from .records import SessionRecord


def transition(record: SessionRecord, status: WebSessionStatus, message: str) -> None:
    record.status = status
    record.message = message
    now = time.monotonic()
    record.updated_at_monotonic = now
    if status == WebSessionStatus.WAITING_FIRST_FRAME:
        record.waiting_first_frame_since_monotonic = now
    else:
        record.waiting_first_frame_since_monotonic = None


def begin_close(record: SessionRecord) -> None:
    transition(record, WebSessionStatus.CLOSING, "Closing Web session.")


def finish_close(record: SessionRecord) -> None:
    record.loading = False
    clear_context_identity(record)
    transition(record, WebSessionStatus.CLOSED, "Web session closed.")


def record_terminal_page_fault(record: SessionRecord | None, message: str) -> None:
    """Retain a late page failure without reopening an already closed session."""
    if record is not None and record.status in _TERMINAL_SESSION_STATUSES and record.error_code is None:
        record.error_code = WebSessionErrorCode.HELPER_UNAVAILABLE
        record.message = message
        record.updated_at_monotonic = time.monotonic()


def finish_physical_slot(
    record: SessionRecord,
    snapshot: WebSlotInfo,
    terminal_error_code: WebSessionErrorCode | None,
    message: str,
) -> None:
    record.slot_snapshot = snapshot
    if terminal_error_code is not None:
        record.error_code = terminal_error_code
    if record.error_code is None or terminal_error_code is not None:
        record.message = message
    record.updated_at_monotonic = time.monotonic()


def mark_first_frame_ready(record: SessionRecord, message: str) -> bool:
    if record.status != WebSessionStatus.WAITING_FIRST_FRAME:
        return False
    record.awaiting_geometry_frame = False
    record.first_frame_received = True
    if record.request.source.kind.value == "local_plugin" and record.context_document_id is None:
        return False
    record.loading = False
    transition(record, WebSessionStatus.RUNNING, message)
    return True


def mark_surface_create_requested(record: SessionRecord, message: str) -> None:
    if record.status in {
        WebSessionStatus.WAITING_FIRST_FRAME,
        WebSessionStatus.RUNNING,
    }:
        record.first_frame_received = False
        clear_context_identity(record)
        record.loading = True
        transition(record, WebSessionStatus.WAITING_CREATE_ACK, message)


def mark_surface_created(record: SessionRecord, message: str) -> None:
    if record.status == WebSessionStatus.WAITING_CREATE_ACK:
        transition(record, WebSessionStatus.WAITING_FIRST_FRAME, message)


def activate_context(
    record: SessionRecord,
    *,
    document_id: str,
    context_token: str,
    url: str,
    trusted: bool,
    helper_epoch: int,
) -> None:
    same_context = (
        record.context_document_id == document_id
        and record.context_token == context_token
        and record.context_helper_epoch == helper_epoch
    )
    if not same_context:
        if record.context_document_id is not None and record.request.source.kind.value == "local_plugin":
            record.first_frame_received = False
            record.loading = True
            if record.status == WebSessionStatus.RUNNING:
                transition(
                    record,
                    WebSessionStatus.WAITING_FIRST_FRAME,
                    "Waiting for the new Web document frame.",
                )
        clear_interaction_state(record)
        record.connection_epoch += 1
    record.context_document_id = document_id
    record.context_token = context_token
    record.context_trusted = trusted
    record.context_helper_epoch = helper_epoch
    record.document_id = document_id if trusted else None
    record.current_url = url
    record.updated_at_monotonic = time.monotonic()
    if record.first_frame_received and record.status == WebSessionStatus.WAITING_FIRST_FRAME:
        record.loading = False
        transition(record, WebSessionStatus.RUNNING, "Web session bridge and first frame are ready.")


def release_context(
    record: SessionRecord,
    *,
    document_id: str,
    context_token: str,
    helper_epoch: int,
) -> bool:
    if (
        record.context_document_id != document_id
        or record.context_token != context_token
        or record.context_helper_epoch != helper_epoch
    ):
        return False
    if record.request.source.kind.value == "local_plugin":
        record.first_frame_received = False
        record.loading = True
        if record.status == WebSessionStatus.RUNNING:
            transition(
                record,
                WebSessionStatus.WAITING_FIRST_FRAME,
                "Waiting for the next Web document context.",
            )
    clear_context_identity(record)
    record.updated_at_monotonic = time.monotonic()
    return True


def clear_context_identity(record: SessionRecord) -> None:
    record.awaiting_geometry_frame = False
    record.document_id = None
    record.context_document_id = None
    record.context_token = None
    record.context_trusted = False
    record.context_helper_epoch = None
    clear_interaction_state(record)


def bump_connection_epoch(record: SessionRecord) -> None:
    record.connection_epoch += 1
    record.updated_at_monotonic = time.monotonic()


def update_browser_state(
    record: SessionRecord,
    *,
    current_url: str | None = None,
    title: str | None = None,
    can_go_back: bool | None = None,
    can_go_forward: bool | None = None,
    loading: bool | None = None,
) -> None:
    if current_url is not None:
        record.current_url = current_url
    if title is not None:
        record.title = title
    if can_go_back is not None:
        record.can_go_back = can_go_back
    if can_go_forward is not None:
        record.can_go_forward = can_go_forward
    if loading is not None:
        record.loading = loading
    record.updated_at_monotonic = time.monotonic()


def mark_error(record: SessionRecord, *, code: WebSessionErrorCode, message: str) -> None:
    record.error_code = code
    record.loading = False
    record.first_frame_received = False
    clear_context_identity(record)
    transition(record, WebSessionStatus.ERROR, message)


def update_geometry(
    record: SessionRecord,
    geometry: WebSessionGeometry,
    *,
    requires_new_frame: bool,
    message: str,
) -> None:
    validate_web_session_geometry(geometry)
    if record.status in _TERMINAL_SESSION_STATUSES:
        raise WebSessionError(
            WebSessionErrorCode.CLOSED_SESSION_GEOMETRY, "Closed Web sessions cannot change geometry."
        )
    css_viewport_changed = record.request.css_viewport_size != geometry.css_viewport_size
    record.request = replace(
        record.request,
        rect=geometry.rect,
        css_viewport_size=geometry.css_viewport_size,
        pixel_size=geometry.pixel_size,
        scale_factor=geometry.scale_factor,
    )
    # Page-reported CSS-space state survives scale-only rebuilds because the
    # page only re-sends it when layout changes.
    if css_viewport_changed:
        record.layout_generation += 1
        record.document_metrics = None
        record.hit_snapshot = None
        record.drag_snapshot = None
    if requires_new_frame:
        record.geometry_requested_monotonic = time.monotonic()
        record.awaiting_geometry_frame = record.awaiting_geometry_frame or record.first_frame_received
        record.first_frame_received = False
    if requires_new_frame and record.status in {
        WebSessionStatus.RUNNING,
        WebSessionStatus.HIDDEN,
    }:
        record.loading = True
        transition(record, WebSessionStatus.WAITING_FIRST_FRAME, message)
    else:
        record.message = message
        record.updated_at_monotonic = time.monotonic()


def record_geometry_frame_progress(record: SessionRecord) -> None:
    if record.awaiting_geometry_frame and record.status == WebSessionStatus.WAITING_FIRST_FRAME:
        # Input alone cannot extend the watchdog. Actual frames can advance its
        # anchor only to the last requested geometry, bounding a stable target.
        record.waiting_first_frame_since_monotonic = max(
            record.waiting_first_frame_since_monotonic or 0.0, record.geometry_requested_monotonic
        )


def send_pending_layout_request(record: SessionRecord, send: Callable[[int], bool]) -> None:
    generation = record.layout_generation
    if record.context_trusted and record.first_frame_received and generation != record.layout_request_sent:
        if send(generation):
            record.layout_request_sent = generation


def update_interaction_snapshot(
    record: SessionRecord,
    *,
    document_metrics: WebDocumentMetrics,
    hit_snapshot: WebHitSnapshot,
    drag_snapshot: WebDragSnapshot,
    layout_generation: int,
) -> bool:
    if record.status in _TERMINAL_SESSION_STATUSES:
        raise WebSessionError(
            WebSessionErrorCode.CLOSED_SESSION_INTERACTION_SNAPSHOT,
            "Closed Web sessions cannot update interaction snapshots.",
        )
    viewport = record.request.css_viewport_size
    size = hit_snapshot.surface_size
    # Chromium may round a fractional-scale offscreen viewport up one CSS pixel.
    # Keep DOM coordinates intact. Only the current layout may use this tolerance.
    allowance = int(not float(record.request.scale_factor).is_integer())
    if (
        layout_generation != record.layout_generation
        or layout_generation != record.layout_request_sent
        or size != drag_snapshot.surface_size
        or not (0 <= size.width - viewport.width <= allowance and 0 <= size.height - viewport.height <= allowance)
        or (record.document_metrics and document_metrics.viewport_version <= record.document_metrics.viewport_version)
    ):
        return False
    record.document_metrics = document_metrics
    record.hit_snapshot = hit_snapshot
    record.drag_snapshot = drag_snapshot
    record.updated_at_monotonic = time.monotonic()
    return True


def update_text_focus(record: SessionRecord, *, text_focus: WebTextFocusSnapshot) -> None:
    if record.status in _TERMINAL_SESSION_STATUSES:
        raise WebSessionError(
            WebSessionErrorCode.CLOSED_SESSION_INTERACTION_SNAPSHOT,
            "Closed Web sessions cannot update text focus.",
        )
    if record.text_focus is None or text_focus.version > record.text_focus.version:
        record.text_focus, record.updated_at_monotonic = text_focus, time.monotonic()


def update_popup_rect(record: SessionRecord, *, popup_rect: WebWindowRect | None) -> None:
    if record.status in _TERMINAL_SESSION_STATUSES:
        raise WebSessionError(
            WebSessionErrorCode.CLOSED_SESSION_INTERACTION_SNAPSHOT,
            "Closed Web sessions cannot update popup rect.",
        )
    record.popup_rect = popup_rect
    record.updated_at_monotonic = time.monotonic()


def clear_interaction_state(record: SessionRecord) -> None:
    record.layout_request_sent = 0
    record.document_metrics = None
    record.hit_snapshot = None
    record.drag_snapshot = None
    record.text_focus = None
    record.popup_rect = None
