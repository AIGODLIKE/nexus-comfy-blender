"""Dirty-subscription flush helpers for the WebUI state scheduler."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from threading import RLock

from ....cef.page_data import PageDataWrite
from ....contracts.session import WebSessionInfo
from ..host_message import HostMessage
from ..session_identity import connection_identity_matches, session_can_receive_messages
from .guard import StateGuardLedger
from .scheduler_flush_plan import plan_dirty_subscription_flush
from .types import StateReconcileRequest, StateSubscription

STATE_PUSH_MIN_INTERVAL_SECONDS = 1.0 / 60.0
_ECHO_DELAYED_STATE_KEYS = frozenset({"blender.activeObject", "blender.object"})


class WebUIStateSchedulerFlushMixin:
    """Flush, invalidation, and forced-reconcile behavior for state subscriptions."""

    _lock: RLock
    _subscriptions: dict[str, StateSubscription]
    _dirty_subscription_ids: set[str]
    _forced_reconcile_subscription_ids: set[str]
    _last_state_push_times: dict[str, float]
    _state_guards: StateGuardLedger
    _clock: Callable[[], float]
    _active_transform_owner: Callable[[StateSubscription], bool] | None

    def _pop_pending_lifecycle_messages(self, *, session: WebSessionInfo) -> tuple[HostMessage, ...]:
        raise NotImplementedError

    def _send_pending_lifecycle_messages(
        self, session: WebSessionInfo, accept: Callable[[HostMessage], PageDataWrite]
    ) -> tuple[tuple[HostMessage, ...], bool]:
        raise NotImplementedError

    def _remove_subscription(self, subscription: StateSubscription) -> None:
        raise NotImplementedError

    def set_active_transform_owner_predicate(
        self,
        predicate: Callable[[StateSubscription], bool] | None,
    ) -> None:
        """Install the internal predicate used to delay owner echo snapshots."""

        with self._lock:
            self._active_transform_owner = predicate

    def flush_session(
        self, *, session: WebSessionInfo, accept: Callable[[HostMessage], PageDataWrite] | None = None
    ) -> tuple[HostMessage, ...]:
        """Push dirty snapshots for one visible session."""
        with self._lock:
            return self._flush_session_locked(session=session, accept=accept)

    def _flush_session_locked(
        self, *, session: WebSessionInfo, accept: Callable[[HostMessage], PageDataWrite] | None = None
    ) -> tuple[HostMessage, ...]:
        if accept is None:
            messages = list(self._pop_pending_lifecycle_messages(session=session))
        else:
            sent, blocked = self._send_pending_lifecycle_messages(session, accept)
            messages = list(sent)
            if blocked:
                return tuple(messages)
        if not session_can_receive_messages(session):
            return tuple(messages)
        now = self._clock()
        for subscription_id in tuple(sorted(self._dirty_subscription_ids)):
            if subscription_id not in self._dirty_subscription_ids:
                continue
            subscription = self._subscriptions.get(subscription_id)
            if subscription is None:
                self._dirty_subscription_ids.discard(subscription_id)
                self._forced_reconcile_subscription_ids.discard(subscription_id)
                continue
            if subscription.ref_count == 0 or not connection_identity_matches(subscription, session):
                continue
            force_reconcile = subscription_id in self._forced_reconcile_subscription_ids
            if not force_reconcile and (
                self._echo_delayed(subscription) or self._state_push_delay(subscription, now=now) > 0.0
            ):
                continue
            if not self._subscription_is_current(subscription, session):
                continue
            message, blocked = self._flush_dirty_subscription(
                subscription, session=session, now=now, force_reconcile=force_reconcile, accept=accept
            )
            if message is not None:
                messages.append(message)
            if blocked:
                break
        return tuple(messages)

    def _subscription_is_current(self, subscription: StateSubscription, session: WebSessionInfo) -> bool:
        return self._subscriptions.get(subscription.subscription_id) is subscription and connection_identity_matches(
            subscription, session
        )

    def _flush_dirty_subscription(
        self,
        subscription: StateSubscription,
        *,
        session: WebSessionInfo,
        now: float,
        force_reconcile: bool,
        accept: Callable[[HostMessage], PageDataWrite] | None,
    ) -> tuple[HostMessage | None, bool]:
        def is_current() -> bool:
            return self._subscription_is_current(subscription, session)

        subscription_id = subscription.subscription_id
        # Consume this pass before calling out, so new invalidations survive it.
        self._dirty_subscription_ids.discard(subscription_id)
        self._forced_reconcile_subscription_ids.discard(subscription_id)
        message = None
        committed = False
        try:
            decision = plan_dirty_subscription_flush(
                subscription, is_current=is_current, force_reconcile=force_reconcile
            )
            if decision is None:
                return None, False
            if decision.message is not None:
                message = _accept_snapshot(decision.message, subscription, force_reconcile, accept)
                if message is None:
                    return None, True
            if not is_current():
                if message is not None and decision.updated is not None:
                    self._record_accepted_revision(decision.updated)
                return message, False
            if message is not None:
                self._last_state_push_times[subscription_id] = now
            if decision.remove:
                self._remove_subscription(subscription)
            elif decision.updated is not None:
                self._subscriptions[subscription_id] = decision.updated
            committed = True
            return message, False
        finally:
            if not committed and subscription_id in self._subscriptions:
                self._dirty_subscription_ids.add(subscription_id)
                if force_reconcile or message is not None:
                    self._forced_reconcile_subscription_ids.add(subscription_id)

    def _record_accepted_revision(self, published: StateSubscription) -> None:
        current = self._subscriptions.get(published.subscription_id)
        if current is not None and current.snapshot_revision < published.snapshot_revision:
            # The page has accepted this revision. Preserve the current
            # reference count so the next reconciliation can follow it.
            self._subscriptions[published.subscription_id] = replace(published, ref_count=current.ref_count)

    def next_state_flush_delay(self) -> float | None:
        """Return seconds until the next dirty subscription can push."""

        with self._lock:
            now = self._clock()
            delays: list[float] = []
            for subscription_id in tuple(self._dirty_subscription_ids):
                subscription = self._subscriptions.get(subscription_id)
                if subscription is None or subscription.ref_count == 0:
                    continue
                if subscription_id in self._forced_reconcile_subscription_ids:
                    return 0.0
                if self._echo_delayed(subscription):
                    continue
                delay = self._state_push_delay(subscription, now=now)
                if delay <= 0.0:
                    return 0.0
                delays.append(delay)
            if not delays:
                return None
            return min(delays)

    def invalidate_state(self, *, plugin_id: str, client_key: str, key: str) -> int:
        """Mark matching subscriptions dirty and merge repeated invalidations."""
        with self._lock:
            return self._invalidate_state_locked(plugin_id=plugin_id, client_key=client_key, key=key)

    def _invalidate_state_locked(self, *, plugin_id: str, client_key: str, key: str) -> int:
        removed_or_dirty = 0
        for subscription in tuple(self._subscriptions.values()):
            if subscription.plugin_id != plugin_id or subscription.client_key != client_key:
                continue
            if subscription.state_key != key:
                continue
            self._dirty_subscription_ids.add(subscription.subscription_id)
            removed_or_dirty += 1
        self._state_guards.bump_revisions(key=key, plugin_id=plugin_id, client_key=client_key)
        return removed_or_dirty

    def invalidate_state_key(self, *, key: str) -> int:
        """Mark all subscriptions for one state key dirty."""
        with self._lock:
            return self._invalidate_state_key_locked(key=key)

    def _invalidate_state_key_locked(self, *, key: str) -> int:
        removed_or_dirty = 0
        for subscription in tuple(self._subscriptions.values()):
            if subscription.state_key != key:
                continue
            self._dirty_subscription_ids.add(subscription.subscription_id)
            removed_or_dirty += 1
        self._state_guards.bump_revisions(key=key)
        return removed_or_dirty

    def queue_forced_reconcile(self, request: StateReconcileRequest) -> int:
        """Mark matching subscriptions for an authoritative reconcile snapshot."""

        with self._lock:
            queued = 0
            state_keys = frozenset(request.state_keys)
            for subscription in tuple(self._subscriptions.values()):
                if subscription.state_key not in state_keys:
                    continue
                if not connection_identity_matches(subscription, request):
                    continue
                self._dirty_subscription_ids.add(subscription.subscription_id)
                self._forced_reconcile_subscription_ids.add(subscription.subscription_id)
                queued += 1
            return queued

    def _echo_delayed(self, subscription: StateSubscription) -> bool:
        if subscription.state_key not in _ECHO_DELAYED_STATE_KEYS:
            return False
        if self._active_transform_owner is None:
            return False
        return self._active_transform_owner(subscription)

    def _state_push_delay(self, subscription: StateSubscription, *, now: float) -> float:
        last_push = self._last_state_push_times.get(subscription.subscription_id)
        if last_push is None:
            return 0.0
        return max(0.0, STATE_PUSH_MIN_INTERVAL_SECONDS - (now - last_push))


__all__ = [
    "STATE_PUSH_MIN_INTERVAL_SECONDS",
    "WebUIStateSchedulerFlushMixin",
]


def _accept_snapshot(
    message: HostMessage,
    subscription: StateSubscription,
    force: bool,
    accept: Callable[[HostMessage], PageDataWrite] | None,
) -> HostMessage | None:
    if not force and subscription.last_pushed_fingerprint is not None and message.kind == "state.snapshot":
        message = replace(message, coalesce_key=subscription.subscription_id)
    return message if accept is None or accept(message) == "accepted" else None
