"""Small helpers for WebUI visible-session pumping."""

from __future__ import annotations

from urllib.parse import urlsplit

from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo
from ....contracts.source import WebSourceKind
from ...availability.package.metadata import CURRENT_WEB_PROTOCOL
from ...source.resource_resolver import WEB_LOCAL_PAGE_SCHEME, is_local_origin_host
from ...webui.protocol import WebUIRequest, WebUIRequestChannel, WebUIResponse, encode_response, error_response
from ...webui.protocol_base import JSONValue, WebUIErrorCode, WebUIProtocolError
from ...webui.session_identity import connection_identity_matches

ContextLifecycleIdentity = tuple[str, str, str, bool, int, int]


def json_string(value: JSONValue | None) -> str | None:
    return value if isinstance(value, str) else None


def json_bool(value: JSONValue | None) -> bool | None:
    return value if isinstance(value, bool) else None


def context_identity_from_payload(
    value: dict[str, JSONValue],
    *,
    session_id: str,
    helper_epoch: int,
) -> ContextLifecycleIdentity | None:
    document_id = json_string(value.get("documentId"))
    context_token = json_string(value.get("contextToken"))
    url = json_string(value.get("url"))
    frame_id = json_string(value.get("frameId"))
    trusted = json_bool(value.get("trusted"))
    if not document_id or not context_token or not url or not frame_id:
        return None
    if json_string(value.get("sessionId")) != session_id or trusted is None:
        return None
    browser_id = value.get("browserId")
    runtime_protocol = value.get("runtimeProtocol")
    page_generation = value.get("pageGeneration")
    if type(browser_id) is not int or browser_id <= 0:
        return None
    if type(runtime_protocol) is not int or runtime_protocol != CURRENT_WEB_PROTOCOL:
        return None
    if type(page_generation) is not int or not 0 < page_generation < 2**64:
        return None
    return document_id, context_token, url, trusted, helper_epoch, page_generation


def origin_for_session(session: WebSessionInfo) -> str:
    source = session.source
    if source.resource_root_id is None:
        return f"{source.kind.value}:{source.value}"
    return f"{source.kind.value}:{session.plugin_id}:{source.resource_root_id}"


def webui_document_is_trusted(session: WebSessionInfo) -> bool:
    return session.source.kind == WebSourceKind.LOCAL_PLUGIN and session.document_id is not None


def action_source_is_current(source: WebSessionInfo, current: WebSessionInfo | None) -> bool:
    return (
        current is not None
        and current.status not in _TERMINAL_SESSION_STATUSES
        and connection_identity_matches(source, current)
    )


def local_file_document_key(url: str | None) -> tuple[str, str, str] | None:
    """Return the local document key for a framework-local page URL.

    Accepts legacy ``file`` pages and the current
    ``http://<local_origin>/`` local pages; the key compares scheme,
    normalized host, and path while ignoring query and fragment. Capability
    URLs, remote pages, and unknown schemes are never trusted local documents.
    """

    if url is None:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme == "file":
        if not parts.path.startswith("/"):
            return None
        try:
            host = parts.hostname
        except ValueError:
            return None
        return ("file", (host or "").lower(), parts.path)
    if scheme == WEB_LOCAL_PAGE_SCHEME:
        # ``urlsplit().hostname`` lowercases, but the local origin is strictly
        # lowercase ASCII by construction; validate the raw authority instead so
        # uppercase variants stay rejected consistently with the helper.
        authority = parts.netloc
        if not is_local_origin_host(authority):
            return None
        if not parts.path.startswith("/"):
            return None
        return (WEB_LOCAL_PAGE_SCHEME, authority, parts.path)
    return None


def is_interaction_update_message(value: JSONValue) -> bool:
    if not isinstance(value, dict):
        return False
    return value.get("channel") == "interaction" and value.get("method") == "interaction.update"


def encode_response_for_delivery(response: WebUIResponse) -> str:
    try:
        return encode_response(response)
    except WebUIProtocolError:
        return encode_response(
            error_response(
                request_id=response.request_id,
                session_id=response.session_id,
                document_id=response.document_id,
                channel=response.channel,
                method=response.method,
                code=WebUIErrorCode.SERIALIZATION_FAILED,
                message="WebUI response could not be serialized.",
            )
        )


def error_response_from_payload(
    value: JSONValue,
    *,
    session: WebSessionInfo,
    error: WebUIProtocolError,
) -> WebUIResponse | None:
    if not isinstance(value, dict):
        return None
    request_id = value.get("requestId")
    session_id = value.get("sessionId")
    document_id = value.get("documentId")
    channel = value.get("channel")
    method = value.get("method")
    if not isinstance(request_id, str) or not request_id:
        return None
    if not isinstance(session_id, str) or not session_id:
        return None
    if not isinstance(document_id, str) or not document_id:
        return None
    if not isinstance(method, str) or not method:
        return None
    response_channel = response_channel_for_value(channel)
    if response_channel is None:
        return None
    if session_id != session.session_id:
        return None
    return error_response(
        request_id=request_id,
        session_id=session.session_id,
        document_id=document_id,
        channel=response_channel,
        method=method,
        code=error.code,
        message=error.message,
    )


def request_error_response(
    *,
    request: WebUIRequest,
    session: WebSessionInfo,
    code: WebUIErrorCode,
    message: str,
) -> WebUIResponse:
    return error_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel=request.channel,
        method=request.method,
        code=code,
        message=message,
    )


def response_channel_for_value(value: JSONValue | None) -> WebUIRequestChannel | None:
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
    return None


__all__ = [
    "ContextLifecycleIdentity",
    "action_source_is_current",
    "context_identity_from_payload",
    "encode_response_for_delivery",
    "error_response_from_payload",
    "is_interaction_update_message",
    "json_bool",
    "json_string",
    "local_file_document_key",
    "origin_for_session",
    "request_error_response",
    "response_channel_for_value",
    "webui_document_is_trusted",
]
