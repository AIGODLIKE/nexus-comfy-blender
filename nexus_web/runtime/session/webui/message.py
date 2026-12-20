"""Message-level helpers for WebUI session pumping."""

from __future__ import annotations

from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ...webui.interaction.transform_protocol import is_interaction_transform_update_message
from ..state.store import WebSessionStore
from . import interaction as _interaction
from .support import is_interaction_update_message


def handle_webui_interaction_message(
    *,
    session_store: WebSessionStore,
    interaction_transform: _interaction.WebUIInteractionTransformPump,
    session: WebSessionInfo,
    value: JSONValue,
    trusted_document: bool,
    operation_key: str,
) -> bool | None:
    if is_interaction_update_message(value):
        return _interaction.handle_web_interaction_update(
            session_store=session_store,
            session=session,
            value=value,
            trusted_document=trusted_document,
        )
    if not is_interaction_transform_update_message(value):
        return None
    return interaction_transform.handle_update(
        session=session,
        value=value,
        trusted_document=trusted_document,
        operation_key=operation_key,
    )


__all__ = ["handle_webui_interaction_message"]
