"""New-copy activation/binding guards, including calls from historical selectors."""

from __future__ import annotations

from ..identity.build_validation import BuildIdentityError
from ..identity.provider_build import frozen_identity
from .election import _select_active_candidate, candidate_build_identity


def _local_candidate(registry: dict[str, object], owner: str) -> dict[str, object]:
    from .registry import _candidate_for_owner

    candidate = _candidate_for_owner(registry, owner)
    if candidate is None or candidate_build_identity(candidate) != frozen_identity():
        raise BuildIdentityError("Local provider does not match its frozen build identity.")
    return candidate


def require_activation_identity(owner: str, service_epoch: int, transition_token: str) -> None:
    from .registry import _candidates, _registry

    registry = _registry()
    candidate = _local_candidate(registry, owner)
    if (
        registry.get("transition_state") != "activating"
        or registry.get("transition_token") != transition_token
        or registry.get("transition_next_owner_id") != owner
        or registry.get("tentative_service_epoch") != service_epoch
    ):
        raise BuildIdentityError("Provider activation does not match the current transition.")
    # The old transaction explicitly returns to its previous owner after cleanup.
    # This is restoration, not permission to elect a conflicting new target.
    if registry.get("transition_old_owner_id") == owner and registry.get("active_owner_id") == owner:
        return
    # Unregister keeps the departing candidate until handover commits so rollback
    # can still restore it. Only this transaction may elect from the remaining set.
    departing = registry.get("unregister_batch_owner_id")
    if not (departing == registry.get("transition_old_owner_id") == registry.get("active_owner_id")):
        departing = None
    target = _select_active_candidate(tuple(value for key, value in _candidates(registry).items() if key != departing))
    if target is None or (target["release_version"], target["priority"]) != (
        candidate["release_version"],
        candidate["priority"],
    ):
        raise BuildIdentityError("Provider activation target is not in the valid highest group.")


def require_client_identity() -> None:
    from .registry import _candidates, _owner_id_from_package, _registry

    registry = _registry()
    owner = _owner_id_from_package()
    _local_candidate(registry, owner)
    _select_active_candidate(tuple(_candidates(registry).values()))
    if registry.get("active_owner_id") != owner or registry.get("transition_state") != "idle":
        raise BuildIdentityError("Only the committed provider may initialize a client.")
