"""Current-window WebUI request dispatch."""

from __future__ import annotations

from dataclasses import dataclass

from ....cef.page_data import PageDataTarget
from ....contracts.client_context import client_scope_key
from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo
from ...helper.ports import HelperWebUIPort
from ...webui.budget import release_request, reserve_request, webui_request_budget_store
from ...webui.protocol import WebUIResponse, WebUIWindowRequest, error_response, success_response
from ...webui.protocol_base import WebUIErrorCode
from ...webui.session_identity import current_document_id_for_request
from ..host_port import WebSessionHostPort
from ..state.store import WebSessionStore
from . import support as _support


@dataclass(frozen=True, slots=True)
class CloseCurrentWindowCommand:
    """A post-response close of the current Web host window."""

    plugin_id: str
    client_key: str
    window_key: str
    session_id: str
    document_id: str
    surface_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class WebUIWindowDispatchResult:
    """Window dispatch response plus operations that must run after response delivery."""

    response: WebUIResponse
    deferred_operations: tuple[CloseCurrentWindowCommand, ...] = ()


@dataclass(frozen=True, slots=True)
class PendingWindowClose:
    command: CloseCurrentWindowCommand
    helper: HelperWebUIPort
    target: PageDataTarget
    delivery_end: int


def dispatch_webui_window_request(
    *,
    session: WebSessionInfo,
    request: WebUIWindowRequest,
    trusted_document: bool,
    host_port: WebSessionHostPort,
) -> WebUIWindowDispatchResult:
    """Dispatch one current-window request from the active local document."""

    if not trusted_document:
        return WebUIWindowDispatchResult(
            _window_error_response(
                session=session,
                request=request,
                code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
                message="WebUI window requests are only accepted from local plugin pages.",
            )
        )
    document_id = current_document_id_for_request(session=session, request=request)
    if document_id is None:
        return WebUIWindowDispatchResult(
            _window_error_response(
                session=session,
                request=request,
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI request target is no longer current.",
            )
        )
    if session.window_key is None:
        return WebUIWindowDispatchResult(_window_not_available(session=session, request=request))
    if not host_port.current_window_matches(session=session, window_key=session.window_key):
        return WebUIWindowDispatchResult(_window_not_available(session=session, request=request))

    scope_key = client_scope_key(session.plugin_id, session.client_key)
    budget_error = reserve_request(
        webui_request_budget_store(),
        scope_key=scope_key,
        session_id=session.session_id,
        document_id=document_id,
    )
    if budget_error is not None:
        return WebUIWindowDispatchResult(
            _window_error_response(
                session=session,
                request=request,
                code=budget_error,
                message="WebUI request budget exceeded.",
            )
        )
    try:
        return WebUIWindowDispatchResult(
            success_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=document_id,
                channel="window",
                method=request.method,
                result={"closed": True},
            ),
            deferred_operations=(
                CloseCurrentWindowCommand(
                    plugin_id=session.plugin_id,
                    client_key=session.client_key,
                    window_key=session.window_key,
                    session_id=session.session_id,
                    document_id=document_id,
                    surface_id=session.surface_id,
                    reason=request.reason,
                ),
            ),
        )
    finally:
        release_request(
            webui_request_budget_store(),
            scope_key=scope_key,
            session_id=session.session_id,
            document_id=document_id,
        )


def execute_close_current_window(
    command: CloseCurrentWindowCommand,
    *,
    session_store: WebSessionStore,
    host_port: WebSessionHostPort,
) -> bool:
    """Run a deferred current-window close after the page response was sent."""

    session = session_store.get_session(command.session_id)
    if session is None or session.status in _TERMINAL_SESSION_STATUSES:
        return False
    if (
        session.plugin_id != command.plugin_id
        or session.client_key != command.client_key
        or session.session_id != command.session_id
        or session.document_id != command.document_id
        or session.surface_id != command.surface_id
        or session.window_key != command.window_key
    ):
        return False
    if not _support.webui_document_is_trusted(session):
        return False
    if not host_port.current_window_matches(session=session, window_key=command.window_key):
        return False
    return host_port.close_current_window(
        plugin_id=command.plugin_id,
        client_key=command.client_key,
        window_key=command.window_key,
        reason=command.reason,
    )


def _window_not_available(*, session: WebSessionInfo, request: WebUIWindowRequest) -> WebUIResponse:
    return _window_error_response(
        session=session,
        request=request,
        code=WebUIErrorCode.RESOURCE_NOT_AVAILABLE,
        message="WebUI window is not available.",
    )


def _window_error_response(
    *,
    session: WebSessionInfo,
    request: WebUIWindowRequest,
    code: WebUIErrorCode,
    message: str,
) -> WebUIResponse:
    return error_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="window",
        method=request.method,
        code=code,
        message=message,
    )


__all__ = [
    "CloseCurrentWindowCommand",
    "WebUIWindowDispatchResult",
    "dispatch_webui_window_request",
    "execute_close_current_window",
]
