"""Single process authority for provider election, registration, and routing."""

from __future__ import annotations

from typing import TypeGuard, cast

from ..contracts.errors import RECOVERABLE_EXCEPTIONS, WebRuntimeUnavailableError, report_exception
from ..contracts.provider import (
    PROVIDER_HAS_NATIVE_RESPONSIBILITIES_OPERATION,
    PROVIDER_REGISTRY_KEY,
    PROVIDER_REGISTRY_MARKER,
    PROVIDER_REGISTRY_SCHEMA,
)
from ..contracts.thread_affinity import assert_main_thread
from ..identity.build_validation import BuildIdentityError
from ..identity.provider_build import frozen_identity
from ..identity.resolution import current_owner_id, current_package_root
from ..sharing import list_client_leases, process_control_table
from .election import (
    _CAPABILITY_ABI,
    _CAPABILITY_SET,
    _WEB_API_VERSION,
    _WEB_PROTOCOL_VERSION,
    _is_compatible_candidate,
    _select_active_candidate,
    election_diagnostics,
)
from .hooks import (
    ProviderRecoverySnapshot,
    WebProviderHook,
    call_provider_endpoint,
    candidate_metadata,
    require_provider_endpoint,
)
from .host_lifecycle import resume_active_owner_transition
from .local_endpoint import build_local_endpoint
from .payload_validation import required_int
from .reclamation import (
    block_watch_field_is_valid,
    normal_transition_suppressed,
    reclaim_orphaned_leases,
    recover_stale_failed_residual,
    reset_block_watch,
)
from .transition import (
    recover_failed_residual,
    transition_provider,
)

_REGISTRY_KEY = PROVIDER_REGISTRY_KEY
_REGISTRY_MARKER = PROVIDER_REGISTRY_MARKER
_REGISTRY_SCHEMA = PROVIDER_REGISTRY_SCHEMA
_PROVIDER_PUBLISHER_ID = "nexus_web.provider"
_TRANSITION_STATES = frozenset({"idle", "quiescing", "activating", "failed"})
_CONVERGENCE_STATES = frozenset({"open", "converged"})


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_optional_text(value: object) -> bool:
    return value is None or (isinstance(value, str) and bool(value))


def _is_optional_plain_int(value: object) -> bool:
    return value is None or (_is_plain_int(value) and cast(int, value) >= 0)


def _owner_id_from_package() -> str:
    return current_owner_id(package_name=__package__, module_name=__name__)


def _web_runtime_root() -> str:
    return current_package_root(package_name=__package__, module_name=__name__)


def _web_release_label() -> str:
    return frozen_identity().release_version


def _new_registry() -> dict[str, object]:
    return {
        "marker": _REGISTRY_MARKER,
        "schema_version": _REGISTRY_SCHEMA,
        "candidates": {},
        "active_owner_id": None,
        "registry_revision": 0,
        "service_epoch": 0,
        "transition_state": "idle",
        "transition_token": None,
        "transition_old_owner_id": None,
        "transition_next_owner_id": None,
        "tentative_service_epoch": 0,
        "residual_owner_id": None,
        "residual_service_epoch": None,
        "unregister_batch_owner_id": None,
        "last_recovery_reason": "initial",
        "last_availability_status": "unknown",
        "last_failure": None,
        "convergence_state": "open",
        "election_block_watch": None,
        "extension_exiting": False,
    }


def _idle_transition_shape_is_valid(registry: dict[str, object]) -> bool:
    token = registry.get("transition_token")
    old_owner = registry.get("transition_old_owner_id")
    next_owner = registry.get("transition_next_owner_id")
    residual_owner = registry.get("residual_owner_id")
    residual_epoch = registry.get("residual_service_epoch")
    service_epoch = registry.get("service_epoch")
    tentative_epoch = registry.get("tentative_service_epoch")
    return (
        _is_plain_int(service_epoch)
        and _is_plain_int(tentative_epoch)
        and token is None
        and old_owner is None
        and next_owner is None
        and residual_owner is None
        and residual_epoch is None
        and tentative_epoch == service_epoch
    )


def _active_transition_epochs_are_valid(registry: dict[str, object]) -> bool:
    service_epoch = registry.get("service_epoch")
    tentative_epoch = registry.get("tentative_service_epoch")
    token = registry.get("transition_token")
    return (
        _is_plain_int(service_epoch)
        and _is_plain_int(tentative_epoch)
        and isinstance(token, str)
        and bool(token)
        and cast(int, tentative_epoch) > cast(int, service_epoch)
    )


def _quiescing_shape_is_valid(registry: dict[str, object]) -> bool:
    old_owner = registry.get("transition_old_owner_id")
    return (
        isinstance(old_owner, str)
        and bool(old_owner)
        and registry.get("active_owner_id") == old_owner
        and registry.get("residual_owner_id") is None
        and registry.get("residual_service_epoch") is None
    )


def _activating_shape_is_valid(registry: dict[str, object]) -> bool:
    next_owner = registry.get("transition_next_owner_id")
    return (
        isinstance(next_owner, str)
        and bool(next_owner)
        and registry.get("residual_owner_id") is None
        and registry.get("residual_service_epoch") is None
    )


def _failed_shape_is_valid(registry: dict[str, object]) -> bool:
    residual_owner = registry.get("residual_owner_id")
    residual_epoch = registry.get("residual_service_epoch")
    return registry.get("active_owner_id") is None and ((residual_owner is None) == (residual_epoch is None))


def _transition_shape_is_valid(registry: dict[str, object]) -> bool:
    state = registry.get("transition_state")
    if state == "idle":
        return _idle_transition_shape_is_valid(registry)
    if not isinstance(state, str) or not _active_transition_epochs_are_valid(registry):
        return False
    validators = {
        "quiescing": _quiescing_shape_is_valid,
        "activating": _activating_shape_is_valid,
        "failed": _failed_shape_is_valid,
    }
    validator = validators.get(state)
    return validator is not None and validator(registry)


def _candidate_table_is_valid(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    for key, raw_candidate in cast(dict[object, object], value).items():
        if not isinstance(key, str) or not key:
            return False
        candidate = candidate_metadata(raw_candidate)
        if candidate is None or candidate.get("owner_id") != key:
            return False
    return True


def _registry_counters_are_valid(registry: dict[str, object]) -> bool:
    active_owner_id = registry.get("active_owner_id")
    revision = registry.get("registry_revision")
    service_epoch = registry.get("service_epoch")
    return (
        _is_optional_text(active_owner_id)
        and _is_plain_int(revision)
        and cast(int, revision) >= 0
        and _is_plain_int(service_epoch)
        and cast(int, service_epoch) >= 0
        and (active_owner_id is None or cast(int, service_epoch) > 0)
    )


def _registry_transition_fields_are_valid(registry: dict[str, object]) -> bool:
    return (
        registry.get("transition_state") in _TRANSITION_STATES
        and _is_optional_text(registry.get("transition_token"))
        and _is_optional_text(registry.get("transition_old_owner_id"))
        and _is_optional_text(registry.get("transition_next_owner_id"))
        and _is_optional_plain_int(registry.get("tentative_service_epoch"))
        and _is_optional_text(registry.get("residual_owner_id"))
        and _is_optional_plain_int(registry.get("residual_service_epoch"))
    )


def _registry_diagnostics_are_valid(registry: dict[str, object]) -> bool:
    last_failure = registry.get("last_failure")
    return (
        _is_optional_text(registry.get("unregister_batch_owner_id"))
        and isinstance(registry.get("last_recovery_reason"), str)
        and isinstance(registry.get("last_availability_status"), str)
        and (last_failure is None or isinstance(last_failure, str))
        and registry.get("convergence_state") in _CONVERGENCE_STATES
        and block_watch_field_is_valid(registry.get("election_block_watch"))
        and isinstance(registry.get("extension_exiting"), bool)
    )


def _is_registry(value: object) -> TypeGuard[dict[str, object]]:
    if not isinstance(value, dict):
        return False
    registry = cast(dict[str, object], value)
    return (
        registry.get("marker") == _REGISTRY_MARKER
        and registry.get("schema_version") == _REGISTRY_SCHEMA
        and _candidate_table_is_valid(registry.get("candidates"))
        and _registry_counters_are_valid(registry)
        and _registry_transition_fields_are_valid(registry)
        and _registry_diagnostics_are_valid(registry)
        and _transition_shape_is_valid(registry)
    )


def _registry() -> dict[str, object]:
    control = process_control_table()
    raw = control.get(_REGISTRY_KEY)
    if raw is None:
        created = _new_registry()
        control.setdefault(_REGISTRY_KEY, created)
        raw = control[_REGISTRY_KEY]
    if not _is_registry(raw):
        raise RuntimeError("Nexus Web provider registry slot is invalid.")
    # Registries created by older copies predate these fields.
    raw.setdefault("election_block_watch", None)
    raw.setdefault("extension_exiting", False)
    return raw


def _candidates(registry: dict[str, object]) -> dict[str, object]:
    candidates = registry.get("candidates")
    if not isinstance(candidates, dict):
        raise RuntimeError("Nexus Web provider candidates table is invalid.")
    return cast(dict[str, object], candidates)


def _build_candidate(*, owner_id: str, runtime_root: str, priority: int) -> dict[str, object]:
    return {
        "owner_id": owner_id,
        "publisher_id": _PROVIDER_PUBLISHER_ID,
        "runtime_root": runtime_root,
        "priority": priority,
        "release_version": _web_release_label(),
        "build_format": frozen_identity().format_version,
        "content_sha256": frozen_identity().fingerprint,
        "web_api_version": _WEB_API_VERSION,
        "web_protocol_version": _WEB_PROTOCOL_VERSION,
        "capability_abi": _CAPABILITY_ABI,
        "capability_set": _CAPABILITY_SET,
        "endpoint": build_local_endpoint(),
    }


def register(
    *,
    owner_id: str | None = None,
    defer_activation: bool = False,
) -> ProviderRecoverySnapshot:
    """Register this copy and activate it only when election can safely commit."""

    assert_main_thread("ProviderRegistry", "register")
    owner = _owner_id_from_package() if owner_id is None else _normalize(owner_id, "owner_id")
    registry = _registry()
    candidate = _build_candidate(
        owner_id=owner, runtime_root=_web_runtime_root(), priority=frozen_identity().generation
    )
    previous = _candidates(registry).get(owner)
    if previous is not None and previous != candidate:
        raise RuntimeError("Nexus Web provider owner is already registered with different immutable metadata.")
    if previous is None:
        _candidates(registry)[owner] = candidate
        registry["registry_revision"] = required_int(registry, "registry_revision") + 1
    if defer_activation and registry.get("active_owner_id") is None:
        registry["convergence_state"] = "open"
        return _snapshot(registry)
    snapshot = _converge_registry(reason="register")
    if snapshot.transition_state == "failed" and snapshot.active_owner_id is None:
        failure = registry.get("last_failure")
        raise RuntimeError(str(failure or "Nexus Web provider activation failed."))
    return snapshot


def _converge_registry(*, reason: str = "cold_start") -> ProviderRecoverySnapshot:
    """Elect the best compatible candidate and publish the bind decision."""

    assert_main_thread("ProviderRegistry", "converge")
    registry = _registry()
    snapshot = maybe_transition(reason=reason)
    target = _select_active_candidate(tuple(_candidates(registry).values()))
    target_owner = None if target is None else cast(str, target["owner_id"])
    active_owner = cast(str | None, registry.get("active_owner_id"))
    if target_owner is not None and active_owner == target_owner and snapshot.transition_state == "idle":
        registry["convergence_state"] = "converged"
    elif active_owner is not None and target_owner is not None and active_owner != target_owner:
        registry["convergence_state"] = "converged"
    return _snapshot(registry)


def has_registration_residual(*, owner_id: str | None = None) -> bool:
    """Return whether this copy still owns a published provider candidate."""

    owner = _owner_id_from_package() if owner_id is None else _normalize(owner_id, "owner_id")
    return owner in _candidates(_registry())


def preflight_unregister(*, owner_id: str | None = None) -> None:
    """Reject active-owner removal before the root panel is touched."""

    assert_main_thread("ProviderRegistry", "preflight_unregister")
    owner = _owner_id_from_package() if owner_id is None else _normalize(owner_id, "owner_id")
    registry = _registry()
    if registry.get("transition_state") not in {"idle", "failed"}:
        raise RuntimeError("Nexus Web provider cannot unregister during a transition.")
    if registry.get("active_owner_id") != owner or registry.get("extension_exiting"):
        return
    _select_active_candidate(tuple(value for key, value in _candidates(registry).items() if key != owner))
    foreign = tuple(lease for lease in list_client_leases() if lease.facade_owner_id != owner)
    if foreign:
        raise RuntimeError("Nexus Web active provider still serves clients owned by another package copy.")
    candidate = _candidate_for_owner(registry, owner)
    if candidate is not None and _candidate_has_native_responsibilities(candidate):
        raise RuntimeError("Nexus Web active provider still owns a live native operation.")


def unregister(*, owner_id: str | None = None) -> ProviderRecoverySnapshot:
    """Clean one copy, remove its candidate, and perform one final election."""

    assert_main_thread("ProviderRegistry", "unregister")
    owner = _owner_id_from_package() if owner_id is None else _normalize(owner_id, "owner_id")
    registry = _registry()
    if registry.get("extension_exiting"):  # Exiting: leave the provider state untouched so clients dispose quietly.
        return _snapshot(registry)
    preflight_unregister(owner_id=owner)
    candidate = _candidate_for_owner(registry, owner)
    if candidate is None:
        return _snapshot(registry)
    if registry.get("transition_state") == "failed" and not recover_failed_residual(registry):
        raise RuntimeError(str(registry.get("last_failure") or "Nexus Web failed provider residual remains."))

    registry["unregister_batch_owner_id"] = owner
    try:
        _cleanup_unregister_candidate(registry, candidate=candidate, owner_id=owner)
        if registry.get("active_owner_id") == owner:
            target = _select_active_candidate(
                tuple(value for key, value in _candidates(registry).items() if key != owner)
            )
            return _unregister_active_candidate(registry, owner_id=owner, target=target)
        _remove_candidate(registry, owner)
    finally:
        registry["unregister_batch_owner_id"] = None
    try:
        return _converge_registry(reason="unregister")
    except BuildIdentityError as exc:
        report_exception(
            "Provider", exc, "Provider removed; remaining election conflict.", throttle_key="Provider:identity"
        )
        return _snapshot(registry)


def _cleanup_unregister_candidate(
    registry: dict[str, object],
    *,
    candidate: dict[str, object],
    owner_id: str,
) -> None:
    endpoint = require_provider_endpoint(candidate.get("endpoint"))
    endpoint.cleanup_owner(None, None)
    remaining = tuple(lease for lease in list_client_leases() if lease.facade_owner_id == owner_id)
    blocked = bool(remaining)
    if not blocked and registry.get("active_owner_id") == owner_id:
        # Execution-state responsibilities belong to the active owner; a
        # passive candidate holds none, and probing them trips the
        # cross-owner identity guard in the sharing layer.
        blocked = endpoint.has_client_resources()
    if blocked:
        raise RuntimeError("Nexus Web provider unregister left local client resources active.")


def _unregister_active_candidate(
    registry: dict[str, object],
    *,
    owner_id: str,
    target: dict[str, object] | None,
) -> ProviderRecoverySnapshot:
    transition_provider(registry, current_owner=owner_id, target=target)
    if registry.get("transition_state") == "failed" or registry.get("active_owner_id") == owner_id:
        raise RuntimeError(str(registry.get("last_failure") or "Nexus Web provider unregister failed."))
    _remove_candidate(registry, owner_id)
    _refresh_availability(registry)
    return _snapshot(registry)


def _remove_candidate(registry: dict[str, object], owner_id: str) -> None:
    if _candidates(registry).pop(owner_id, None) is not None:
        registry["registry_revision"] = required_int(registry, "registry_revision") + 1


def recover(*, reason: str = "manual") -> ProviderRecoverySnapshot:
    """Explicitly retry a failed or waiting provider transition."""

    assert_main_thread("ProviderRegistry", "recover")
    registry = _registry()
    if registry.get("transition_state") == "failed" and not recover_stale_failed_residual(registry):
        return _snapshot(registry)
    return maybe_transition(reason=reason)


def maybe_transition(*, reason: str = "lease_change") -> ProviderRecoverySnapshot:
    """Elect once, preserving a live active owner while client work exists."""

    assert_main_thread("ProviderRegistry", "maybe_transition")
    registry = _registry()
    if registry.get("unregister_batch_owner_id") is not None:
        return _snapshot(registry)
    state = registry.get("transition_state")
    if state not in {"idle", "failed"}:
        return _snapshot(registry)
    target = _select_active_candidate(tuple(_candidates(registry).values()))
    registry["last_recovery_reason"] = _normalize(reason, "reason")
    if state == "failed" and not recover_stale_failed_residual(registry):
        _refresh_availability(registry)
        return _snapshot(registry)
    current_owner = cast(str | None, registry.get("active_owner_id"))
    target_owner = None if target is None else cast(str, target["owner_id"])
    if current_owner == target_owner:
        reset_block_watch(registry)
        _refresh_availability(registry)
        return _snapshot(registry)
    if target_owner is not None:
        reclaim_orphaned_leases(registry)
    if current_owner is not None and normal_transition_suppressed(registry, current_owner=current_owner, target=target):
        _refresh_availability(registry)
        return _snapshot(registry)
    # Only elections delegate; explicit unregister preserves its chosen target.
    if not resume_active_owner_transition(current_owner):
        transition_provider(registry, current_owner=current_owner, target=target)
    _refresh_availability(registry)
    return _snapshot(registry)


def require_current_provider() -> WebProviderHook:
    """Resolve exactly one committed active endpoint for a public call."""

    assert_main_thread("ProviderRegistry", "require_current_provider")
    registry = _registry()
    if registry.get("convergence_state") != "converged":
        raise WebRuntimeUnavailableError("Nexus Web provider candidates are still converging.")
    state = registry.get("transition_state")
    if state != "idle":
        reason = registry.get("last_failure")
        detail = reason if isinstance(reason, str) and reason else f"provider transition is {state}"
        raise WebRuntimeUnavailableError(f"Nexus Web is unavailable: {detail}.")
    owner_id = registry.get("active_owner_id")
    if not isinstance(owner_id, str):
        raise WebRuntimeUnavailableError("Nexus Web has no active provider.")
    candidate = _candidate_for_owner(registry, owner_id)
    if candidate is None or not _is_compatible_candidate(candidate):
        raise WebRuntimeUnavailableError("Nexus Web active provider endpoint is invalid.")
    return _hook_projection(candidate, service_epoch=required_int(registry, "service_epoch"))


def get_current_provider() -> WebProviderHook | None:
    """Return the active hook only while the registry is idle."""

    try:
        return require_current_provider()
    except WebRuntimeUnavailableError:
        return None


def registry_has_control_plane() -> bool:
    registry = _registry()
    return (
        bool(_candidates(registry))
        or registry.get("active_owner_id") is not None
        or registry.get("transition_state") != "idle"
    )


def describe_recovery_diagnostics() -> str:
    registry = _registry()
    watch = registry.get("election_block_watch")
    blocked = "none" if watch is None else str(cast(dict[str, object], watch).get("blockers"))
    return (
        f"WebProvider {election_diagnostics(tuple(_candidates(registry).values()), registry.get('active_owner_id'))} "
        f"active={registry.get('active_owner_id') or 'none'} providers={len(_candidates(registry))} "
        f"revision={registry.get('registry_revision')} "
        f"epoch={registry.get('service_epoch')} "
        f"transition={registry.get('transition_state')} "
        f"convergence={registry.get('convergence_state')} "
        f"reason={registry.get('last_recovery_reason')} "
        f"availability={registry.get('last_availability_status')} "
        f"blocked={blocked}"
    )


def _candidate_for_owner(registry: dict[str, object], owner_id: str) -> dict[str, object] | None:
    return candidate_metadata(_candidates(registry).get(owner_id))


def _candidate_has_native_responsibilities(candidate: dict[str, object]) -> bool:
    endpoint = require_provider_endpoint(candidate.get("endpoint"))
    value = call_provider_endpoint(endpoint, PROVIDER_HAS_NATIVE_RESPONSIBILITIES_OPERATION)
    if type(value) is not bool:
        raise RuntimeError("Nexus Web provider native responsibility state is invalid.")
    return value


def _hook_projection(candidate: dict[str, object], *, service_epoch: int) -> WebProviderHook:
    return WebProviderHook(
        owner_id=cast(str, candidate["owner_id"]),
        publisher_id=cast(str, candidate["publisher_id"]),
        runtime_root=cast(str, candidate["runtime_root"]),
        priority=cast(int, candidate["priority"]),
        service_epoch=service_epoch,
        release_version=cast(str, candidate["release_version"]),
        web_api_version=cast(str, candidate["web_api_version"]),
        web_protocol_version=cast(int, candidate["web_protocol_version"]),
        capability_abi=cast(int, candidate["capability_abi"]),
        capability_set=cast(tuple[str, ...], candidate["capability_set"]),
        endpoint=require_provider_endpoint(candidate.get("endpoint")),
    )


def _snapshot(registry: dict[str, object]) -> ProviderRecoverySnapshot:
    active_owner = cast(str | None, registry.get("active_owner_id"))
    active = None if active_owner is None else _candidate_for_owner(registry, active_owner)
    return ProviderRecoverySnapshot(
        active_owner_id=active_owner,
        active_publisher_id=None if active is None else cast(str, active["publisher_id"]),
        provider_count=len(_candidates(registry)),
        service_epoch=required_int(registry, "service_epoch"),
        reason=cast(str, registry["last_recovery_reason"]),
        availability_status=cast(str, registry["last_availability_status"]),
        transition_state=cast(str, registry["transition_state"]),
        registry_revision=required_int(registry, "registry_revision"),
    )


def _refresh_availability(registry: dict[str, object]) -> None:
    active_owner = registry.get("active_owner_id")
    if not isinstance(active_owner, str) or registry.get("transition_state") != "idle":
        registry["last_availability_status"] = "provider_unavailable"
        return
    candidate = _candidate_for_owner(registry, active_owner)
    if candidate is None:
        registry["last_availability_status"] = "provider_unavailable"
        return
    try:
        availability = _hook_projection(candidate, service_epoch=required_int(registry, "service_epoch")).call(
            "availability_probe"
        )
        registry["last_availability_status"] = str(getattr(availability, "status", "unknown"))
    except RECOVERABLE_EXCEPTIONS as exc:
        registry["last_availability_status"] = "probe_failed"
        report_exception("Provider", exc, "Provider availability probe failed.", throttle_key="Provider:availability")


def _normalize(value: str, label: str) -> str:
    normalized = str(value).strip()
    if not normalized or "\0" in normalized:
        raise RuntimeError(f"Nexus Web provider {label} is invalid.")
    return normalized


__all__ = [
    "describe_recovery_diagnostics",
    "get_current_provider",
    "has_registration_residual",
    "maybe_transition",
    "preflight_unregister",
    "recover",
    "register",
    "registry_has_control_plane",
    "require_current_provider",
    "unregister",
]
