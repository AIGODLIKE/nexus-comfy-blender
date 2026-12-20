"""Bounded reclamation of election blockers abandoned by departed copies."""

from __future__ import annotations

from typing import cast

from ..contracts.errors import report_exception
from ..sharing import (
    clear_owned_states,
    evict_client_lease,
    list_client_leases,
    revoke_owner_capabilities,
)
from .hooks import require_provider_endpoint
from .payload_validation import required_int
from .transition import fenced_owner_handover, recover_failed_residual, reset_transition, transition_is_blocked

_BLOCKED_ELECTION_RECLAMATION_THRESHOLD = 3


def reclaim_orphaned_leases(registry: dict[str, object]) -> None:
    """Evict leases whose facade copy has left the candidate membership."""

    candidates = registry.get("candidates")
    if not isinstance(candidates, dict):
        raise RuntimeError("Nexus Web provider candidates table is invalid.")
    for lease in list_client_leases():
        if lease.facade_owner_id not in candidates:
            evict_client_lease(scope_key=lease.scope_key)


def normal_transition_suppressed(
    registry: dict[str, object],
    *,
    current_owner: str,
    target: dict[str, object] | None,
) -> bool:
    """Return True when this election must not run the cooperative transition."""

    if _settle_uncooperative_owner(registry, current_owner=current_owner, target=target):
        return True
    if not transition_is_blocked(registry, current_owner):
        return False
    return not _reclaim_stale_blockers(registry, current_owner=current_owner, target=target)


def _settle_uncooperative_owner(
    registry: dict[str, object],
    *,
    current_owner: str,
    target: dict[str, object] | None,
) -> bool:
    """Settle the election immediately when the active owner cannot coordinate."""

    from .registry import _candidate_for_owner, _is_compatible_candidate

    current_candidate = _candidate_for_owner(registry, current_owner)
    if current_candidate is not None and _is_compatible_candidate(current_candidate):
        return False
    if current_candidate is None and target is not None:
        fenced_owner_handover(registry, current_owner=current_owner, target=target)
    return True


def _reclaim_stale_blockers(
    registry: dict[str, object],
    *,
    current_owner: str,
    target: dict[str, object] | None,
) -> bool:
    """Reclaim abandoned blockers once the same handover repeats past the grace window."""

    from .registry import _candidate_for_owner, _candidate_has_native_responsibilities

    if target is None:
        return False
    watch = _advance_block_watch(
        registry,
        signature=f"{current_owner}->{cast(str, target['owner_id'])}",
        blockers=_block_detail(registry, current_owner=current_owner),
    )
    if required_int(watch, "count") < _BLOCKED_ELECTION_RECLAMATION_THRESHOLD:
        return False
    _reclaim_failed_leases()
    if not transition_is_blocked(registry, current_owner):
        return True
    if list_client_leases():
        return False
    candidate = _candidate_for_owner(registry, current_owner)
    if candidate is not None and _candidate_has_native_responsibilities(candidate):
        return False
    if not watch.get("cooperative_attempted"):
        watch["cooperative_attempted"] = True
        return True
    fenced_owner_handover(registry, current_owner=current_owner, target=target)
    return False


def recover_stale_failed_residual(registry: dict[str, object]) -> bool:
    """Clear a failed residual, fencing it once its owner stops responding."""

    if recover_failed_residual(registry):
        return True
    residual_owner = cast(str, registry["residual_owner_id"])
    residual_epoch = cast(int, registry["residual_service_epoch"])
    signature = f"failed_residual:{residual_owner}:{residual_epoch}"
    watch = _advance_block_watch(registry, signature=signature, blockers=signature)
    if required_int(watch, "count") < _BLOCKED_ELECTION_RECLAMATION_THRESHOLD:
        return False
    token = registry.get("transition_token")
    if not isinstance(token, str) or not token:
        reset_transition(registry)
        return True
    try:
        revoke_owner_capabilities(
            owner_id=residual_owner,
            service_epoch=residual_epoch,
            transition_token=token,
        )
        clear_owned_states(
            owner_id=residual_owner,
            service_epoch=residual_epoch,
            transition_token=token,
        )
    except RuntimeError as exc:
        registry["last_failure"] = str(exc)
        report_exception(
            "Provider",
            exc,
            "Nexus Web fenced residual clearance failed; resetting the failed transition.",
            throttle_key="Provider:fenced_residual_clear",
        )
    reset_transition(registry)
    return True


def reset_block_watch(registry: dict[str, object]) -> None:
    registry["election_block_watch"] = None


def block_watch_field_is_valid(value: object) -> bool:
    if value is None:
        return True
    return _block_watch_is_valid(value)


def _reclaim_failed_leases() -> None:
    """Evict failed-state leases whose retry can no longer arrive."""

    for lease in list_client_leases():
        if lease.state in {"claiming", "dispose_failed"}:
            evict_client_lease(scope_key=lease.scope_key)


def _block_detail(registry: dict[str, object], *, current_owner: str) -> str:
    from .registry import _candidate_for_owner

    lease_text = ",".join(f"{lease.scope_key}:{lease.state}:{lease.facade_owner_id}" for lease in list_client_leases())
    candidate = _candidate_for_owner(registry, current_owner)
    has_resources = (
        candidate is not None and require_provider_endpoint(candidate.get("endpoint")).has_client_resources()
    )
    return f"{current_owner}|{lease_text}|{has_resources}"


def _advance_block_watch(registry: dict[str, object], *, signature: str, blockers: str) -> dict[str, object]:
    raw = registry.get("election_block_watch")
    watch = cast(dict[str, object], raw) if _block_watch_is_valid(raw) else None
    if watch is not None and watch.get("signature") == signature:
        watch["count"] = required_int(watch, "count") + 1
        watch["blockers"] = blockers
        return watch
    created: dict[str, object] = {
        "signature": signature,
        "count": 1,
        "cooperative_attempted": False,
        "blockers": blockers,
    }
    registry["election_block_watch"] = created
    return created


def _block_watch_is_valid(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    watch = cast(dict[str, object], value)
    count = watch.get("count")
    return (
        isinstance(watch.get("signature"), str)
        and _is_plain_int(count)
        and cast(int, count) >= 1
        and isinstance(watch.get("cooperative_attempted"), bool)
        and isinstance(watch.get("blockers"), str)
    )


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


__all__ = [
    "block_watch_field_is_valid",
    "normal_transition_suppressed",
    "reclaim_orphaned_leases",
    "recover_stale_failed_residual",
    "reset_block_watch",
]
