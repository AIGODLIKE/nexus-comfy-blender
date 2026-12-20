"""Request/response protocol helpers for the WebUI bridge."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

from .animation_protocol import WEBUI_ANIMATION_METHODS
from .protocol_base import (
    WEBUI_PROTOCOL_VERSION,
    JSONValue,
    WebUIErrorCode,
    WebUIProtocolError,
    encode_base64_json,
    require_int_field,
    require_object_field,
    require_string_field,
    validate_json_value,
)
from .resource.io_protocol import (
    WEBUI_RESOURCE_IO_METHODS,
    WebUIImportReceiptRecord,
    WebUIResourceIORequest,
    WebUISaveCommitItem,
    parse_resource_io_request,
)
from .resource.protocol import WebUIResourceRef, parse_resource_ref

WebUIRequestChannel: TypeAlias = Literal[
    "action",
    "animation",
    "state",
    "event",
    "lifecycle",
    "interaction",
    "resource",
    "window",
]
WEBUI_EVENT_METHODS: frozenset[str] = frozenset(
    {
        "event.subscribe",
        "event.unsubscribe",
    }
)
WEBUI_STATE_METHODS: frozenset[str] = frozenset(
    {
        "state.get",
        "state.subscribe",
        "state.unsubscribe",
        "state.describe",
    }
)
WEBUI_INTERACTION_REQUEST_METHODS: frozenset[str] = frozenset(
    {
        "interaction.transform.begin",
        "interaction.transform.end",
        "interaction.transform.cancel",
    }
)
WEBUI_INTERACTION_EVENT_METHODS: frozenset[str] = frozenset(
    {
        "interaction.transform.update",
    }
)
WEBUI_RESOURCE_METHODS: frozenset[str] = frozenset(
    {
        "resource.info",
        "resource.upload",
        "resource.url",
    }
)
WEBUI_WINDOW_METHODS: frozenset[str] = frozenset(
    {
        "window.close",
    }
)
WEBUI_REQUEST_METHODS: frozenset[tuple[str, str]] = frozenset(
    {
        ("action", "action.call"),
        ("lifecycle", "lifecycle.ready"),
        *frozenset(("animation", method) for method in WEBUI_ANIMATION_METHODS),
        *frozenset(("event", method) for method in WEBUI_EVENT_METHODS),
        *frozenset(("interaction", method) for method in WEBUI_INTERACTION_REQUEST_METHODS),
        *frozenset(("resource", method) for method in WEBUI_RESOURCE_METHODS),
        *frozenset(("resource", method) for method in WEBUI_RESOURCE_IO_METHODS),
        *frozenset(("state", method) for method in WEBUI_STATE_METHODS),
        *frozenset(("window", method) for method in WEBUI_WINDOW_METHODS),
    }
)
WEBUI_LIFECYCLE_KINDS: tuple[str, ...] = (
    "disconnected",
    "reconnected",
    "stale",
    "session_closed",
)


@dataclass(frozen=True, slots=True)
class WebUIRequest:
    """Validated request sent by a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    channel: WebUIRequestChannel
    method: str
    payload: JSONValue


@dataclass(frozen=True, slots=True)
class WebUIActionRequest:
    """Validated action request sent by a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    name: str
    payload: JSONValue


@dataclass(frozen=True, slots=True)
class WebUIStateRequest:
    """Validated state request sent by a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    method: str
    key: str | None
    query: JSONValue
    subscription_id: str | None


@dataclass(frozen=True, slots=True)
class WebUIEventRequest:
    """Validated event request sent by a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    method: str
    name: str | None
    subscription_id: str | None


@dataclass(frozen=True, slots=True)
class WebUIResourceRequest:
    """Validated resource request sent by a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    method: str
    resource_id: str | None
    resource_ref: WebUIResourceRef | None
    byte_length: int | None = None
    mime: str | None = None
    mode: Literal["default", "media"] = "default"


@dataclass(frozen=True, slots=True)
class WebUIWindowRequest:
    """Validated current-window lifecycle request sent by a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    method: str
    reason: str


@dataclass(frozen=True, slots=True)
class WebUIResponse:
    """Response returned to a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    channel: WebUIRequestChannel
    method: str
    result: JSONValue | None = None
    error: dict[str, JSONValue] | None = None


def parse_webui_request(value: JSONValue) -> WebUIRequest:
    """Validate a decoded WebUI request envelope."""

    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    protocol_version = value.get("protocolVersion")
    message_type = value.get("messageType")
    request_id = require_string_field(value, "requestId")
    session_id = require_string_field(value, "sessionId")
    document_id = require_string_field(value, "documentId")
    channel = require_string_field(value, "channel")
    method = require_string_field(value, "method")
    if protocol_version != WEBUI_PROTOCOL_VERSION:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI protocol version.")
    if message_type != "request":
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI message type.")
    if (channel, method) not in WEBUI_REQUEST_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI request method.")
    return WebUIRequest(
        request_id=request_id,
        session_id=session_id,
        document_id=document_id,
        channel=_request_channel(channel),
        method=method,
        payload=value.get("payload"),
    )


def parse_action_request(value: JSONValue, request: WebUIRequest) -> WebUIActionRequest:
    """Validate a decoded WebUI action request."""

    if request.channel != "action" or request.method != "action.call":
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI request method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    name = require_string_field(value, "name")
    return WebUIActionRequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        name=name,
        payload=request.payload,
    )


def parse_state_request(value: JSONValue, request: WebUIRequest) -> WebUIStateRequest:
    """Validate a decoded WebUI state request."""

    if request.channel != "state" or request.method not in WEBUI_STATE_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI state method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    key: str | None = None
    subscription_id: str | None = None
    if request.method == "state.unsubscribe":
        subscription_id = require_string_field(value, "subscriptionId")
    elif request.method == "state.describe":
        if "key" in value and value["key"] is not None:
            key = require_string_field(value, "key")
    else:
        key = require_string_field(value, "key")
    return WebUIStateRequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        method=request.method,
        key=key,
        query=value.get("query"),
        subscription_id=subscription_id,
    )


def parse_event_request(value: JSONValue, request: WebUIRequest) -> WebUIEventRequest:
    """Validate a decoded WebUI event request."""

    if request.channel != "event" or request.method not in WEBUI_EVENT_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI event method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    name: str | None = None
    subscription_id: str | None = None
    if request.method == "event.subscribe":
        name = require_string_field(value, "name")
    elif request.method == "event.unsubscribe":
        subscription_id = require_string_field(value, "subscriptionId")
    return WebUIEventRequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        method=request.method,
        name=name,
        subscription_id=subscription_id,
    )


def parse_resource_request(value: JSONValue, request: WebUIRequest) -> WebUIResourceRequest:
    """Validate a decoded WebUI resource request."""

    if request.channel != "resource" or request.method not in WEBUI_RESOURCE_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI resource method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    resource_id: str | None = None
    resource_ref: WebUIResourceRef | None = None
    byte_length: int | None = None
    mime: str | None = None
    if request.method == "resource.info":
        resource_id = require_string_field(value, "resourceId")
    elif request.method == "resource.upload":
        resource_id = None
        byte_length = require_int_field(value, "byteLength", lower=1)
        mime = require_string_field(value, "mime")
    elif request.method == "resource.url":
        resource_ref = parse_resource_ref(require_object_field(value, "resourceRef"))
        if value.get("mode", "default") not in ("default", "media"):
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "Unsupported resource URL mode.")
    return WebUIResourceRequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        method=request.method,
        resource_id=resource_id,
        resource_ref=resource_ref,
        byte_length=byte_length if request.method == "resource.upload" else None,
        mime=mime if request.method == "resource.upload" else None,
        mode="media" if request.method == "resource.url" and value.get("mode") == "media" else "default",
    )


def parse_window_request(value: JSONValue, request: WebUIRequest) -> WebUIWindowRequest:
    """Validate a decoded WebUI current-window request."""

    if request.channel != "window" or request.method not in WEBUI_WINDOW_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI window method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    for key in ("target", "windowKey", "surfaceId", "clientKey", "pluginId"):
        if key in value:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI window request target is host-owned.")
    payload = request.payload
    if payload is None:
        reason = "page_close"
    elif isinstance(payload, dict):
        for key in ("target", "windowKey", "sessionId", "documentId", "surfaceId", "clientKey", "pluginId"):
            if key in payload:
                raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI window request target is host-owned.")
        raw_reason = payload.get("reason")
        if raw_reason is None:
            reason = "page_close"
        elif isinstance(raw_reason, str):
            reason = _validate_window_close_reason(raw_reason)
        else:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI window close reason must be a string.")
    else:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI window request payload must be an object.")
    return WebUIWindowRequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        method=request.method,
        reason=reason,
    )


def success_response(
    *,
    request_id: str,
    session_id: str,
    document_id: str,
    channel: WebUIRequestChannel,
    method: str,
    result: JSONValue,
) -> WebUIResponse:
    """Build a successful WebUI response."""

    _validate_response_route(channel=channel, method=method)
    return WebUIResponse(
        request_id=request_id,
        session_id=session_id,
        document_id=document_id,
        channel=channel,
        method=method,
        result=validate_json_value(result),
    )


def error_response(
    *,
    request_id: str,
    session_id: str,
    document_id: str,
    channel: WebUIRequestChannel,
    method: str,
    code: WebUIErrorCode,
    message: str,
    debug_id: str | None = None,
) -> WebUIResponse:
    """Build a sanitized WebUI error response."""

    _validate_error_response_route(channel=channel, method=method)
    # retryable is always False here -- retry policy belongs to the SDK and
    # only read-only methods are allowed to retry automatically.
    error_code = _require_error_code(code)
    error: dict[str, JSONValue] = {
        "code": error_code.value,
        "message": message,
        "retryable": False,
    }
    if debug_id is not None:
        error["debugId"] = debug_id
    return WebUIResponse(
        request_id=request_id,
        session_id=session_id,
        document_id=document_id,
        channel=channel,
        method=method,
        error=error,
    )


def lifecycle_ready_response(*, request: WebUIRequest, connection_epoch: int) -> WebUIResponse:
    """Build the host-confirmed WebUI ready handshake response."""

    return success_response(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        channel="lifecycle",
        method="lifecycle.ready",
        result={
            "wireRevision": WEBUI_PROTOCOL_VERSION,
            "features": [],
            "lifecycleKinds": list(WEBUI_LIFECYCLE_KINDS),
            "connectionEpoch": connection_epoch,
        },
    )


def encode_response(response: WebUIResponse) -> str:
    """Encode a response for delivery into the WebUI document."""

    if response.error is None:
        _validate_response_route(channel=response.channel, method=response.method)
    else:
        _validate_error_response_route(channel=response.channel, method=response.method)
    payload: dict[str, JSONValue] = {
        "protocolVersion": WEBUI_PROTOCOL_VERSION,
        "messageType": "response",
        "requestId": response.request_id,
        "sessionId": response.session_id,
        "documentId": response.document_id,
        "channel": response.channel,
        "method": response.method,
    }
    if response.error is not None:
        payload["ok"] = False
        payload["error"] = response.error
    else:
        payload["ok"] = True
        payload["result"] = response.result
    return encode_base64_json(payload)


def _validate_response_route(*, channel: str, method: str) -> None:
    if (channel, method) not in WEBUI_REQUEST_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI response method.")


def _require_error_code(code: object) -> WebUIErrorCode:
    if not isinstance(code, WebUIErrorCode):
        raise TypeError("WebUI error response code must be a WebUIErrorCode.")
    return code


def _validate_error_response_route(*, channel: str, method: str) -> None:
    _request_channel(channel)
    if not method:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI response method.")


def _request_channel(value: str) -> WebUIRequestChannel:
    if value == "action":
        return "action"
    if value == "animation":
        return "animation"
    if value == "state":
        return "state"
    if value == "event":
        return "event"
    if value == "lifecycle":
        return "lifecycle"
    if value == "interaction":
        return "interaction"
    if value == "resource":
        return "resource"
    if value == "window":
        return "window"
    raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI request channel.")


def _validate_window_close_reason(value: str) -> str:
    reason = value.strip()
    if not reason:
        return "page_close"
    if "\x00" in reason or len(reason) > 64:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI window close reason is invalid.")
    return reason


__all__ = [
    "WEBUI_ANIMATION_METHODS",
    "WEBUI_LIFECYCLE_KINDS",
    "WEBUI_EVENT_METHODS",
    "WEBUI_INTERACTION_EVENT_METHODS",
    "WEBUI_INTERACTION_REQUEST_METHODS",
    "WEBUI_REQUEST_METHODS",
    "WEBUI_RESOURCE_IO_METHODS",
    "WEBUI_RESOURCE_METHODS",
    "WEBUI_STATE_METHODS",
    "WEBUI_WINDOW_METHODS",
    "WebUIActionRequest",
    "WebUIEventRequest",
    "WebUIImportReceiptRecord",
    "WebUIRequest",
    "WebUIRequestChannel",
    "WebUIResourceIORequest",
    "WebUIResourceRequest",
    "WebUIResponse",
    "WebUISaveCommitItem",
    "WebUIStateRequest",
    "WebUIWindowRequest",
    "encode_response",
    "error_response",
    "lifecycle_ready_response",
    "parse_action_request",
    "parse_event_request",
    "parse_resource_io_request",
    "parse_resource_request",
    "parse_state_request",
    "parse_webui_request",
    "parse_window_request",
    "success_response",
]
