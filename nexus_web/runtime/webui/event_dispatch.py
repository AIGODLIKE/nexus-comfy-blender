"""Host-owned WebUI event subscription and dispatch ledger."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from threading import RLock
from types import TracebackType
from typing import Protocol, cast

from ...cef.page_data import PageDataWrite
from ...contracts.client_context import client_scope_key
from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from .budget import (
    discard_client_request_budgets,
    discard_request_budgets,
    release_request,
    reserve_request,
    webui_request_budget_store,
)
from .host_message import CHANNEL_EVENT, HostMessage
from .protocol import WebUIEventRequest, WebUIResponse, error_response, success_response
from .protocol_base import WebUIErrorCode, WebUIProtocolError, validate_json_value
from .session_identity import (
    connection_identity_matches,
    document_identity_matches_request,
    session_can_receive_messages,
)

_WEBUI_EVENT_NAMESPACE = shared_namespace("webui")
_WEBUI_EVENT_REGISTRY_NAME = "event_dispatch"
_EVENT_NAME_RE = re.compile(r"^plugin\.[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
WEBUI_EXTERNAL_FILES_IMPORT_EVENT = "nexus.external_files.import"
WEBUI_RESOURCE_COMPLETED_EVENT = "nexus.resource.completed"
_FRAMEWORK_EVENT_NAMES = frozenset((WEBUI_EXTERNAL_FILES_IMPORT_EVENT, WEBUI_RESOURCE_COMPLETED_EVENT))
_MAX_PENDING_EVENT_MESSAGES = 128
MAX_EVENT_SUBSCRIPTIONS_PER_DOCUMENT = 64


class _LockLike(Protocol):
    def __enter__(self) -> object: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...


def _new_pending_messages() -> list[HostMessage]:
    return []


@dataclass(slots=True)
class _EventSubscription:
    subscription_id: str
    plugin_id: str
    client_key: str
    surface_id: str
    session_id: str
    document_id: str
    connection_epoch: int
    name: str
    ref_count: int = 1
    pending_messages: list[HostMessage] = field(default_factory=_new_pending_messages)


def handle_event_request(
    *,
    session: WebSessionInfo,
    request: WebUIEventRequest,
) -> WebUIResponse:
    """Dispatch one event subscription request."""

    if session.document_id is None:
        return _event_error_response(
            request=request,
            session=session,
            code=WebUIErrorCode.SESSION_CLOSED,
            message="WebUI document is no longer active.",
        )
    budget_error = reserve_request(
        webui_request_budget_store(),
        scope_key=_event_scope_key(session),
        session_id=session.session_id,
        document_id=session.document_id,
    )
    if budget_error is not None:
        return _event_error_response(
            request=request,
            session=session,
            code=budget_error,
            message="WebUI request budget exceeded.",
        )
    try:
        try:
            if request.method == "event.subscribe":
                return _subscribe_event(session=session, request=request)
            if request.method == "event.unsubscribe":
                return _unsubscribe_event(session=session, request=request)
        except WebUIProtocolError as exc:
            return _event_error_response(request=request, session=session, code=exc.code, message=exc.message)
        return _event_error_response(
            request=request,
            session=session,
            code=WebUIErrorCode.INVALID_MESSAGE,
            message="Unsupported WebUI event method.",
        )
    finally:
        release_request(
            webui_request_budget_store(),
            scope_key=_event_scope_key(session),
            session_id=session.session_id,
            document_id=session.document_id,
        )


def emit_webui_event(*, plugin_id: str, client_key: str, name: str, payload: JSONValue) -> int:
    """Queue one plugin event for currently subscribed documents."""

    event_name = validate_plugin_event_name(name)
    event_payload = validate_json_value(payload)
    delivered = 0
    with _event_lock():
        for subscription in tuple(_subscriptions().values()):
            if subscription.plugin_id != plugin_id or subscription.client_key != client_key:
                continue
            if subscription.name != event_name:
                continue
            _queue_event_message(subscription, payload=event_payload)
            delivered += 1
    return delivered


def emit_webui_event_to_session(*, session: WebSessionInfo, name: str, payload: JSONValue) -> int:
    """Queue one framework event for a specific current document."""

    event_name = validate_framework_event_name(name)
    if session.document_id is None:
        return 0
    with _event_lock():
        subscribers = tuple(
            subscription
            for subscription in _subscriptions().values()
            if subscription.name == event_name and connection_identity_matches(subscription, session)
        )
        if not subscribers:
            return 0
        event_payload = validate_json_value(payload)
        for subscription in subscribers:
            _queue_event_message(subscription, payload=event_payload)
    return len(subscribers)


def framework_event_message_for_session(
    *,
    session: WebSessionInfo,
    name: str,
    payload: JSONValue,
) -> HostMessage | None:
    """Build one subscribed framework event without queueing or popping it.

    Resource IO completion uses this narrow path because acceptance is the
    target Helper control write, not insertion into the generic pending list.
    """

    event_name = validate_framework_event_name(name)
    event_payload = validate_json_value(payload)
    if session.document_id is None:
        return None
    with _event_lock():
        for subscription in tuple(_subscriptions().values()):
            if subscription.name != event_name:
                continue
            if connection_identity_matches(subscription, session):
                return _event_message(subscription, payload=event_payload)
    return None


def flush_event_messages(
    *, session: WebSessionInfo, accept: Callable[[HostMessage], PageDataWrite] | None = None
) -> tuple[HostMessage, ...]:
    """Return queued event messages for one current document."""

    if not session_can_receive_messages(session):
        return ()
    messages: list[HostMessage] = []
    with _event_lock():
        for subscription in tuple(_subscriptions().values()):
            if not connection_identity_matches(subscription, session):
                continue
            while subscription.pending_messages:
                message = subscription.pending_messages[0]
                if accept is not None and accept(message) != "accepted":
                    return tuple(messages)
                subscription.pending_messages.pop(0)
                messages.append(message)
    return tuple(messages)


def clear_session_events(*, session: WebSessionInfo) -> int:
    """Release every event subscription owned by one session surface."""

    removed = 0
    with _event_lock():
        for subscription in tuple(_subscriptions().values()):
            if subscription.session_id != session.session_id:
                continue
            if subscription.surface_id != session.surface_id:
                continue
            _remove_subscription(subscription)
            removed += 1
    discard_request_budgets(
        webui_request_budget_store(),
        scope_key=_event_scope_key(session),
        session_id=session.session_id,
    )
    return removed


def discard_client_event_subscriptions(*, plugin_id: str, client_key: str) -> int:
    """Release every event subscription owned by one plugin client."""

    removed = 0
    with _event_lock():
        for subscription in tuple(_subscriptions().values()):
            if subscription.plugin_id != plugin_id or subscription.client_key != client_key:
                continue
            _remove_subscription(subscription)
            removed += 1
    discard_client_request_budgets(
        webui_request_budget_store(),
        scope_key=client_scope_key(plugin_id, client_key),
    )
    return removed


def event_subscription_count(*, plugin_id: str, client_key: str, name: str | None = None) -> int:
    """Return active subscription count for tests and diagnostics."""

    event_name = validate_event_name(name) if name is not None else None
    with _event_lock():
        return sum(
            1
            for subscription in _subscriptions().values()
            if subscription.plugin_id == plugin_id
            and subscription.client_key == client_key
            and (event_name is None or subscription.name == event_name)
        )


def debug_event_subscriptions(*, session: WebSessionInfo) -> list[dict[str, JSONValue]]:
    """Return event subscription summaries for the current document only."""

    with _event_lock():
        return [
            {
                "type": "event",
                "subscriptionId": subscription.subscription_id,
                "name": subscription.name,
                "refCount": subscription.ref_count,
                "pendingMessages": len(subscription.pending_messages),
                "connectionEpoch": subscription.connection_epoch,
            }
            for subscription in _subscriptions().values()
            if connection_identity_matches(subscription, session)
        ]


def debug_event_subscription_count(*, session: WebSessionInfo) -> int:
    """Return current-document event subscription count."""

    return len(debug_event_subscriptions(session=session))


def validate_event_name(name: str) -> str:
    value = str(name).strip()
    if value in _FRAMEWORK_EVENT_NAMES:
        return value
    if not _EVENT_NAME_RE.fullmatch(value):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI event name is invalid.")
    return value


def validate_plugin_event_name(name: str) -> str:
    value = validate_event_name(name)
    if value in _FRAMEWORK_EVENT_NAMES:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI event name is reserved.")
    return value


def validate_framework_event_name(name: str) -> str:
    value = str(name).strip()
    if value not in _FRAMEWORK_EVENT_NAMES:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI framework event name is invalid.")
    return value


def _subscribe_event(*, session: WebSessionInfo, request: WebUIEventRequest) -> WebUIResponse:
    if request.name is None:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI event name is required.")
    event_name = validate_event_name(request.name)
    document_id = _current_document_id(session)
    scope = _subscription_scope(session=session, document_id=document_id, name=event_name)
    with _event_lock():
        existing_id = _subscription_by_scope().get(scope)
        if existing_id is not None:
            existing = _subscriptions().get(existing_id)
            if existing is not None:
                _subscriptions()[existing_id] = replace(existing, ref_count=existing.ref_count + 1)
                return _event_success_response(
                    request=request,
                    session=session,
                    result={"subscriptionId": existing.subscription_id, "name": existing.name},
                )
            _subscription_by_scope().pop(scope, None)
        if _document_subscription_count(session=session) >= MAX_EVENT_SUBSCRIPTIONS_PER_DOCUMENT:
            raise WebUIProtocolError(WebUIErrorCode.RATE_LIMITED, "WebUI event subscription limit exceeded.")
        subscription = _EventSubscription(
            subscription_id=_subscription_id(),
            plugin_id=session.plugin_id,
            client_key=session.client_key,
            surface_id=session.surface_id,
            session_id=session.session_id,
            document_id=document_id,
            connection_epoch=session.connection_epoch,
            name=event_name,
        )
        _subscriptions()[subscription.subscription_id] = subscription
        _subscription_by_scope()[scope] = subscription.subscription_id
    return _event_success_response(
        request=request,
        session=session,
        result={"subscriptionId": subscription.subscription_id, "name": event_name},
    )


def _unsubscribe_event(*, session: WebSessionInfo, request: WebUIEventRequest) -> WebUIResponse:
    subscription_id = request.subscription_id
    if subscription_id is None:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI event subscription id is required.")
    with _event_lock():
        subscription = _subscriptions().get(subscription_id)
        if subscription is None or not document_identity_matches_request(
            subscription,
            session=session,
            request=request,
        ):
            raise WebUIProtocolError(WebUIErrorCode.SUBSCRIPTION_NOT_FOUND, "WebUI event subscription was not found.")
        if subscription.ref_count > 1:
            _subscriptions()[subscription.subscription_id] = replace(
                subscription,
                ref_count=subscription.ref_count - 1,
            )
            return _event_success_response(request=request, session=session, result={"unsubscribed": False})
        _remove_subscription(subscription)
    return _event_success_response(request=request, session=session, result={"unsubscribed": True})


def _queue_event_message(subscription: _EventSubscription, *, payload: JSONValue) -> None:
    subscription.pending_messages.append(_event_message(subscription, payload=payload))
    overflow = len(subscription.pending_messages) - _MAX_PENDING_EVENT_MESSAGES
    if overflow <= 0:
        return
    del subscription.pending_messages[:overflow]
    if subscription.pending_messages:
        subscription.pending_messages[0] = _message_with_dropped(subscription.pending_messages[0])


def _event_message(subscription: _EventSubscription, *, payload: JSONValue) -> HostMessage:
    return HostMessage(
        channel=CHANNEL_EVENT,
        kind="event.emit",
        session_id=subscription.session_id,
        document_id=subscription.document_id,
        payload={
            "subscriptionId": subscription.subscription_id,
            "name": subscription.name,
            "payload": payload,
            "dropped": False,
            "connectionEpoch": subscription.connection_epoch,
        },
    )


def _message_with_dropped(message: HostMessage) -> HostMessage:
    payload = message.payload
    if not isinstance(payload, dict):
        return message
    updated = dict(payload)
    updated["dropped"] = True
    return HostMessage(
        channel=message.channel,
        kind=message.kind,
        session_id=message.session_id,
        document_id=message.document_id,
        payload=updated,
    )


def _remove_subscription(subscription: _EventSubscription) -> None:
    _subscriptions().pop(subscription.subscription_id, None)
    _subscription_by_scope().pop(
        _subscription_scope(
            plugin_id=subscription.plugin_id,
            client_key=subscription.client_key,
            surface_id=subscription.surface_id,
            session_id=subscription.session_id,
            document_id=subscription.document_id,
            connection_epoch=subscription.connection_epoch,
            name=subscription.name,
        ),
        None,
    )


def _document_subscription_count(*, session: WebSessionInfo) -> int:
    return sum(1 for subscription in _subscriptions().values() if connection_identity_matches(subscription, session))


def _event_success_response(*, request: WebUIEventRequest, session: WebSessionInfo, result: JSONValue) -> WebUIResponse:
    return success_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="event",
        method=request.method,
        result=result,
    )


def _event_error_response(
    *,
    request: WebUIEventRequest,
    session: WebSessionInfo,
    code: WebUIErrorCode,
    message: str,
) -> WebUIResponse:
    return error_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="event",
        method=request.method,
        code=code,
        message=message,
    )


def _current_document_id(session: WebSessionInfo) -> str:
    if session.document_id is None:
        raise WebUIProtocolError(WebUIErrorCode.SESSION_CLOSED, "WebUI document is no longer active.")
    return session.document_id


def _event_scope_key(session: WebSessionInfo) -> str:
    return client_scope_key(session.plugin_id, session.client_key)


def _subscription_scope(
    *,
    session: WebSessionInfo | None = None,
    plugin_id: str | None = None,
    client_key: str | None = None,
    surface_id: str | None = None,
    session_id: str | None = None,
    document_id: str | None = None,
    connection_epoch: int | None = None,
    name: str,
) -> tuple[str, str, str, str, str, str, str]:
    if session is not None:
        return (
            session.plugin_id,
            session.client_key,
            session.surface_id,
            session.session_id,
            _current_document_id(session),
            str(session.connection_epoch),
            name,
        )
    assert plugin_id is not None
    assert client_key is not None
    assert surface_id is not None
    assert session_id is not None
    assert document_id is not None
    assert connection_epoch is not None
    return (plugin_id, client_key, surface_id, session_id, document_id, str(connection_epoch), name)


def _store() -> dict[str, object]:
    raw = get_or_create_owned_state(
        namespace=_WEBUI_EVENT_NAMESPACE,
        name=_WEBUI_EVENT_REGISTRY_NAME,
        state_kind="runtime.webui.events",
        state_abi=1,
        factory=_new_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError("WebUI event dispatch shared slot is not a dict.")


def _new_store() -> object:
    return {"subscriptions": {}, "subscription_by_scope": {}, "lock": RLock()}


def _event_lock() -> _LockLike:
    lock = _store().setdefault("lock", RLock())
    if hasattr(lock, "__enter__") and hasattr(lock, "__exit__"):
        return cast(_LockLike, lock)
    raise RuntimeError("WebUI event dispatch lock is not a context manager.")


def _subscriptions() -> dict[str, _EventSubscription]:
    subscriptions = _store().setdefault("subscriptions", {})
    if isinstance(subscriptions, dict):
        return cast(dict[str, _EventSubscription], subscriptions)
    raise RuntimeError("WebUI event subscription store is not a dict.")


def _subscription_by_scope() -> dict[tuple[str, str, str, str, str, str, str], str]:
    index = _store().setdefault("subscription_by_scope", {})
    if isinstance(index, dict):
        return cast(dict[tuple[str, str, str, str, str, str, str], str], index)
    raise RuntimeError("WebUI event subscription index is not a dict.")


def _subscription_id() -> str:
    return f"evt_{uuid.uuid4().hex}"


__all__ = [
    "clear_session_events",
    "discard_client_event_subscriptions",
    "debug_event_subscription_count",
    "emit_webui_event",
    "emit_webui_event_to_session",
    "event_subscription_count",
    "framework_event_message_for_session",
    "flush_event_messages",
    "handle_event_request",
    "MAX_EVENT_SUBSCRIPTIONS_PER_DOCUMENT",
    "WEBUI_EXTERNAL_FILES_IMPORT_EVENT",
    "WEBUI_RESOURCE_COMPLETED_EVENT",
    "validate_event_name",
    "validate_framework_event_name",
    "validate_plugin_event_name",
]
