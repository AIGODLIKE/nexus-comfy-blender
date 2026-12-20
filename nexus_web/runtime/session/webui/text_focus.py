"""Text focus event handling for WebUI session pumping."""

from __future__ import annotations

from ....contracts.interaction import WebTextFocusSnapshot
from ...webui.protocol_base import WebUIProtocolError, decode_base64_json
from ..state.store import WebSessionStore


def handle_text_focus_event(
    *,
    session_store: WebSessionStore,
    session_id: str,
    sequence: int,
    payload: str,
) -> bool:
    try:
        value = decode_base64_json(payload)
    except WebUIProtocolError:
        return False
    if not isinstance(value, dict):
        return False
    focused = value.get("focused")
    editable = value.get("editable")
    element_tag = value.get("element_tag")
    if not isinstance(focused, bool) or not isinstance(editable, bool):
        return False
    if not isinstance(element_tag, str):
        element_tag = ""
    current = session_store.get_session(session_id)
    if current is not None and current.text_focus is not None and sequence <= current.text_focus.version:
        return False
    session_store.update_text_focus(
        session_id,
        text_focus=WebTextFocusSnapshot(
            version=sequence,
            focused=focused,
            editable=editable,
            element_tag=element_tag[:32],
        ),
    )
    return True


__all__ = ["handle_text_focus_event"]
