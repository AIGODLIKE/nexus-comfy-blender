"""Resource-specific helpers for WebUI session message handling."""

from __future__ import annotations

from ....contracts.session import WebSessionInfo
from ...webui.host_message import HostMessage
from ...webui.protocol import WebUIResourceIORequest, WebUIResourceRequest, WebUIResponse, error_response
from ...webui.protocol_base import WebUIErrorCode
from ...webui.resource.dispatch import dispatch_webui_resource, dispatch_webui_resource_io
from . import support as _support


def dispatch_webui_resource_request(
    *,
    session: WebSessionInfo,
    request: WebUIResourceRequest,
) -> tuple[WebUIResponse, tuple[HostMessage, ...]]:
    if not _support.webui_document_is_trusted(session):
        return (
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="resource",
                method=request.method,
                code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
                message="WebUI resource requests are only accepted from local plugin pages.",
            ),
            (),
        )
    return dispatch_webui_resource(session=session, request=request).response, ()


def dispatch_webui_resource_io_request(
    *,
    session: WebSessionInfo,
    request: WebUIResourceIORequest,
) -> tuple[WebUIResponse, tuple[HostMessage, ...]]:
    if not _support.webui_document_is_trusted(session):
        return (
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="resource",
                method=request.method,
                code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
                message="WebUI resource requests are only accepted from local plugin pages.",
            ),
            (),
        )
    return dispatch_webui_resource_io(session=session, request=request).response, ()


__all__ = ["dispatch_webui_resource_io_request", "dispatch_webui_resource_request"]
