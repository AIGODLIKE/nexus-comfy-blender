"""Cross-scheduler registry for live WebUI state ledgers."""

from __future__ import annotations

from threading import RLock
from typing import Protocol
from weakref import WeakSet

from ..host_message import HostMessage
from .types import BuiltinStateSubscriptionTarget, StateCleanupReason


class ActiveStateScheduler(Protocol):
    """Scheduler operations needed by process-wide state helpers."""

    def clear_client(
        self,
        *,
        plugin_id: str,
        client_key: str,
        reason: StateCleanupReason,
    ) -> tuple[HostMessage, ...]: ...

    def invalidate_state(self, *, plugin_id: str, client_key: str, key: str) -> int: ...

    def invalidate_state_key(self, *, key: str) -> int: ...

    def has_builtin_state_subscriptions(self, *, keys: tuple[str, ...]) -> bool: ...

    def builtin_state_subscription_targets(
        self,
        *,
        keys: tuple[str, ...],
    ) -> tuple[BuiltinStateSubscriptionTarget, ...]: ...


_ACTIVE_STATE_SCHEDULERS: WeakSet[ActiveStateScheduler] = WeakSet()
_ACTIVE_STATE_SCHEDULERS_LOCK = RLock()


def register_active_state_scheduler(scheduler: ActiveStateScheduler) -> None:
    """Track one live scheduler for process-wide invalidation helpers."""

    with _ACTIVE_STATE_SCHEDULERS_LOCK:
        _ACTIVE_STATE_SCHEDULERS.add(scheduler)


def _active_state_schedulers() -> tuple[ActiveStateScheduler, ...]:
    with _ACTIVE_STATE_SCHEDULERS_LOCK:
        return tuple(_ACTIVE_STATE_SCHEDULERS)


def discard_client_state_subscriptions(*, plugin_id: str, client_key: str) -> int:
    """Discard state subscriptions owned by one plugin client across live pumps."""

    return sum(
        len(scheduler.clear_client(plugin_id=plugin_id, client_key=client_key, reason="session_closed"))
        for scheduler in _active_state_schedulers()
    )


def invalidate_state_subscriptions(*, plugin_id: str, client_key: str, key: str) -> int:
    """Mark matching subscriptions dirty across live pumps."""

    return sum(
        scheduler.invalidate_state(plugin_id=plugin_id, client_key=client_key, key=key)
        for scheduler in _active_state_schedulers()
    )


def invalidate_builtin_state_subscriptions(*, key: str) -> int:
    """Mark builtin state subscriptions dirty across live pumps."""

    return sum(scheduler.invalidate_state_key(key=key) for scheduler in _active_state_schedulers())


def has_builtin_state_subscriptions(*, keys: tuple[str, ...]) -> bool:
    """Return whether any live scheduler has subscriptions for builtin keys."""

    return any(scheduler.has_builtin_state_subscriptions(keys=keys) for scheduler in _active_state_schedulers())


def builtin_state_subscription_targets(*, keys: tuple[str, ...]) -> tuple[BuiltinStateSubscriptionTarget, ...]:
    """Return readonly builtin subscription targets across live pumps."""

    targets: list[BuiltinStateSubscriptionTarget] = []
    for scheduler in _active_state_schedulers():
        targets.extend(scheduler.builtin_state_subscription_targets(keys=keys))
    return tuple(targets)


__all__ = [
    "ActiveStateScheduler",
    "builtin_state_subscription_targets",
    "discard_client_state_subscriptions",
    "has_builtin_state_subscriptions",
    "invalidate_builtin_state_subscriptions",
    "invalidate_state_subscriptions",
    "register_active_state_scheduler",
]
