"""Snapshot builders for Web session records."""

from __future__ import annotations

from collections.abc import Iterable

from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo, WebSessionSummary, WebSlotInfo
from ....contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect
from .records import SessionRecord
from .slot_table import WebSlotTable


def session_info(record: SessionRecord, slots: WebSlotTable) -> WebSessionInfo:
    request = record.request
    return WebSessionInfo(
        session_id=record.session_id,
        plugin_id=request.plugin_id,
        client_key=record.client_key,
        helper_key=record.helper_key,
        browser_state_key=record.browser_state_key,
        surface_id=record.surface_id,
        window_key=record.window_key,
        source=request.source,
        status=record.status,
        slot=slot_info(record, slots),
        rect=WebWindowRect(
            x=request.rect.x,
            y=request.rect.y,
            width=request.rect.width,
            height=request.rect.height,
        ),
        css_viewport_size=WebViewportSize(
            width=request.css_viewport_size.width,
            height=request.css_viewport_size.height,
        ),
        pixel_size=WebBackingPixelSize(
            width=request.pixel_size.width,
            height=request.pixel_size.height,
        ),
        scale_factor=request.scale_factor,
        browser_id=record.browser_id,
        document_id=record.document_id,
        connection_epoch=record.connection_epoch,
        current_url=record.current_url,
        title=record.title,
        can_go_back=record.can_go_back,
        can_go_forward=record.can_go_forward,
        loading=record.loading,
        hidden=record.hidden,
        debug_name=request.debug_name,
        created_at_monotonic=record.created_at_monotonic,
        updated_at_monotonic=record.updated_at_monotonic,
        error_code=record.error_code,
        message=record.message,
        interaction=request.interaction,
        document_metrics=record.document_metrics,
        hit_snapshot=record.hit_snapshot,
        drag_snapshot=record.drag_snapshot,
        text_focus=record.text_focus,
        popup_rect=record.popup_rect,
        display_refresh_hz=request.display_refresh_hz,
        cef_target_fps=request.cef_target_fps,
    )


def session_summary(records: Iterable[SessionRecord], slots: WebSlotTable) -> WebSessionSummary:
    session_records = tuple(records)
    sessions = tuple(session_info(record, slots) for record in session_records)
    active_count = sum(1 for session in session_records if session.status not in _TERMINAL_SESSION_STATUSES)
    occupied_slots = slots.occupied_count()
    return WebSessionSummary(
        sessions=sessions,
        max_slots=slots.max_slots,
        active_count=active_count,
        occupied_slots=occupied_slots,
        message=f"{active_count} active Web sessions; {occupied_slots}/{slots.max_slots} slots occupied.",
    )


def slot_info(record: SessionRecord, slots: WebSlotTable) -> WebSlotInfo:
    live_slot = slots.snapshot(slot_id=record.slot_id, session_id=record.session_id)
    if live_slot is not None:
        return live_slot
    return record.slot_snapshot


def context_identity(record: SessionRecord | None) -> tuple[str, str, int] | None:
    if (
        record is None
        or record.context_document_id is None
        or record.context_token is None
        or record.context_helper_epoch is None
    ):
        return None
    return record.context_document_id, record.context_token, record.context_helper_epoch
