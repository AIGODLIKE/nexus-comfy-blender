"""Small helpers for the WebUI state scheduler."""

from __future__ import annotations

from ....contracts.client_context import client_scope_key
from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ..host_message import HostMessage
from ..protocol import WebUIResponse, WebUIStateRequest, error_response, success_response
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from .payload import state_error_from_message
from .types import BuiltinStateSubscriptionTarget, StateSubscription


def require_document_id(session: WebSessionInfo) -> str:
    if session.document_id is None:
        raise WebUIProtocolError(WebUIErrorCode.SESSION_CLOSED, "WebUI document is no longer active.")
    return session.document_id


def require_state_key(request: WebUIStateRequest) -> str:
    if request.key is None:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI state key is required.")
    return request.key


def state_scope_key(session: WebSessionInfo) -> str:
    return client_scope_key(session.plugin_id, session.client_key)


def lifecycle_message_matches_current_session(message: HostMessage, *, session: WebSessionInfo) -> bool:
    return message.document_id == session.document_id and lifecycle_message_targets_session_surface(
        message,
        session=session,
    )


def lifecycle_message_targets_session_surface(message: HostMessage, *, session: WebSessionInfo) -> bool:
    if message.session_id != session.session_id:
        return False
    payload = message.payload
    if isinstance(payload, dict):
        return payload.get("surfaceId") == session.surface_id
    return True


def state_error_from_initial_messages(messages: tuple[HostMessage, ...]) -> tuple[WebUIErrorCode, str] | None:
    if len(messages) != 1:
        return None
    return state_error_from_message(messages[0])


def state_error_response_from_tuple(
    *,
    request: WebUIStateRequest,
    session: WebSessionInfo,
    error: tuple[WebUIErrorCode, str],
) -> WebUIResponse:
    code, message = error
    return state_error_response(request=request, session=session, code=code, message=message)


def subscribe_response(
    *,
    request: WebUIStateRequest,
    session: WebSessionInfo,
    subscription_id: str,
    canonical_key: str,
) -> WebUIResponse:
    return success_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="state",
        method=request.method,
        result={"subscriptionId": subscription_id, "canonicalKey": canonical_key},
    )


def state_error_response(
    *,
    request: WebUIStateRequest,
    session: WebSessionInfo,
    code: WebUIErrorCode,
    message: str,
) -> WebUIResponse:
    return error_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="state",
        method=request.method,
        code=code,
        message=message,
    )


def subscription_scope(subscription: StateSubscription) -> tuple[str, str, str, str, str, str, str]:
    return (
        subscription.plugin_id,
        subscription.client_key,
        subscription.surface_id,
        subscription.session_id,
        subscription.document_id,
        str(subscription.connection_epoch),
        subscription.canonical_key,
    )


def subscription_scope_for_query(
    *,
    session: WebSessionInfo,
    document_id: str,
    canonical_key: str,
) -> tuple[str, str, str, str, str, str, str]:
    return (
        session.plugin_id,
        session.client_key,
        session.surface_id,
        session.session_id,
        document_id,
        str(session.connection_epoch),
        canonical_key,
    )


def remove_subscription(
    *,
    subscriptions: dict[str, StateSubscription],
    dirty_subscription_ids: set[str],
    subscription_by_scope: dict[tuple[str, str, str, str, str, str, str], str],
    subscription: StateSubscription,
) -> None:
    subscriptions.pop(subscription.subscription_id, None)
    dirty_subscription_ids.discard(subscription.subscription_id)
    subscription_by_scope.pop(subscription_scope(subscription), None)


def pop_pending_lifecycle_messages(
    pending_messages: list[HostMessage],
    *,
    session: WebSessionInfo,
) -> tuple[tuple[HostMessage, ...], list[HostMessage]]:
    matched: list[HostMessage] = []
    remaining: list[HostMessage] = []
    for message in pending_messages:
        if lifecycle_message_matches_current_session(message, session=session):
            matched.append(message)
        elif lifecycle_message_targets_session_surface(message, session=session):
            continue
        else:
            remaining.append(message)
    return tuple(matched), remaining


def queue_lifecycle_messages(
    pending_messages: list[HostMessage],
    messages: tuple[HostMessage, ...],
    *,
    max_messages: int,
) -> None:
    if not messages:
        return
    pending_messages.extend(messages)
    overflow = len(pending_messages) - max_messages
    if overflow > 0:
        del pending_messages[:overflow]


def discard_pending_lifecycle_messages(
    pending_messages: list[HostMessage],
    *,
    session: WebSessionInfo,
) -> list[HostMessage]:
    if not pending_messages:
        return pending_messages
    return [
        message
        for message in pending_messages
        if not lifecycle_message_targets_session_surface(message, session=session)
    ]


def has_builtin_subscription(
    *,
    subscriptions: dict[str, StateSubscription],
    keys: tuple[str, ...],
) -> bool:
    key_set = frozenset(keys)
    return any(subscription.state_key in key_set for subscription in subscriptions.values())


def builtin_subscription_targets(
    *,
    subscriptions: dict[str, StateSubscription],
    keys: tuple[str, ...],
) -> tuple[BuiltinStateSubscriptionTarget, ...]:
    key_set = frozenset(keys)
    return tuple(
        BuiltinStateSubscriptionTarget(
            plugin_id=subscription.plugin_id,
            client_key=subscription.client_key,
            window_key=subscription.window_key,
            session_id=subscription.session_id,
            surface_id=subscription.surface_id,
            state_key=subscription.state_key,
            canonical_key=subscription.canonical_key,
            query=dict(subscription.query),
            fields=subscription_fields(subscription.query),
            connection_epoch=subscription.connection_epoch,
        )
        for subscription in subscriptions.values()
        if subscription.state_key in key_set
    )


def subscription_fields(query: dict[str, JSONValue]) -> tuple[str, ...]:
    fields = query.get("fields")
    if not isinstance(fields, list):
        return ()
    return tuple(field for field in fields if isinstance(field, str) and field)


__all__ = [
    "builtin_subscription_targets",
    "discard_pending_lifecycle_messages",
    "has_builtin_subscription",
    "lifecycle_message_matches_current_session",
    "lifecycle_message_targets_session_surface",
    "pop_pending_lifecycle_messages",
    "queue_lifecycle_messages",
    "require_document_id",
    "require_state_key",
    "remove_subscription",
    "state_error_from_initial_messages",
    "state_error_response",
    "state_error_response_from_tuple",
    "state_scope_key",
    "subscription_fields",
    "subscription_scope_for_query",
    "subscribe_response",
    "subscription_scope",
]
