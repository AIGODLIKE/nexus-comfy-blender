"""Process-level conditional leases for public Web plugin clients."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Literal, TypeGuard, cast

from ..contracts.client_context import client_scope_key, normalize_token
from ..contracts.provider import PROVIDER_REGISTRY_KEY, PROVIDER_REGISTRY_MARKER, PROVIDER_REGISTRY_SCHEMA
from ..contracts.thread_affinity import assert_main_thread
from ..identity.resolution import current_owner_id
from .store import process_control_table

ClientLeaseState = Literal["claiming", "active", "disposing", "dispose_failed"]

_LEASES_KEY = "client_leases_v1"
_LEASE_MARKER = "nexus_web.client_lease"


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _matches_scope_identity(scope_key: object, plugin_id: object, client_key: object) -> bool:
    if not isinstance(scope_key, str) or not isinstance(plugin_id, str) or not isinstance(client_key, str):
        return False
    try:
        return (
            plugin_id == normalize_token(plugin_id, label="plugin_id")
            and client_key == normalize_token(client_key, label="client_key")
            and scope_key == client_scope_key(plugin_id, client_key)
        )
    except RuntimeError:
        return False


@dataclass(frozen=True, slots=True)
class ClientLeaseSnapshot:
    scope_key: str
    plugin_id: str
    client_key: str
    client_instance_id: str
    facade_owner_id: str
    provider_owner_id: str
    service_epoch: int
    normalized_root: str | None
    state: ClientLeaseState


def _lease_table() -> dict[str, object]:
    control = process_control_table()
    value = control.get(_LEASES_KEY)
    if value is None:
        value = cast(dict[str, object], {})
        control.setdefault(_LEASES_KEY, value)
        value = control[_LEASES_KEY]
    if not isinstance(value, dict):
        raise RuntimeError("Nexus Web client lease table is invalid.")
    return cast(dict[str, object], value)


def _provider_binding() -> tuple[str, int]:
    value = process_control_table().get(PROVIDER_REGISTRY_KEY)
    if not isinstance(value, dict):
        raise RuntimeError("Nexus Web has no active provider control plane.")
    registry = cast(dict[str, object], value)
    if registry.get("marker") != PROVIDER_REGISTRY_MARKER or registry.get("schema_version") != PROVIDER_REGISTRY_SCHEMA:
        raise RuntimeError("Nexus Web active provider control plane identity is invalid.")
    if registry.get("transition_state") != "idle":
        raise RuntimeError("Nexus Web provider is transitioning; new clients are temporarily unavailable.")
    owner_id = registry.get("active_owner_id")
    epoch = registry.get("service_epoch")
    if not isinstance(owner_id, str) or not owner_id:
        raise RuntimeError("Nexus Web has no active provider.")
    if not isinstance(epoch, int) or isinstance(epoch, bool) or epoch <= 0:
        raise RuntimeError("Nexus Web active provider generation is invalid.")
    return owner_id, epoch


def _facade_owner_id() -> str:
    return current_owner_id(package_name=__package__, module_name=__name__)


def _lease_client_identity_is_valid(record: dict[object, object]) -> bool:
    return (
        _matches_scope_identity(record.get("scope_key"), record.get("plugin_id"), record.get("client_key"))
        and isinstance(record.get("client_instance_id"), str)
        and bool(record.get("client_instance_id"))
    )


def _lease_provider_identity_is_valid(record: dict[object, object]) -> bool:
    facade_owner_id = record.get("facade_owner_id")
    provider_owner_id = record.get("provider_owner_id")
    service_epoch = record.get("service_epoch")
    return (
        isinstance(facade_owner_id, str)
        and bool(facade_owner_id)
        and isinstance(provider_owner_id, str)
        and bool(provider_owner_id)
        and _is_plain_int(service_epoch)
        and cast(int, service_epoch) > 0
    )


def _lease_payload_is_valid(record: dict[object, object]) -> bool:
    normalized_root = record.get("normalized_root")
    return (normalized_root is None or isinstance(normalized_root, str)) and record.get("state") in {
        "claiming",
        "active",
        "disposing",
        "dispose_failed",
    }


def _is_lease_record(value: object) -> TypeGuard[dict[str, object]]:
    if not isinstance(value, dict):
        return False
    record = cast(dict[object, object], value)
    return (
        record.get("marker") == _LEASE_MARKER
        and _lease_client_identity_is_valid(record)
        and _lease_provider_identity_is_valid(record)
        and _lease_payload_is_valid(record)
    )


def _snapshot(record: dict[str, object]) -> ClientLeaseSnapshot:
    if not _is_lease_record(record):
        raise RuntimeError("Nexus Web client lease record is invalid.")
    return ClientLeaseSnapshot(
        scope_key=cast(str, record["scope_key"]),
        plugin_id=cast(str, record["plugin_id"]),
        client_key=cast(str, record["client_key"]),
        client_instance_id=cast(str, record["client_instance_id"]),
        facade_owner_id=cast(str, record["facade_owner_id"]),
        provider_owner_id=cast(str, record["provider_owner_id"]),
        service_epoch=cast(int, record["service_epoch"]),
        normalized_root=cast(str | None, record["normalized_root"]),
        state=cast(ClientLeaseState, record["state"]),
    )


def claim_client_lease(
    *,
    plugin_id: str,
    client_key: str,
    normalized_root: str | None,
    provider_owner_id: str,
    service_epoch: int,
) -> ClientLeaseSnapshot:
    """Atomically claim one process scope for the calling facade copy."""

    assert_main_thread("ClientLease", "claim")
    normalized_plugin = normalize_token(plugin_id, label="plugin_id")
    normalized_client = normalize_token(client_key, label="client_key")
    scope = client_scope_key(normalized_plugin, normalized_client)
    table = _lease_table()
    existing = table.get(scope)
    if existing is not None:
        if not _is_lease_record(existing):
            raise RuntimeError("Nexus Web client lease record is invalid.")
        lease = _snapshot(existing)
        raise RuntimeError(f"Nexus Web client scope is already owned by {lease.facade_owner_id} ({lease.state}).")
    active_owner_id, active_epoch = _provider_binding()
    if provider_owner_id != active_owner_id or service_epoch != active_epoch:
        raise RuntimeError("Nexus Web active provider changed before the client lease could be claimed.")
    record: dict[str, object] = {
        "marker": _LEASE_MARKER,
        "scope_key": scope,
        "plugin_id": normalized_plugin,
        "client_key": normalized_client,
        "client_instance_id": f"web_client_{secrets.token_hex(16)}",
        "facade_owner_id": _facade_owner_id(),
        "provider_owner_id": provider_owner_id,
        "service_epoch": service_epoch,
        "normalized_root": normalized_root,
        "state": "claiming",
    }
    table.setdefault(scope, record)
    if table[scope] is not record:
        raise RuntimeError("Nexus Web client scope was claimed concurrently.")
    return _snapshot(record)


def activate_client_lease(*, scope_key: str, client_instance_id: str) -> ClientLeaseSnapshot:
    """Publish a fully-created facade as active."""

    return _transition_lease(
        scope_key=scope_key,
        client_instance_id=client_instance_id,
        expected_states=("claiming",),
        next_state="active",
    )


def begin_client_dispose(*, scope_key: str, client_instance_id: str) -> ClientLeaseSnapshot:
    """Prevent further use before provider-owned cleanup begins."""

    return _transition_lease(
        scope_key=scope_key,
        client_instance_id=client_instance_id,
        expected_states=("active", "dispose_failed"),
        next_state="disposing",
    )


def mark_client_dispose_failed(*, scope_key: str, client_instance_id: str) -> ClientLeaseSnapshot:
    """Retain cleanup ownership after a failed provider dispose."""

    return _transition_lease(
        scope_key=scope_key,
        client_instance_id=client_instance_id,
        expected_states=("disposing",),
        next_state="dispose_failed",
    )


def mark_client_claim_cleanup_failed(*, scope_key: str, client_instance_id: str) -> ClientLeaseSnapshot:
    """Retain an unpublished bind generation whose rollback must be retried."""

    return _transition_lease(
        scope_key=scope_key,
        client_instance_id=client_instance_id,
        expected_states=("claiming",),
        next_state="dispose_failed",
    )


def _transition_lease(
    *,
    scope_key: str,
    client_instance_id: str,
    expected_states: tuple[ClientLeaseState, ...],
    next_state: ClientLeaseState,
) -> ClientLeaseSnapshot:
    assert_main_thread("ClientLease", f"transition:{next_state}")
    table = _lease_table()
    raw = table.get(scope_key)
    if not _is_lease_record(raw):
        raise RuntimeError("Nexus Web client lease no longer exists.")
    if raw["client_instance_id"] != client_instance_id:
        raise RuntimeError("Nexus Web client lease token does not own this scope.")
    if raw["state"] not in expected_states:
        raise RuntimeError(f"Nexus Web client lease cannot enter {next_state} from {raw['state']}.")
    raw["state"] = next_state
    return _snapshot(raw)


def evict_client_lease(*, scope_key: str) -> Literal["evicted", "absent"]:
    """Remove one lease record during control-plane reclamation of abandoned owners."""

    assert_main_thread("ClientLease", "evict")
    table = _lease_table()
    raw = table.get(scope_key)
    if raw is None:
        return "absent"
    if not _is_lease_record(raw):
        raise RuntimeError("Nexus Web client lease record is invalid.")
    table.pop(scope_key)
    return "evicted"


def release_client_lease(
    *,
    scope_key: str,
    client_instance_id: str,
    allow_claiming: bool = False,
) -> Literal["released", "already_released"]:
    """Idempotently release only the matching client generation."""

    assert_main_thread("ClientLease", "release")
    table = _lease_table()
    raw = table.get(scope_key)
    if raw is None:
        return "already_released"
    if not _is_lease_record(raw):
        raise RuntimeError("Nexus Web client lease record is invalid.")
    if raw["client_instance_id"] != client_instance_id:
        raise RuntimeError("Nexus Web client lease token does not own this scope.")
    allowed: tuple[ClientLeaseState, ...] = ("disposing", "claiming") if allow_claiming else ("disposing",)
    if raw["state"] not in allowed:
        raise RuntimeError("Nexus Web client lease is not releasable in its current state.")
    table.pop(scope_key)
    return "released"


def get_client_lease(scope_key: str) -> ClientLeaseSnapshot | None:
    raw = _lease_table().get(scope_key)
    if raw is None:
        return None
    if not _is_lease_record(raw):
        raise RuntimeError("Nexus Web client lease record is invalid.")
    return _snapshot(raw)


def list_client_leases() -> tuple[ClientLeaseSnapshot, ...]:
    leases: list[ClientLeaseSnapshot] = []
    for value in _lease_table().values():
        if not _is_lease_record(value):
            raise RuntimeError("Nexus Web client lease record is invalid.")
        leases.append(_snapshot(value))
    return tuple(sorted(leases, key=lambda lease: lease.scope_key))


__all__ = [
    "ClientLeaseSnapshot",
    "ClientLeaseState",
    "activate_client_lease",
    "begin_client_dispose",
    "claim_client_lease",
    "evict_client_lease",
    "get_client_lease",
    "list_client_leases",
    "mark_client_claim_cleanup_failed",
    "mark_client_dispose_failed",
    "release_client_lease",
]
