"""Page-animation WebUI request dispatch."""

from __future__ import annotations

import time

from ....contracts.session import WebSessionInfo
from ...webui.animation_protocol import WebUIAnimationRequest
from ...webui.protocol import WebUIResponse, error_response, success_response
from ...webui.protocol_base import WebUIErrorCode
from ...webui.session_identity import current_document_id_for_request
from ..host_port import WebSessionHostPort


def dispatch_webui_animation_request(
    *,
    session: WebSessionInfo,
    request: WebUIAnimationRequest,
    trusted_document: bool,
    host_port: WebSessionHostPort,
) -> WebUIResponse:
    """Dispatch one trusted page-animation redraw lease request."""

    if not trusted_document:
        return error_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=request.document_id,
            channel="animation",
            method=request.method,
            code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
            message="WebUI animation requests are only accepted from local plugin pages.",
        )
    if current_document_id_for_request(session=session, request=request) is None:
        return error_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=request.document_id,
            channel="animation",
            method=request.method,
            code=WebUIErrorCode.SESSION_CLOSED,
            message="WebUI request target is no longer current.",
        )
    request_time = time.monotonic()
    lease = host_port.request_animation_redraw_lease(
        session_id=session.session_id,
        ttl_seconds=request.ttl_ms / 1000.0,
        fps=request.fps,
        now=request_time,
    )
    effective_ttl_ms = 0.0 if lease is None else round(max(0.0, lease.expires_at_monotonic - request_time) * 1000.0, 6)
    return success_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="animation",
        method=request.method,
        result={
            "active": lease is not None,
            "ttlMs": effective_ttl_ms,
            "fps": 0.0 if lease is None else lease.fps,
        },
    )


__all__ = ["dispatch_webui_animation_request"]
