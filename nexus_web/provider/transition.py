"""Transactional Host ownership changes for the process provider registry."""

from __future__ import annotations

import secrets
from typing import cast

from ..contracts.errors import report_exception
from ..sharing import clear_owned_states, evict_client_lease, list_client_leases, revoke_owner_capabilities
from ..sharing.owner_state import bind_transition_access
from .hooks import candidate_metadata, require_provider_endpoint
from .payload_validation import required_int


def transition_is_blocked(registry: dict[str, object], current_owner: str) -> bool:
    """Keep an active generation stable while any client-derived work exists."""

    if list_client_leases():
        return True
    candidate = _candidate_for_owner(registry, current_owner)
    return candidate is not None and require_provider_endpoint(candidate.get("endpoint")).has_client_resources()


def transition_provider(
    registry: dict[str, object],
    *,
    current_owner: str | None,
    target: dict[str, object] | None,
) -> None:
    """Stop one owner, start the target, and commit one service generation."""

    old_candidate = None if current_owner is None else _candidate_for_owner(registry, current_owner)
    target_owner = None if target is None else cast(str, target["owner_id"])
    old_epoch = required_int(registry, "service_epoch")
    tentative_epoch = old_epoch + 1
    _set_transition(
        registry,
        state="quiescing" if old_candidate is not None else "activating",
        old_owner_id=current_owner,
        next_owner_id=target_owner,
        tentative_epoch=tentative_epoch,
    )

    if old_candidate is not None and not _quiesce_old_owner(
        registry,
        old_candidate=old_candidate,
        old_epoch=old_epoch,
        tentative_epoch=tentative_epoch,
    ):
        return
    if target is None:
        registry["active_owner_id"] = None
        registry["last_failure"] = None
        reset_transition(registry)
        return
    _activate_target(
        registry,
        target=target,
        old_candidate=old_candidate,
        old_epoch=old_epoch,
        tentative_epoch=tentative_epoch,
    )


def _quiesce_old_owner(
    registry: dict[str, object],
    *,
    old_candidate: dict[str, object],
    old_epoch: int,
    tentative_epoch: int,
) -> bool:
    old_owner = cast(str, old_candidate["owner_id"])
    endpoint = require_provider_endpoint(old_candidate.get("endpoint"))
    transition_token = _required_transition_token(registry)
    try:
        endpoint.cleanup_owner(None, transition_token)
        with bind_transition_access(transition_token):
            if endpoint.has_client_resources():
                raise RuntimeError("Nexus Web old provider still owns client-derived resources.")
        revoke_owner_capabilities(
            owner_id=old_owner,
            service_epoch=old_epoch,
            transition_token=transition_token,
        )
    except RuntimeError as exc:
        registry["last_failure"] = str(exc)
        reset_transition(registry)
        return False
    try:
        endpoint.deactivate_host(transition_token)
    except RuntimeError as exc:
        _recover_old_after_failed_stop(
            registry,
            old_candidate=old_candidate,
            old_epoch=old_epoch,
            tentative_epoch=tentative_epoch,
            primary_error=exc,
        )
        return False
    try:
        _clear_owner_generation(registry, owner_id=old_owner, service_epoch=old_epoch)
    except RuntimeError as exc:
        _fail_transition(
            registry,
            exc,
            residual_owner_id=old_owner,
            residual_service_epoch=old_epoch,
        )
        return False
    return True


def _recover_old_after_failed_stop(
    registry: dict[str, object],
    *,
    old_candidate: dict[str, object],
    old_epoch: int,
    tentative_epoch: int,
    primary_error: RuntimeError,
) -> None:
    """Retry real residual cleanup, then restore the old owner as a new generation."""

    old_owner = cast(str, old_candidate["owner_id"])
    endpoint = require_provider_endpoint(old_candidate.get("endpoint"))
    transition_token = _required_transition_token(registry)
    try:
        endpoint.deactivate_host(transition_token)
        _clear_owner_generation(registry, owner_id=old_owner, service_epoch=old_epoch)
    except RuntimeError as cleanup_error:
        primary_error.add_note(str(cleanup_error))
        _fail_transition(
            registry,
            primary_error,
            residual_owner_id=old_owner,
            residual_service_epoch=old_epoch,
        )
        return
    registry["transition_state"] = "activating"
    registry["transition_next_owner_id"] = old_owner
    try:
        endpoint.activate_host(tentative_epoch, transition_token)
    except RuntimeError as restore_error:
        primary_error.add_note(str(restore_error))
        _fail_transition(
            registry,
            primary_error,
            residual_owner_id=old_owner,
            residual_service_epoch=tentative_epoch,
        )
        return
    _commit_active(registry, owner_id=old_owner, service_epoch=tentative_epoch, failure=primary_error)


def _activate_target(
    registry: dict[str, object],
    *,
    target: dict[str, object],
    old_candidate: dict[str, object] | None,
    old_epoch: int,
    tentative_epoch: int,
) -> None:
    target_owner = cast(str, target["owner_id"])
    registry["transition_state"] = "activating"
    try:
        require_provider_endpoint(target.get("endpoint")).activate_host(
            tentative_epoch, _required_transition_token(registry)
        )
    except RuntimeError as exc:
        _recover_after_failed_activation(
            registry,
            target=target,
            old_candidate=old_candidate,
            old_epoch=old_epoch,
            tentative_epoch=tentative_epoch,
            primary_error=exc,
        )
        return
    _commit_active(registry, owner_id=target_owner, service_epoch=tentative_epoch)


def _recover_after_failed_activation(
    registry: dict[str, object],
    *,
    target: dict[str, object],
    old_candidate: dict[str, object] | None,
    old_epoch: int,
    tentative_epoch: int,
    primary_error: RuntimeError,
) -> None:
    target_owner = cast(str, target["owner_id"])
    transition_token = _required_transition_token(registry)
    try:
        revoke_owner_capabilities(
            owner_id=target_owner,
            service_epoch=tentative_epoch,
            transition_token=transition_token,
        )
        require_provider_endpoint(target.get("endpoint")).deactivate_host(transition_token)
        _clear_owner_generation(registry, owner_id=target_owner, service_epoch=tentative_epoch)
    except RuntimeError as cleanup_error:
        primary_error.add_note(str(cleanup_error))
        _fail_transition(
            registry,
            primary_error,
            residual_owner_id=target_owner,
            residual_service_epoch=tentative_epoch,
        )
        return
    if old_candidate is None:
        _fail_transition(registry, primary_error)
        return
    old_owner = cast(str, old_candidate["owner_id"])
    registry["transition_next_owner_id"] = old_owner
    try:
        require_provider_endpoint(old_candidate.get("endpoint")).activate_host(tentative_epoch, transition_token)
    except RuntimeError as restore_error:
        primary_error.add_note(str(restore_error))
        _fail_transition(
            registry,
            primary_error,
            residual_owner_id=old_owner,
            residual_service_epoch=tentative_epoch,
        )
        return
    _commit_active(registry, owner_id=old_owner, service_epoch=tentative_epoch, failure=primary_error)


def recover_failed_residual(registry: dict[str, object]) -> bool:
    """Clear a recorded failed-generation residual before a fresh election."""

    if registry.get("transition_state") != "failed":
        return True
    owner_id = registry.get("residual_owner_id")
    service_epoch = registry.get("residual_service_epoch")
    if owner_id is None:
        reset_transition(registry)
        return True
    if (
        not isinstance(owner_id, str)
        or not isinstance(service_epoch, int)
        or isinstance(service_epoch, bool)
        or service_epoch < 0
    ):
        raise RuntimeError("Nexus Web failed transition residual identity is invalid.")
    candidate = _candidate_for_owner(registry, owner_id)
    if candidate is None:
        return False
    try:
        transition_token = _required_transition_token(registry)
        revoke_owner_capabilities(
            owner_id=owner_id,
            service_epoch=service_epoch,
            transition_token=transition_token,
        )
        require_provider_endpoint(candidate.get("endpoint")).deactivate_host(transition_token)
        _clear_owner_generation(registry, owner_id=owner_id, service_epoch=service_epoch)
    except RuntimeError as exc:
        registry["last_failure"] = str(exc)
        return False
    reset_transition(registry)
    return True


def fenced_owner_handover(
    registry: dict[str, object],
    *,
    current_owner: str,
    target: dict[str, object],
) -> None:
    """Disown one departed owner and commit the target without old-owner cooperation."""

    old_epoch = required_int(registry, "service_epoch")
    tentative_epoch = old_epoch + 1
    _set_transition(
        registry,
        state="quiescing",
        old_owner_id=current_owner,
        next_owner_id=cast(str, target["owner_id"]),
        tentative_epoch=tentative_epoch,
    )
    transition_token = _required_transition_token(registry)
    try:
        revoke_owner_capabilities(
            owner_id=current_owner,
            service_epoch=old_epoch,
            transition_token=transition_token,
        )
        _evict_generation_leases(owner_id=current_owner, service_epoch=old_epoch)
        _clear_owner_generation(registry, owner_id=current_owner, service_epoch=old_epoch)
    except RuntimeError as exc:
        registry["last_failure"] = str(exc)
        reset_transition(registry)
        return
    _activate_target(
        registry,
        target=target,
        old_candidate=None,
        old_epoch=old_epoch,
        tentative_epoch=tentative_epoch,
    )


def _evict_generation_leases(*, owner_id: str, service_epoch: int) -> None:
    for lease in list_client_leases():
        if lease.provider_owner_id == owner_id and lease.service_epoch == service_epoch:
            evict_client_lease(scope_key=lease.scope_key)


def _clear_owner_generation(registry: dict[str, object], *, owner_id: str, service_epoch: int) -> None:
    clear_owned_states(
        owner_id=owner_id,
        service_epoch=service_epoch,
        transition_token=_required_transition_token(registry),
    )


def _commit_active(
    registry: dict[str, object],
    *,
    owner_id: str,
    service_epoch: int,
    failure: RuntimeError | None = None,
) -> None:
    registry["active_owner_id"] = owner_id
    registry["service_epoch"] = service_epoch
    registry["last_failure"] = None if failure is None else _error_detail(failure)
    reset_transition(registry)


def _fail_transition(
    registry: dict[str, object],
    error: RuntimeError,
    *,
    residual_owner_id: str | None = None,
    residual_service_epoch: int | None = None,
) -> None:
    registry["active_owner_id"] = None
    registry["transition_state"] = "failed"
    registry["residual_owner_id"] = residual_owner_id
    registry["residual_service_epoch"] = residual_service_epoch
    registry["last_failure"] = _error_detail(error)
    registry["last_availability_status"] = "provider_failed"
    report_exception(
        "Provider",
        error,
        "Nexus Web provider transition failed.",
        throttle_key="Provider:transition_failed",
    )


def _set_transition(
    registry: dict[str, object],
    *,
    state: str,
    old_owner_id: str | None,
    next_owner_id: str | None,
    tentative_epoch: int,
) -> None:
    registry["transition_state"] = state
    registry["transition_token"] = f"transition_{secrets.token_hex(16)}"
    registry["transition_old_owner_id"] = old_owner_id
    registry["transition_next_owner_id"] = next_owner_id
    registry["tentative_service_epoch"] = tentative_epoch
    registry["residual_owner_id"] = None
    registry["residual_service_epoch"] = None


def reset_transition(registry: dict[str, object]) -> None:
    registry["transition_state"] = "idle"
    registry["transition_token"] = None
    registry["transition_old_owner_id"] = None
    registry["transition_next_owner_id"] = None
    registry["tentative_service_epoch"] = required_int(registry, "service_epoch")
    registry["residual_owner_id"] = None
    registry["residual_service_epoch"] = None


def _required_transition_token(registry: dict[str, object]) -> str:
    token = registry.get("transition_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("Nexus Web provider transition token is unavailable.")
    return token


def _error_detail(error: RuntimeError) -> str:
    details = [str(error)]
    notes: object = getattr(error, "__notes__", ())
    if isinstance(notes, list):
        details.extend(str(note) for note in cast(list[object], notes) if str(note))
    return " | ".join(detail for detail in details if detail) or type(error).__name__


def _candidate_for_owner(registry: dict[str, object], owner_id: str) -> dict[str, object] | None:
    candidates = registry.get("candidates")
    if not isinstance(candidates, dict):
        raise RuntimeError("Nexus Web provider candidates table is invalid.")
    return candidate_metadata(cast(dict[str, object], candidates).get(owner_id))


__all__ = [
    "fenced_owner_handover",
    "recover_failed_residual",
    "reset_transition",
    "transition_is_blocked",
    "transition_provider",
]
