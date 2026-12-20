"""Dispatch parsed WebUI page requests for one active session."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial

from ....contracts.session import WebSessionInfo
from ...webui.action.builtins import BuiltinActionDispatchResult, dispatch_builtin_webui_action
from ...webui.action.registry import WebUIActionDispatchContext, dispatch_webui_action
from ...webui.animation_protocol import WebUIAnimationRequest, parse_animation_request
from ...webui.event_dispatch import WEBUI_EXTERNAL_FILES_IMPORT_EVENT, handle_event_request
from ...webui.host_message import HostMessage
from ...webui.protocol import (
    WEBUI_RESOURCE_IO_METHODS,
    WebUIEventRequest,
    WebUIRequest,
    WebUIResponse,
    WebUIStateRequest,
    error_response,
    parse_action_request,
    parse_event_request,
    parse_resource_io_request,
    parse_resource_request,
    parse_state_request,
    parse_window_request,
)
from ...webui.protocol_base import JSONValue, WebUIErrorCode, WebUIProtocolError
from ...webui.session_identity import current_document_id_for_request
from ...webui.state.guard import ValidatedStateGuard
from ...webui.state.scheduler import WebUIStateScheduler
from ...webui.state.scheduler_registry import invalidate_builtin_state_subscriptions
from ..host_port import WebSessionHostPort
from . import support as _support
from .animation import dispatch_webui_animation_request
from .interaction import WebUIInteractionTransformPump
from .lifecycle import dispatch_webui_lifecycle_request
from .resource import dispatch_webui_resource_io_request, dispatch_webui_resource_request
from .window import CloseCurrentWindowCommand, dispatch_webui_window_request


@dataclass(frozen=True, slots=True)
class WebUIDispatchResult:
    response: WebUIResponse | None
    host_messages: tuple[HostMessage, ...] = ()
    deferred_window_operations: tuple[CloseCurrentWindowCommand, ...] = ()
    flush_buffered_imports: bool = False


def dispatch_webui_parsed_request(
    *,
    session: WebSessionInfo,
    request: WebUIRequest,
    value: JSONValue,
    state_scheduler: WebUIStateScheduler,
    interaction_transform: WebUIInteractionTransformPump,
    host_port: WebSessionHostPort,
    source_is_current: Callable[[], bool],
    send_deferred_response: Callable[[WebUIResponse], bool],
    operation_key: str = "",
) -> WebUIDispatchResult:
    if request.channel == "action":
        return _dispatch_action(
            session=session,
            request=request,
            value=value,
            state_scheduler=state_scheduler,
            source_is_current=source_is_current,
            send_deferred_response=send_deferred_response,
        )
    if request.channel == "animation":
        return _dispatch_animation(session=session, request=request, value=value, host_port=host_port)
    if request.channel == "state":
        return _dispatch_state(session=session, request=request, value=value, state_scheduler=state_scheduler)
    if request.channel == "event":
        return _dispatch_event(session=session, request=request, value=value)
    if request.channel == "interaction":
        return _dispatch_interaction(
            session=session,
            request=request,
            value=value,
            interaction_transform=interaction_transform,
            operation_key=operation_key,
        )
    if request.channel == "resource":
        return _dispatch_resource(session=session, request=request, value=value)
    if request.channel == "window":
        return _dispatch_window(session=session, request=request, value=value, host_port=host_port)
    if request.channel == "lifecycle" and request.method == "lifecycle.ready":
        response, host_messages = dispatch_webui_lifecycle_request(session=session, request=request)
        return WebUIDispatchResult(response, host_messages)
    return WebUIDispatchResult(
        _support.request_error_response(
            request=request,
            session=session,
            code=WebUIErrorCode.INVALID_MESSAGE,
            message="Unsupported WebUI request method.",
        )
    )


def dispatch_webui_event_request(
    *,
    session: WebSessionInfo,
    request: WebUIEventRequest,
    trusted_document: bool,
) -> WebUIResponse:
    if not trusted_document:
        return error_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=request.document_id,
            channel="event",
            method=request.method,
            code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
            message="WebUI event requests are only accepted from local plugin pages.",
        )
    if current_document_id_for_request(session=session, request=request) is None:
        return error_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=request.document_id,
            channel="event",
            method=request.method,
            code=WebUIErrorCode.SESSION_CLOSED,
            message="WebUI request target is no longer current.",
        )
    return handle_event_request(session=session, request=request)


def dispatch_webui_animation(
    *,
    session: WebSessionInfo,
    request: WebUIAnimationRequest,
    trusted_document: bool,
    host_port: WebSessionHostPort,
) -> WebUIResponse:
    return dispatch_webui_animation_request(
        session=session,
        request=request,
        trusted_document=trusted_document,
        host_port=host_port,
    )


def dispatch_webui_state_request(
    *,
    session: WebSessionInfo,
    request: WebUIStateRequest,
    state_scheduler: WebUIStateScheduler,
    trusted_document: bool,
) -> tuple[WebUIResponse, tuple[HostMessage, ...]]:
    if not trusted_document:
        return (
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="state",
                method=request.method,
                code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
                message="WebUI state requests are only accepted from local plugin pages.",
            ),
            (),
        )
    if current_document_id_for_request(session=session, request=request) is None:
        return (
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="state",
                method=request.method,
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI request target is no longer current.",
            ),
            (),
        )
    return state_scheduler.handle_request(
        session=session,
        request=request,
        origin=_support.origin_for_session(session),
    )


def _dispatch_action(
    *,
    session: WebSessionInfo,
    request: WebUIRequest,
    value: JSONValue,
    state_scheduler: WebUIStateScheduler,
    source_is_current: Callable[[], bool],
    send_deferred_response: Callable[[WebUIResponse], bool],
) -> WebUIDispatchResult:
    try:
        action_request = parse_action_request(value, request)
    except WebUIProtocolError as exc:
        return _parse_error_result(session=session, request=request, error=exc)
    if not _support.webui_document_is_trusted(session):
        return WebUIDispatchResult(
            _support.request_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
                message="WebUI actions are only accepted from local plugin pages.",
            ),
        )
    document_id = current_document_id_for_request(session=session, request=request)
    if document_id is None:
        return WebUIDispatchResult(
            _support.request_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI document is no longer active.",
            ),
        )

    def validate_state_guard(payload: JSONValue, allowed_state_keys: tuple[str, ...]) -> ValidatedStateGuard:
        if not source_is_current():
            raise WebUIProtocolError(WebUIErrorCode.SESSION_CLOSED, "The action's document is no longer current.")
        return state_scheduler.validate_action_state_guard(
            session=session,
            payload=payload,
            allowed_state_keys=allowed_state_keys,
        )

    builtin_result = dispatch_builtin_webui_action(
        plugin_id=session.plugin_id,
        client_key=session.client_key,
        session_id=session.session_id,
        document_id=document_id,
        surface_id=session.surface_id,
        window_key=session.window_key,
        origin=_support.origin_for_session(session),
        request=action_request,
        validate_state_guard=validate_state_guard,
    )
    if isinstance(builtin_result, Future):
        builtin_result.add_done_callback(partial(_finish_deferred_builtin, source_is_current, send_deferred_response))
        return WebUIDispatchResult(None)
    result = (
        builtin_result
        if builtin_result is not None
        else dispatch_webui_action(
            context=WebUIActionDispatchContext(
                plugin_id=session.plugin_id,
                client_key=session.client_key,
                session_id=session.session_id,
                document_id=document_id,
                surface_id=session.surface_id,
                browser_state_key=session.browser_state_key,
                connection_epoch=session.connection_epoch,
                window_key=session.window_key,
                origin=_support.origin_for_session(session),
            ),
            request=action_request,
            validate_state_guard=validate_state_guard,
        )
    )
    if result.invalidates:
        for key in result.invalidates:
            if key.startswith("blender."):
                invalidate_builtin_state_subscriptions(key=key)
            else:
                state_scheduler.invalidate_state(
                    plugin_id=session.plugin_id,
                    client_key=session.client_key,
                    key=key,
                )
        return WebUIDispatchResult(result.response, state_scheduler.flush_session(session=session))
    return WebUIDispatchResult(result.response)


def _finish_deferred_builtin(
    source_is_current: Callable[[], bool],
    send: Callable[[WebUIResponse], bool],
    done: Future[BuiltinActionDispatchResult],
) -> None:
    if done.cancelled():
        return
    completed = done.result()
    for key in completed.invalidates:
        invalidate_builtin_state_subscriptions(key=key)
    if source_is_current():
        send(completed.response)


def _dispatch_animation(
    *, session: WebSessionInfo, request: WebUIRequest, value: JSONValue, host_port: WebSessionHostPort
) -> WebUIDispatchResult:
    try:
        animation_request = parse_animation_request(value, request)
    except WebUIProtocolError as exc:
        return _parse_error_result(session=session, request=request, error=exc)
    return WebUIDispatchResult(
        dispatch_webui_animation(
            session=session,
            request=animation_request,
            trusted_document=_support.webui_document_is_trusted(session),
            host_port=host_port,
        )
    )


def _dispatch_state(
    *,
    session: WebSessionInfo,
    request: WebUIRequest,
    value: JSONValue,
    state_scheduler: WebUIStateScheduler,
) -> WebUIDispatchResult:
    try:
        state_request = parse_state_request(value, request)
    except WebUIProtocolError as exc:
        return _parse_error_result(session=session, request=request, error=exc)
    response, host_messages = dispatch_webui_state_request(
        session=session,
        request=state_request,
        state_scheduler=state_scheduler,
        trusted_document=_support.webui_document_is_trusted(session),
    )
    return WebUIDispatchResult(response, host_messages)


def _dispatch_event(*, session: WebSessionInfo, request: WebUIRequest, value: JSONValue) -> WebUIDispatchResult:
    try:
        event_request = parse_event_request(value, request)
    except WebUIProtocolError as exc:
        return _parse_error_result(session=session, request=request, error=exc)
    response = dispatch_webui_event_request(
        session=session,
        request=event_request,
        trusted_document=_support.webui_document_is_trusted(session),
    )
    return WebUIDispatchResult(
        response,
        flush_buffered_imports=(
            response.error is None
            and event_request.method == "event.subscribe"
            and event_request.name == WEBUI_EXTERNAL_FILES_IMPORT_EVENT
        ),
    )


def _dispatch_interaction(
    *,
    session: WebSessionInfo,
    request: WebUIRequest,
    value: JSONValue,
    interaction_transform: WebUIInteractionTransformPump,
    operation_key: str,
) -> WebUIDispatchResult:
    response, host_messages = interaction_transform.handle_request(
        session=session,
        request=request,
        value=value,
        trusted_document=_support.webui_document_is_trusted(session),
        operation_key=operation_key,
    )
    return WebUIDispatchResult(response, host_messages)


def _dispatch_resource(*, session: WebSessionInfo, request: WebUIRequest, value: JSONValue) -> WebUIDispatchResult:
    if request.method in WEBUI_RESOURCE_IO_METHODS:
        return _dispatch_resource_io(session=session, request=request, value=value)
    try:
        resource_request = parse_resource_request(value, request)
    except WebUIProtocolError as exc:
        return _parse_error_result(session=session, request=request, error=exc)
    response, host_messages = dispatch_webui_resource_request(session=session, request=resource_request)
    return WebUIDispatchResult(response, host_messages)


def _dispatch_resource_io(*, session: WebSessionInfo, request: WebUIRequest, value: JSONValue) -> WebUIDispatchResult:
    try:
        resource_io_request = parse_resource_io_request(value, request)
    except WebUIProtocolError as exc:
        return _parse_error_result(session=session, request=request, error=exc)
    response, host_messages = dispatch_webui_resource_io_request(session=session, request=resource_io_request)
    return WebUIDispatchResult(response, host_messages)


def _dispatch_window(
    *, session: WebSessionInfo, request: WebUIRequest, value: JSONValue, host_port: WebSessionHostPort
) -> WebUIDispatchResult:
    try:
        window_request = parse_window_request(value, request)
    except WebUIProtocolError as exc:
        return _parse_error_result(session=session, request=request, error=exc)
    result = dispatch_webui_window_request(
        session=session,
        request=window_request,
        trusted_document=_support.webui_document_is_trusted(session),
        host_port=host_port,
    )
    return WebUIDispatchResult(result.response, deferred_window_operations=result.deferred_operations)


def _parse_error_result(
    *,
    session: WebSessionInfo,
    request: WebUIRequest,
    error: WebUIProtocolError,
) -> WebUIDispatchResult:
    return WebUIDispatchResult(
        _support.request_error_response(
            request=request,
            session=session,
            code=error.code,
            message=error.message,
        )
    )


__all__ = [
    "WebUIDispatchResult",
    "dispatch_webui_animation",
    "dispatch_webui_event_request",
    "dispatch_webui_parsed_request",
    "dispatch_webui_state_request",
]
