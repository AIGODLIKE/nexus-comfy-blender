"""Lifecycle request helpers for WebUI sessions."""

from __future__ import annotations

from ....contracts.session import WebSessionInfo
from ...webui.host_message import HostMessage
from ...webui.protocol import WebUIRequest, WebUIResponse, error_response, lifecycle_ready_response
from ...webui.protocol_base import WebUIErrorCode
from ...webui.session_identity import current_document_id_for_request
from . import support as _support


def dispatch_webui_lifecycle_request(
    *,
    session: WebSessionInfo,
    request: WebUIRequest,
) -> tuple[WebUIResponse, tuple[HostMessage, ...]]:
    if not _support.webui_document_is_trusted(session):
        return (
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="lifecycle",
                method=request.method,
                code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
                message="WebUI lifecycle requests are only accepted from local plugin pages.",
            ),
            (),
        )
    if current_document_id_for_request(session=session, request=request) is None:
        return (
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="lifecycle",
                method=request.method,
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI request target is no longer current.",
            ),
            (),
        )
    return lifecycle_ready_response(request=request, connection_epoch=session.connection_epoch), ()


__all__ = ["dispatch_webui_lifecycle_request"]
