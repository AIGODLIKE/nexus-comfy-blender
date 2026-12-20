"""Shared value types for WebUI state providers and subscriptions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ....contracts.client_context import WebClientContextLike
from ....contracts.json import JSONValue
from ....public import WebStateHandler, WebStateQuery, WebStateSensitivity, WebStateShape

StateProviderScope = Literal["builtin", "client"]
StateCleanupReason = Literal["stale", "disconnected", "session_closed"]


def _empty_string_frozenset() -> frozenset[str]:
    return frozenset()


@dataclass(frozen=True, slots=True)
class CanonicalStateQuery:
    """Host-canonicalized state query."""

    key: str
    query: dict[str, JSONValue]
    canonical_key: str
    provider: RegisteredState
    state_query: WebStateQuery


@dataclass(frozen=True, slots=True)
class StateSnapshotResult:
    """One provider result wrapped with the host-assigned revision."""

    canonical_key: str
    snapshot: dict[str, JSONValue]


@dataclass(frozen=True, slots=True)
class RegisteredState:
    """One registered state provider."""

    scope: StateProviderScope
    client_context: WebClientContextLike | None
    key: str
    handler: WebStateHandler
    shape: WebStateShape
    fields: dict[str, dict[str, JSONValue]]
    default_fields: tuple[str, ...]
    filterable: tuple[str, ...]
    sortable: tuple[str, ...]
    default_limit: int | None
    max_limit: int | None
    query_keys: tuple[str, ...]
    required_query_any: tuple[str, ...]
    max_query_list_lengths: dict[str, int]
    permissions: tuple[str, ...]
    sensitivity: WebStateSensitivity


@dataclass(frozen=True, slots=True)
class StateSubscription:
    """One active host-side state subscription."""

    subscription_id: str
    plugin_id: str
    client_key: str
    surface_id: str
    session_id: str
    document_id: str
    connection_epoch: int
    window_key: str | None
    origin: str
    state_key: str
    canonical_key: str
    query: dict[str, JSONValue]
    snapshot_revision: int
    ref_count: int
    allow_missing_result: bool
    guard_member_ids: frozenset[str] = field(default_factory=_empty_string_frozenset)
    # Stable fingerprint of the last pushed projection (revision excluded).
    # None until the first snapshot goes out; gates revision advancement so
    # content-neutral invalidations neither push nor bump the revision.
    last_pushed_fingerprint: str | None = None


@dataclass(frozen=True, slots=True)
class BuiltinStateSubscriptionTarget:
    """Readonly view of one builtin state subscription."""

    plugin_id: str
    client_key: str
    window_key: str | None
    session_id: str
    surface_id: str
    state_key: str
    canonical_key: str
    query: dict[str, JSONValue]
    fields: tuple[str, ...]
    connection_epoch: int


@dataclass(frozen=True, slots=True)
class StateReconcileRequest:
    """Internal request to push an authoritative state snapshot after local prediction."""

    plugin_id: str
    client_key: str
    surface_id: str
    session_id: str
    document_id: str
    connection_epoch: int
    state_keys: tuple[str, ...]


__all__ = [
    "BuiltinStateSubscriptionTarget",
    "CanonicalStateQuery",
    "RegisteredState",
    "StateSnapshotResult",
    "StateCleanupReason",
    "StateReconcileRequest",
    "StateSubscription",
    "StateProviderScope",
]
