"""Nexus Web process sharing boundary."""

from __future__ import annotations

from .leases import (
    ClientLeaseSnapshot,
    activate_client_lease,
    begin_client_dispose,
    claim_client_lease,
    evict_client_lease,
    get_client_lease,
    list_client_leases,
    mark_client_claim_cleanup_failed,
    mark_client_dispose_failed,
    release_client_lease,
)
from .owner_state import (
    clear_owned_states,
    discard_owned_state,
    discard_owner_capability,
    get_or_create_owned_state,
    get_owned_state,
    get_owner_capability,
    list_owned_state_metadata,
    publish_owner_capability,
    revoke_owner_capabilities,
)
from .records import PluginPresenceRecord, ProviderRecord, list_plugin_presence_records, list_provider_records
from .store import (
    process_anchor,
    process_control_table,
    process_execution_table,
    process_infrastructure_table,
    setdefault_process_infrastructure,
    shared_slot_key,
)

__all__ = [
    "ClientLeaseSnapshot",
    "PluginPresenceRecord",
    "ProviderRecord",
    "activate_client_lease",
    "begin_client_dispose",
    "claim_client_lease",
    "clear_owned_states",
    "discard_owned_state",
    "discard_owner_capability",
    "evict_client_lease",
    "get_client_lease",
    "get_or_create_owned_state",
    "get_owner_capability",
    "get_owned_state",
    "list_client_leases",
    "list_owned_state_metadata",
    "list_plugin_presence_records",
    "list_provider_records",
    "mark_client_claim_cleanup_failed",
    "mark_client_dispose_failed",
    "publish_owner_capability",
    "process_anchor",
    "process_control_table",
    "process_execution_table",
    "process_infrastructure_table",
    "release_client_lease",
    "revoke_owner_capabilities",
    "setdefault_process_infrastructure",
    "shared_slot_key",
]
