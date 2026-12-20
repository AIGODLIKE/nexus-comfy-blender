"""Subscription ledger and snapshot scheduling for WebUI state requests."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from threading import RLock

from ...._typing import override
from ....cef.page_data import PageDataWrite
from ....contracts.client_context import client_scope_key
from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ..budget import (
    discard_client_request_budgets,
    discard_request_budgets,
    release_request,
    reserve_request,
    webui_request_budget_store,
)
from ..host_message import CHANNEL_LIFECYCLE, HostMessage
from ..protocol import WebUIResponse, WebUIStateRequest, success_response
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from ..session_identity import document_identity_matches_request, session_can_receive_messages
from .guard import StateGuardLedger, ValidatedStateGuard
from .payload import snapshot_or_error_message, state_get_response, subscription_with_snapshot_guard
from .registry import canonicalize_state_query, describe_state
from .scheduler_flush import STATE_PUSH_MIN_INTERVAL_SECONDS, WebUIStateSchedulerFlushMixin
from .scheduler_registry import register_active_state_scheduler
from .scheduler_support import (
    builtin_subscription_targets,
    discard_pending_lifecycle_messages,
    has_builtin_subscription,
    lifecycle_message_targets_session_surface,
    pop_pending_lifecycle_messages,
    queue_lifecycle_messages,
    remove_subscription,
    require_document_id,
    require_state_key,
    state_error_from_initial_messages,
    state_error_response,
    state_error_response_from_tuple,
    state_scope_key,
    subscribe_response,
    subscription_scope_for_query,
)
from .types import BuiltinStateSubscriptionTarget, StateCleanupReason, StateReconcileRequest, StateSubscription

_MAX_PENDING_LIFECYCLE_MESSAGES = 128


class WebUIStateScheduler(WebUIStateSchedulerFlushMixin):
    """Own state subscriptions and produce host_message snapshots."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._lock = RLock()
        self._subscriptions: dict[str, StateSubscription] = {}
        self._subscription_by_scope: dict[tuple[str, str, str, str, str, str, str], str] = {}
        self._dirty_subscription_ids: set[str] = set()
        self._forced_reconcile_subscription_ids: set[str] = set()
        self._last_state_push_times: dict[str, float] = {}
        self._pending_lifecycle_messages: list[HostMessage] = []
        self._state_guards = StateGuardLedger()
        self._clock = time.monotonic if clock is None else clock
        self._active_transform_owner: Callable[[StateSubscription], bool] | None = None
        register_active_state_scheduler(self)

    def handle_request(
        self,
        *,
        session: WebSessionInfo,
        request: WebUIStateRequest,
        origin: str,
    ) -> tuple[WebUIResponse, tuple[HostMessage, ...]]:
        """Dispatch one state request and return the response plus pushed messages."""
        with self._lock:
            return self._handle_request_locked(session=session, request=request, origin=origin)

    def _handle_request_locked(
        self,
        *,
        session: WebSessionInfo,
        request: WebUIStateRequest,
        origin: str,
    ) -> tuple[WebUIResponse, tuple[HostMessage, ...]]:
        try:
            document_id = require_document_id(session)
        except WebUIProtocolError as exc:
            return (
                state_error_response(request=request, session=session, code=exc.code, message=exc.message),
                (),
            )
        budget_error = reserve_request(
            webui_request_budget_store(),
            scope_key=state_scope_key(session),
            session_id=session.session_id,
            document_id=document_id,
        )
        if budget_error is not None:
            return (
                state_error_response(
                    request=request,
                    session=session,
                    code=budget_error,
                    message="WebUI request budget exceeded.",
                ),
                (),
            )
        try:
            try:
                if request.method == "state.get":
                    return self._handle_get(session=session, request=request, origin=origin), ()
                if request.method == "state.subscribe":
                    return self._handle_subscribe(session=session, request=request, origin=origin)
                if request.method == "state.unsubscribe":
                    return self._handle_unsubscribe(session=session, request=request), ()
                if request.method == "state.describe":
                    return self._handle_describe(session=session, request=request), ()
            except WebUIProtocolError as exc:
                return (
                    state_error_response(
                        request=request,
                        session=session,
                        code=exc.code,
                        message=exc.message,
                    ),
                    (),
                )
            return (
                state_error_response(
                    request=request,
                    session=session,
                    code=WebUIErrorCode.INVALID_MESSAGE,
                    message="Unsupported WebUI state method.",
                ),
                (),
            )
        finally:
            release_request(
                webui_request_budget_store(),
                scope_key=state_scope_key(session),
                session_id=session.session_id,
                document_id=document_id,
            )

    def clear_session(
        self,
        *,
        session: WebSessionInfo,
        reason: StateCleanupReason,
        queue_messages: bool = False,
        emit_lifecycle: bool = True,
    ) -> tuple[HostMessage, ...]:
        """Release all subscriptions owned by one session/document/surface."""
        with self._lock:
            return self._clear_session_locked(
                session=session,
                reason=reason,
                queue_messages=queue_messages,
                emit_lifecycle=emit_lifecycle,
            )

    def _clear_session_locked(
        self,
        *,
        session: WebSessionInfo,
        reason: StateCleanupReason,
        queue_messages: bool,
        emit_lifecycle: bool,
    ) -> tuple[HostMessage, ...]:
        self._discard_pending_lifecycle_messages(session=session)
        removed: list[StateSubscription] = []
        for subscription in tuple(self._subscriptions.values()):
            if subscription.session_id != session.session_id:
                continue
            if subscription.surface_id != session.surface_id:
                continue
            self._remove_subscription(subscription)
            removed.append(subscription)
        self._state_guards.discard_session(session)
        discard_request_budgets(
            webui_request_budget_store(),
            scope_key=state_scope_key(session),
            session_id=session.session_id,
        )
        if not emit_lifecycle or session.document_id is None:
            return ()
        if not removed and reason != "disconnected":
            return ()
        messages = (
            HostMessage(
                channel=CHANNEL_LIFECYCLE,
                kind=reason,
                session_id=session.session_id,
                document_id=session.document_id,
                payload={
                    "surfaceId": session.surface_id,
                    "subscriptions": len(removed),
                    "connectionEpoch": session.connection_epoch,
                },
            ),
        )
        if queue_messages:
            self._queue_lifecycle_messages(messages)
        return messages

    def clear_client(
        self,
        *,
        plugin_id: str,
        client_key: str,
        reason: StateCleanupReason,
    ) -> tuple[HostMessage, ...]:
        """Release every subscription owned by one plugin client."""
        with self._lock:
            return self._clear_client_locked(plugin_id=plugin_id, client_key=client_key, reason=reason)

    def _clear_client_locked(
        self,
        *,
        plugin_id: str,
        client_key: str,
        reason: StateCleanupReason,
    ) -> tuple[HostMessage, ...]:
        messages: list[HostMessage] = []
        for subscription in tuple(self._subscriptions.values()):
            if subscription.plugin_id != plugin_id or subscription.client_key != client_key:
                continue
            self._remove_subscription(subscription)
            messages.append(
                HostMessage(
                    channel=CHANNEL_LIFECYCLE,
                    kind=reason,
                    session_id=subscription.session_id,
                    document_id=subscription.document_id,
                    payload={
                        "surfaceId": subscription.surface_id,
                        "subscriptions": 1,
                        "connectionEpoch": subscription.connection_epoch,
                    },
                )
            )
        self._state_guards.discard_client(plugin_id=plugin_id, client_key=client_key)
        discard_client_request_budgets(
            webui_request_budget_store(),
            scope_key=client_scope_key(plugin_id, client_key),
        )
        self._queue_lifecycle_messages(tuple(messages))
        return tuple(messages)

    def _handle_get(
        self,
        *,
        session: WebSessionInfo,
        request: WebUIStateRequest,
        origin: str,
    ) -> WebUIResponse:
        key = require_state_key(request)
        issue_state_ref = self._state_ref_issuer(session=session, state_key=key)
        return state_get_response(
            key=key,
            request=request,
            session=session,
            origin=origin,
            issue_state_ref=issue_state_ref,
        )

    def validate_action_state_guard(
        self,
        *,
        session: WebSessionInfo,
        payload: JSONValue,
        allowed_state_keys: tuple[str, ...],
    ) -> ValidatedStateGuard:
        """Validate the state snapshot guard carried by one dangerous action."""
        with self._lock:
            return self._state_guards.validate(
                session=session,
                payload=payload,
                allowed_state_keys=allowed_state_keys,
                subscriptions=self._subscriptions,
            )

    def _handle_subscribe(
        self,
        *,
        session: WebSessionInfo,
        request: WebUIStateRequest,
        origin: str,
    ) -> tuple[WebUIResponse, tuple[HostMessage, ...]]:
        document_id = require_document_id(session)
        key = require_state_key(request)
        canonical = canonicalize_state_query(
            key,
            request.query,
            plugin_id=session.plugin_id,
            client_key=session.client_key,
        )
        scope = subscription_scope_for_query(
            session=session,
            document_id=document_id,
            canonical_key=canonical.canonical_key,
        )
        existing_id = self._subscription_by_scope.get(scope)
        subscription = self._subscriptions.get(existing_id) if existing_id is not None else None
        if subscription is None:
            # Expose the pending registration to teardown without claiming a reference yet.
            subscription = StateSubscription(
                subscription_id=_subscription_id(),
                plugin_id=session.plugin_id,
                client_key=session.client_key,
                surface_id=session.surface_id,
                session_id=session.session_id,
                document_id=document_id,
                connection_epoch=session.connection_epoch,
                window_key=session.window_key,
                origin=origin,
                state_key=canonical.key,
                canonical_key=canonical.canonical_key,
                query=canonical.query,
                snapshot_revision=1,
                ref_count=0,
                allow_missing_result=False,
            )
            self._subscriptions[subscription.subscription_id] = subscription
            self._subscription_by_scope[scope] = subscription.subscription_id
        initial_messages = self._initial_snapshot_messages_or_dirty(subscription=subscription, session=session)
        initial_error = state_error_from_initial_messages(initial_messages)
        if initial_error is not None:
            return state_error_response_from_tuple(request=request, session=session, error=initial_error), ()
        return subscribe_response(
            request=request,
            session=session,
            subscription_id=subscription.subscription_id,
            canonical_key=subscription.canonical_key,
        ), initial_messages

    def _initial_snapshot_messages_or_dirty(
        self,
        *,
        subscription: StateSubscription,
        session: WebSessionInfo,
    ) -> tuple[HostMessage, ...]:
        subscription_id = subscription.subscription_id
        subscribed = replace(subscription, ref_count=subscription.ref_count + 1)
        if not session_can_receive_messages(session):
            self._subscriptions[subscription_id] = subscribed
            self._dirty_subscription_ids.add(subscription_id)
            return ()
        message = snapshot_or_error_message(
            subscription,
            is_current=lambda: self._subscription_is_current(subscription, session),
        )
        if message is None:
            raise WebUIProtocolError(WebUIErrorCode.SUBSCRIPTION_NOT_FOUND, "WebUI subscription is no longer current.")
        is_new = subscription.ref_count == 0
        if message.kind == "state.error":
            if is_new:
                self._remove_subscription(subscription)
        else:
            self._subscriptions[subscription_id] = subscription_with_snapshot_guard(
                subscribed,
                message,
                update_fingerprint=is_new,
            )
        return (message,)

    def _handle_unsubscribe(self, *, session: WebSessionInfo, request: WebUIStateRequest) -> WebUIResponse:
        subscription_id = request.subscription_id
        if subscription_id is None:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI subscription id is required.")
        subscription = self._subscriptions.get(subscription_id)
        if subscription is None or not document_identity_matches_request(
            subscription,
            session=session,
            request=request,
        ):
            raise WebUIProtocolError(WebUIErrorCode.SUBSCRIPTION_NOT_FOUND, "WebUI subscription was not found.")
        if subscription.ref_count > 1:
            self._subscriptions[subscription.subscription_id] = replace(
                subscription,
                ref_count=subscription.ref_count - 1,
            )
            return success_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="state",
                method=request.method,
                result={"unsubscribed": False},
            )
        self._remove_subscription(subscription)
        return success_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=request.document_id,
            channel="state",
            method=request.method,
            result={"unsubscribed": True},
        )

    def _handle_describe(self, *, session: WebSessionInfo, request: WebUIStateRequest) -> WebUIResponse:
        result = describe_state(
            request.key,
            plugin_id=session.plugin_id,
            client_key=session.client_key,
        )
        return success_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=request.document_id,
            channel="state",
            method=request.method,
            result=result,
        )

    @override
    def _remove_subscription(self, subscription: StateSubscription) -> None:
        remove_subscription(
            subscriptions=self._subscriptions,
            dirty_subscription_ids=self._dirty_subscription_ids,
            subscription_by_scope=self._subscription_by_scope,
            subscription=subscription,
        )
        self._forced_reconcile_subscription_ids.discard(subscription.subscription_id)
        self._last_state_push_times.pop(subscription.subscription_id, None)

    def _state_ref_issuer(
        self,
        *,
        session: WebSessionInfo,
        state_key: str,
    ) -> Callable[[str, dict[str, JSONValue], frozenset[str]], str] | None:
        if not state_key.startswith("blender."):
            return None

        def _issue_state_ref(
            canonical_key: str,
            query: dict[str, JSONValue],
            member_ids: frozenset[str],
        ) -> str:
            return self._state_guards.issue_state_ref(
                session=session,
                state_key=state_key,
                canonical_key=canonical_key,
                query=query,
                member_ids=member_ids,
            )

        return _issue_state_ref

    def has_builtin_state_subscriptions(self, *, keys: tuple[str, ...]) -> bool:
        """Return whether this scheduler has subscriptions for builtin keys."""

        with self._lock:
            return has_builtin_subscription(subscriptions=self._subscriptions, keys=keys)

    def builtin_state_subscription_targets(
        self, *, keys: tuple[str, ...]
    ) -> tuple[BuiltinStateSubscriptionTarget, ...]:
        """Return readonly builtin subscription targets for this scheduler."""

        with self._lock:
            return builtin_subscription_targets(subscriptions=self._subscriptions, keys=keys)

    @override
    def _pop_pending_lifecycle_messages(self, *, session: WebSessionInfo) -> tuple[HostMessage, ...]:
        matched, remaining = pop_pending_lifecycle_messages(self._pending_lifecycle_messages, session=session)
        self._pending_lifecycle_messages = remaining
        return matched

    @override
    def _send_pending_lifecycle_messages(
        self, session: WebSessionInfo, accept: Callable[[HostMessage], PageDataWrite]
    ) -> tuple[tuple[HostMessage, ...], bool]:
        sent: list[HostMessage] = []
        for message in tuple(self._pending_lifecycle_messages):
            if not lifecycle_message_targets_session_surface(message, session=session):
                continue
            if message.document_id != session.document_id:
                self._pending_lifecycle_messages.remove(message)
                continue
            if accept(message) != "accepted":
                return tuple(sent), True
            self._pending_lifecycle_messages.remove(message)
            sent.append(message)
        return tuple(sent), False

    def _queue_lifecycle_messages(self, messages: tuple[HostMessage, ...]) -> None:
        queue_lifecycle_messages(
            self._pending_lifecycle_messages,
            messages,
            max_messages=_MAX_PENDING_LIFECYCLE_MESSAGES,
        )

    def _discard_pending_lifecycle_messages(self, *, session: WebSessionInfo) -> None:
        self._pending_lifecycle_messages = discard_pending_lifecycle_messages(
            self._pending_lifecycle_messages,
            session=session,
        )


def _subscription_id() -> str:
    return f"sub_{uuid.uuid4().hex}"


__all__ = [
    "STATE_PUSH_MIN_INTERVAL_SECONDS",
    "StateCleanupReason",
    "StateReconcileRequest",
    "StateSubscription",
    "WebUIStateScheduler",
]
