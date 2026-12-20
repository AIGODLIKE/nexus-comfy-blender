"""Native popup event handling for visible Web sessions."""

from __future__ import annotations

from ...webui.helper_event import parse_popup_rect_payload
from ..state.store import WebSessionStore


def handle_popup_rect_event(
    *,
    session_store: WebSessionStore,
    session_id: str,
    payload: str,
) -> bool:
    """Apply one helper-reported native popup rectangle."""

    valid, popup_rect = parse_popup_rect_payload(payload)
    if not valid:
        return False
    session_store.update_popup_rect(session_id, popup_rect=popup_rect)
    return True


__all__ = ["handle_popup_rect_event"]
