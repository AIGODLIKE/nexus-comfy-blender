"""Read-only neutral projections of provider candidates and client leases."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from ..contracts.provider import PROVIDER_REGISTRY_KEY, PROVIDER_REGISTRY_MARKER, PROVIDER_REGISTRY_SCHEMA
from .leases import list_client_leases
from .store import process_control_table


@dataclass(frozen=True, slots=True)
class ProviderRecord:
    owner_id: str
    publisher_id: str
    runtime_root: str
    # Historical wire name; provider registration reserves it for the
    # monotonic cross-copy compatibility generation.
    priority: int


@dataclass(frozen=True, slots=True)
class PluginPresenceRecord:
    plugin_id: str
    client_key: str
    owner_id: str


def list_provider_records() -> tuple[ProviderRecord, ...]:
    """Project provider metadata from the single registry authority."""

    raw_registry = process_control_table().get(PROVIDER_REGISTRY_KEY)
    if raw_registry is None:
        return ()
    if not isinstance(raw_registry, dict):
        raise RuntimeError("Nexus Web provider control plane is invalid.")
    registry = cast(dict[str, object], raw_registry)
    if registry.get("marker") != PROVIDER_REGISTRY_MARKER or registry.get("schema_version") != PROVIDER_REGISTRY_SCHEMA:
        raise RuntimeError("Nexus Web provider control plane identity is invalid.")
    candidates = registry.get("candidates")
    if not isinstance(candidates, dict):
        raise RuntimeError("Nexus Web provider candidates table is invalid.")
    records = [
        _provider_record(owner_id, candidate) for owner_id, candidate in cast(dict[object, object], candidates).items()
    ]
    return tuple(sorted(records, key=lambda record: record.owner_id))


def _provider_record(owner_id: object, raw_candidate: object) -> ProviderRecord:
    if not isinstance(owner_id, str) or not owner_id or not isinstance(raw_candidate, dict):
        raise RuntimeError("Nexus Web provider candidate metadata is invalid.")
    candidate = cast(dict[str, object], raw_candidate)
    candidate_owner_id = candidate.get("owner_id")
    publisher_id = candidate.get("publisher_id")
    runtime_root = candidate.get("runtime_root")
    priority = candidate.get("priority")
    if (
        candidate_owner_id != owner_id
        or not isinstance(publisher_id, str)
        or not publisher_id
        or not isinstance(runtime_root, str)
        or not runtime_root
        or not isinstance(priority, int)
        or isinstance(priority, bool)
    ):
        raise RuntimeError("Nexus Web provider candidate metadata is invalid.")
    return ProviderRecord(
        owner_id=owner_id,
        publisher_id=publisher_id,
        runtime_root=runtime_root,
        priority=priority,
    )


def list_plugin_presence_records() -> tuple[PluginPresenceRecord, ...]:
    """Project plugin presence from process client leases."""

    return tuple(
        PluginPresenceRecord(
            plugin_id=lease.plugin_id,
            client_key=lease.client_key,
            owner_id=lease.facade_owner_id,
        )
        for lease in list_client_leases()
    )


__all__ = [
    "PluginPresenceRecord",
    "ProviderRecord",
    "list_plugin_presence_records",
    "list_provider_records",
]
