"""Support helpers for transform interaction controller request handling."""

from __future__ import annotations

from ....contracts.client_context import client_scope_key
from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ..budget import release_request, reserve_request, webui_request_budget_store
from ..protocol import WebUIResponse, error_response, success_response
from ..protocol_base import WebUIErrorCode
from .transform_backend import (
    InteractionTransformBackendPort,
    current_interaction_transform_backend,
)
from .transform_protocol import WebUIInteractionTransformRequest

_TIMER_FALLBACK_INTERVAL_SECONDS = 1.0 / 60.0


def interaction_error_response(
    *,
    request: WebUIInteractionTransformRequest,
    session: WebSessionInfo,
    code: WebUIErrorCode,
    message: str,
) -> WebUIResponse:
    return error_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="interaction",
        method=request.method,
        code=code,
        message=message,
    )


def interaction_success_response(
    *,
    request: WebUIInteractionTransformRequest,
    session: WebSessionInfo,
    result: JSONValue,
) -> WebUIResponse:
    return success_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="interaction",
        method=request.method,
        result=result,
    )


def reserve_interaction_request_budget(*, session: WebSessionInfo) -> WebUIErrorCode | None:
    document_id = session.document_id
    if document_id is None:
        return WebUIErrorCode.SESSION_CLOSED
    return reserve_request(
        webui_request_budget_store(),
        scope_key=client_scope_key(session.plugin_id, session.client_key),
        session_id=session.session_id,
        document_id=document_id,
    )


def release_interaction_request_budget(*, session: WebSessionInfo) -> None:
    document_id = session.document_id
    if document_id is None:
        return
    release_request(
        webui_request_budget_store(),
        scope_key=client_scope_key(session.plugin_id, session.client_key),
        session_id=session.session_id,
        document_id=document_id,
    )


def preview_interval(*, backend: InteractionTransformBackendPort | None) -> float:
    active_backend = backend or current_interaction_transform_backend()
    if active_backend is None:
        return _TIMER_FALLBACK_INTERVAL_SECONDS
    return max(0.001, active_backend.preview_interval_seconds())


__all__ = [
    "interaction_error_response",
    "interaction_success_response",
    "preview_interval",
    "release_interaction_request_budget",
    "reserve_interaction_request_budget",
]
