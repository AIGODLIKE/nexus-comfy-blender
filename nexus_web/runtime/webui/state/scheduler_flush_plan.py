"""Dirty-subscription flush planning for the WebUI state scheduler."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from ..host_message import HostMessage
from .payload import (
    snapshot_content_fingerprint,
    snapshot_or_error_message,
    subscription_with_snapshot_guard,
)
from .types import StateSubscription


@dataclass(frozen=True, slots=True)
class DirtySubscriptionFlush:
    """Push decision for one dirty subscription."""

    message: HostMessage | None
    updated: StateSubscription | None
    remove: bool


def plan_dirty_subscription_flush(
    subscription: StateSubscription,
    *,
    is_current: Callable[[], bool],
    force_reconcile: bool = False,
) -> DirtySubscriptionFlush | None:
    """Decide whether one dirty subscription pushes, skips, or dies.

    The outward revision advances at push time, not invalidate time: a
    never-pushed subscription keeps its initial revision for the first push,
    a pushed one gets a candidate bump that is kept only when the projection
    content actually changed. Content-neutral invalidations neither push nor
    advance the revision, so subscription guards keep matching the snapshot
    pages already hold.
    """

    candidate = subscription
    if subscription.last_pushed_fingerprint is not None:
        candidate = replace(subscription, snapshot_revision=subscription.snapshot_revision + 1)
    message = snapshot_or_error_message(candidate, is_current=is_current)
    if message is None:
        return None
    if message.kind == "state.error":
        return DirtySubscriptionFlush(message=message, updated=None, remove=True)
    unchanged = (
        subscription.last_pushed_fingerprint is not None
        and snapshot_content_fingerprint(message) == subscription.last_pushed_fingerprint
    )
    if unchanged and not force_reconcile:
        return DirtySubscriptionFlush(message=None, updated=None, remove=False)
    if unchanged:
        message = snapshot_or_error_message(subscription, is_current=is_current)
        if message is None:
            return None
        if message.kind == "state.error":
            return DirtySubscriptionFlush(message=message, updated=None, remove=True)
        message = _force_reconcile_message(message)
        return DirtySubscriptionFlush(
            message=message,
            updated=subscription_with_snapshot_guard(subscription, message),
            remove=False,
        )
    if force_reconcile:
        message = _force_reconcile_message(message)
    return DirtySubscriptionFlush(
        message=message,
        updated=subscription_with_snapshot_guard(candidate, message),
        remove=False,
    )


def _force_reconcile_message(message: HostMessage) -> HostMessage:
    payload = message.payload
    if not isinstance(payload, dict):
        return message
    forced_payload = dict(payload)
    forced_payload["forceReconcile"] = True
    return replace(message, payload=forced_payload)


__all__ = [
    "DirtySubscriptionFlush",
    "plan_dirty_subscription_flush",
]
