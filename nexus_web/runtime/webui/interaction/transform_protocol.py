"""Skeleton wire handlers for high-frequency transform interactions."""

from __future__ import annotations

from dataclasses import dataclass

from ....contracts.json import JSONValue
from ..helper_event import valid_page_message_key
from ..protocol import (
    WEBUI_INTERACTION_EVENT_METHODS,
    WEBUI_INTERACTION_REQUEST_METHODS,
    WebUIRequest,
)
from ..protocol_base import WEBUI_PROTOCOL_VERSION, WebUIErrorCode, WebUIProtocolError, require_string_field


@dataclass(frozen=True, slots=True)
class WebUIInteractionTransformRequest:
    """Validated transform transaction request."""

    request_id: str
    session_id: str
    document_id: str
    operation_key: str
    method: str
    payload: JSONValue


@dataclass(frozen=True, slots=True)
class WebUIInteractionTransformUpdate:
    """Validated transform transaction update event."""

    session_id: str
    document_id: str
    operation_key: str
    payload: JSONValue


def is_interaction_transform_update_message(value: JSONValue) -> bool:
    """Return whether a decoded envelope targets the transform update event."""

    return (
        isinstance(value, dict)
        and value.get("channel") == "interaction"
        and value.get("method") == "interaction.transform.update"
    )


def parse_interaction_transform_request(
    value: JSONValue,
    request: WebUIRequest,
    *,
    operation_key: str,
) -> WebUIInteractionTransformRequest:
    """Validate an interaction transform request envelope."""

    if request.channel != "interaction" or request.method not in WEBUI_INTERACTION_REQUEST_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI interaction method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    return WebUIInteractionTransformRequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        method=request.method,
        payload=request.payload,
        operation_key=_require_operation_key(operation_key),
    )


def parse_interaction_transform_update(value: JSONValue, *, operation_key: str) -> WebUIInteractionTransformUpdate:
    """Validate an interaction transform update event envelope."""

    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI interaction update must be an object.")
    protocol_version = value.get("protocolVersion")
    message_type = value.get("messageType")
    channel = value.get("channel")
    method = value.get("method")
    if (
        protocol_version != WEBUI_PROTOCOL_VERSION
        or message_type != "event"
        or channel != "interaction"
        or method not in WEBUI_INTERACTION_EVENT_METHODS
    ):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI interaction method.")
    return WebUIInteractionTransformUpdate(
        session_id=require_string_field(value, "sessionId"),
        document_id=require_string_field(value, "documentId"),
        payload=value.get("payload"),
        operation_key=_require_operation_key(operation_key),
    )


def _require_operation_key(key: str) -> str:
    if not valid_page_message_key(key, require_nonempty=True):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI transform operation key is invalid.")
    return key


__all__ = [
    "WebUIInteractionTransformRequest",
    "WebUIInteractionTransformUpdate",
    "is_interaction_transform_update_message",
    "parse_interaction_transform_request",
    "parse_interaction_transform_update",
]
