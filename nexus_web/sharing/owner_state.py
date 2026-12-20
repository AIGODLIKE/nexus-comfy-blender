"""Owner- and generation-checked execution state slots."""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypeGuard, TypeVar, cast

from ..contracts.provider import (
    PROVIDER_REGISTRY_KEY,
    PROVIDER_REGISTRY_MARKER,
    PROVIDER_REGISTRY_SCHEMA,
    require_provider_int_field,
)
from ..contracts.thread_affinity import assert_main_thread
from ..identity.resolution import current_owner_id
from .store import process_control_table, process_execution_table, process_infrastructure_table, shared_slot_key

_T = TypeVar("_T")

_STATE_MARKER = "nexus_web.owned_state"
_CAPABILITY_MARKER = "nexus_web.owner_capability"
_transition_access_token: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "nexus_web_transition_access_token",
    default=None,
)


@contextmanager
def bind_transition_access(transition_token: str | None) -> Iterator[None]:
    """Authorize one owner-local lifecycle call to use transition state."""

    if transition_token is not None and (type(transition_token) is not str or not transition_token):
        raise RuntimeError("Nexus Web transition access token is invalid.")
    bound = _transition_access_token.set(transition_token)
    try:
        yield
    finally:
        _transition_access_token.reset(bound)


def _caller_owner_id() -> str:
    return current_owner_id(package_name=__package__, module_name=__name__)


def _provider_registry() -> dict[str, object] | None:
    value = process_control_table().get(PROVIDER_REGISTRY_KEY)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RuntimeError("Nexus Web provider control plane is invalid.")
    registry = cast(dict[str, object], value)
    if registry.get("marker") != PROVIDER_REGISTRY_MARKER or registry.get("schema_version") != PROVIDER_REGISTRY_SCHEMA:
        raise RuntimeError("Nexus Web provider control plane identity is invalid.")
    return registry


def _text_field(registry: dict[str, object], name: str) -> str | None:
    value = registry.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise RuntimeError(f"Nexus Web provider field is invalid: {name}.")
    return value


def _idle_execution_identity(registry: dict[str, object], owner_id: str) -> tuple[str, int, None]:
    active_owner_id = _text_field(registry, "active_owner_id")
    if active_owner_id != owner_id:
        raise RuntimeError("Nexus Web execution state belongs to another active provider.")
    return owner_id, require_provider_int_field(registry, "service_epoch"), None


def _transition_execution_identity(
    registry: dict[str, object], owner_id: str, transition_state: str | None
) -> tuple[str, int, str]:
    transition_token = _text_field(registry, "transition_token")
    if transition_token is None or _transition_access_token.get() != transition_token:
        raise RuntimeError("Nexus Web execution state requires the active provider transition token.")
    old_owner_id = _text_field(registry, "transition_old_owner_id")
    next_owner_id = _text_field(registry, "transition_next_owner_id")
    if transition_state == "quiescing" and old_owner_id == owner_id:
        return owner_id, require_provider_int_field(registry, "service_epoch"), transition_token
    if transition_state == "activating" and next_owner_id == owner_id:
        return owner_id, require_provider_int_field(registry, "tentative_service_epoch"), transition_token
    if transition_state == "failed" and _text_field(registry, "residual_owner_id") == owner_id:
        return owner_id, require_provider_int_field(registry, "residual_service_epoch"), transition_token
    raise RuntimeError("Nexus Web execution state is unavailable during provider transition.")


def _current_execution_identity() -> tuple[str, int, str | None]:
    owner_id = _caller_owner_id()
    registry = _provider_registry()
    if registry is None:
        raise RuntimeError("Nexus Web execution state requires an active provider control plane.")
    transition_state = _text_field(registry, "transition_state")
    if transition_state == "idle":
        return _idle_execution_identity(registry, owner_id)
    return _transition_execution_identity(registry, owner_id, transition_state)


def _is_nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _is_nonnegative_int(value: object) -> bool:
    return type(value) is int and value >= 0


def _is_positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _is_owned_record(value: object) -> TypeGuard[dict[str, object]]:
    if not isinstance(value, dict):
        return False
    record = cast(dict[object, object], value)
    transition_token = record.get("transition_token")
    return (
        record.get("marker") == _STATE_MARKER
        and _is_nonempty_text(record.get("owner_id"))
        and _is_nonnegative_int(record.get("service_epoch"))
        and _is_nonempty_text(record.get("state_kind"))
        and _is_positive_int(record.get("state_abi"))
        and (transition_token is None or _is_nonempty_text(transition_token))
        and "value" in record
    )


def _normalize_state_identity(state_kind: str, state_abi: int) -> tuple[str, int]:
    kind = state_kind.strip()
    if not kind:
        raise RuntimeError("Nexus Web owned state kind must be non-empty.")
    if type(state_abi) is not int or state_abi <= 0:
        raise RuntimeError("Nexus Web owned state ABI must be a positive integer.")
    return kind, state_abi


def get_or_create_owned_state(
    *,
    namespace: str,
    name: str,
    state_kind: str,
    state_abi: int,
    factory: Callable[[], _T],
) -> _T:
    """Return state only when caller owner, generation, kind, and ABI match."""

    owner_id, service_epoch, transition_token = _current_execution_identity()
    kind, abi = _normalize_state_identity(state_kind, state_abi)
    key = shared_slot_key(namespace, name)
    table = process_execution_table()
    raw = table.get(key)
    if raw is None:
        assert_main_thread("OwnedState", "create")
        value = factory()
        record: dict[str, object] = {
            "marker": _STATE_MARKER,
            "owner_id": owner_id,
            "service_epoch": service_epoch,
            "state_kind": kind,
            "state_abi": abi,
            "transition_token": transition_token,
            "value": value,
        }
        table.setdefault(key, record)
        raw = table[key]
    if not _is_owned_record(raw):
        raise RuntimeError(f"Nexus Web owned state slot is invalid: {key}.")
    if (
        raw["owner_id"] != owner_id
        or raw["service_epoch"] != service_epoch
        or raw["state_kind"] != kind
        or raw["state_abi"] != abi
    ):
        raise RuntimeError(f"Nexus Web owned state identity mismatch: {key}.")
    return cast(_T, raw["value"])


def get_owned_state(
    *,
    namespace: str,
    name: str,
    state_kind: str,
    state_abi: int,
) -> object | None:
    """Read an existing state slot with the same ownership checks."""

    owner_id, service_epoch, _transition_token = _current_execution_identity()
    kind, abi = _normalize_state_identity(state_kind, state_abi)
    key = shared_slot_key(namespace, name)
    raw = process_execution_table().get(key)
    if raw is None:
        return None
    if not _is_owned_record(raw):
        raise RuntimeError(f"Nexus Web owned state slot is invalid: {key}.")
    if (
        raw["owner_id"] != owner_id
        or raw["service_epoch"] != service_epoch
        or raw["state_kind"] != kind
        or raw["state_abi"] != abi
    ):
        raise RuntimeError(f"Nexus Web owned state identity mismatch: {key}.")
    return raw["value"]


def discard_owned_state(
    *,
    namespace: str,
    name: str,
    state_kind: str,
    state_abi: int,
    value: object,
) -> bool:
    """Conditionally remove one current-generation state value by identity."""

    assert_main_thread("OwnedState", "discard")
    owner_id, service_epoch, _transition_token = _current_execution_identity()
    kind, abi = _normalize_state_identity(state_kind, state_abi)
    key = shared_slot_key(namespace, name)
    table = process_execution_table()
    raw = table.get(key)
    if raw is None:
        return False
    if not _is_owned_record(raw):
        raise RuntimeError(f"Nexus Web owned state slot is invalid: {key}.")
    if (
        raw["owner_id"] != owner_id
        or raw["service_epoch"] != service_epoch
        or raw["state_kind"] != kind
        or raw["state_abi"] != abi
        or raw["value"] is not value
    ):
        return False
    table.pop(key)
    return True


def _validate_cleanup_identity(
    *, owner_id: str, service_epoch: int, transition_token: str, resource_label: str
) -> None:
    if type(owner_id) is not str or not owner_id:
        raise RuntimeError(f"Nexus Web {resource_label} owner is invalid.")
    if type(service_epoch) is not int or service_epoch < 0:
        raise RuntimeError(f"Nexus Web {resource_label} generation is invalid.")
    if type(transition_token) is not str or not transition_token:
        raise RuntimeError(f"Nexus Web {resource_label} transition token is invalid.")


def _require_transition_cleanup_owner(*, owner_id: str, transition_token: str, resource_label: str) -> None:
    registry = _provider_registry()
    if registry is None or registry.get("transition_token") != transition_token:
        raise RuntimeError(f"Nexus Web transition token does not own {resource_label} cleanup.")
    allowed_owners = {
        registry.get("transition_old_owner_id"),
        registry.get("transition_next_owner_id"),
    }
    if owner_id not in allowed_owners:
        raise RuntimeError(f"Nexus Web transition does not own the requested {resource_label} owner.")


def clear_owned_states(*, owner_id: str, service_epoch: int, transition_token: str) -> tuple[str, ...]:
    """Delete only the transition-owned generation and return removed keys."""

    assert_main_thread("OwnedState", "clear_owner")
    _validate_cleanup_identity(
        owner_id=owner_id,
        service_epoch=service_epoch,
        transition_token=transition_token,
        resource_label="execution-state",
    )
    _require_transition_cleanup_owner(
        owner_id=owner_id,
        transition_token=transition_token,
        resource_label="execution-state",
    )
    table = process_execution_table()
    removed: list[str] = []
    for key, value in tuple(table.items()):
        if not _is_owned_record(value):
            raise RuntimeError(f"Nexus Web owned state slot is invalid: {key}.")
        if value["owner_id"] == owner_id and value["service_epoch"] == service_epoch:
            table.pop(key)
            removed.append(key)
    return tuple(removed)


def list_owned_state_metadata() -> tuple[tuple[str, str, int, str, int], ...]:
    """Return neutral diagnostics without exposing executable values."""

    rows: list[tuple[str, str, int, str, int]] = []
    for key, value in process_execution_table().items():
        if not _is_owned_record(value):
            raise RuntimeError(f"Nexus Web owned state slot is invalid: {key}.")
        rows.append(
            (
                key,
                cast(str, value["owner_id"]),
                cast(int, value["service_epoch"]),
                cast(str, value["state_kind"]),
                cast(int, value["state_abi"]),
            )
        )
    return tuple(sorted(rows))


def publish_owner_capability(
    *, namespace: str, name: str, capability_abi: int, capability: Callable[..., object]
) -> object:
    """Publish one replaceable owner-neutral trampoline target."""

    assert_main_thread("OwnedState", "publish_capability")
    if not callable(capability) or type(capability_abi) is not int or capability_abi <= 0:
        raise RuntimeError("Nexus Web owner capability is invalid.")
    owner_id, service_epoch, _transition_token = _current_execution_identity()
    table = process_infrastructure_table()
    key = shared_slot_key(namespace, name)
    existing = table.get(key)
    if existing is not None:
        if not isinstance(existing, dict):
            raise RuntimeError("Nexus Web owner capability slot is invalid.")
        current = cast(dict[str, object], existing)
        if (
            current.get("marker") != _CAPABILITY_MARKER
            or current.get("owner_id") != owner_id
            or current.get("service_epoch") != service_epoch
            or current.get("capability_abi") != capability_abi
        ):
            raise RuntimeError("Nexus Web owner capability slot belongs to another identity.")
    record: dict[str, object] = {
        "marker": _CAPABILITY_MARKER,
        "owner_id": owner_id,
        "service_epoch": service_epoch,
        "capability_abi": capability_abi,
        "capability": capability,
    }
    table[key] = record
    return capability


def get_owner_capability(*, namespace: str, name: str, capability_abi: int) -> Callable[..., object] | None:
    """Resolve only the committed active owner's current capability."""

    registry = _provider_registry()
    if registry is None or registry.get("transition_state") != "idle":
        return None
    active_owner = registry.get("active_owner_id")
    service_epoch = registry.get("service_epoch")
    if not isinstance(active_owner, str) or not isinstance(service_epoch, int) or isinstance(service_epoch, bool):
        return None
    raw = process_infrastructure_table().get(shared_slot_key(namespace, name))
    if not isinstance(raw, dict):
        return None
    record = cast(dict[str, object], raw)
    capability = record.get("capability")
    if (
        record.get("marker") != _CAPABILITY_MARKER
        or record.get("owner_id") != active_owner
        or record.get("service_epoch") != service_epoch
        or record.get("capability_abi") != capability_abi
        or not callable(capability)
    ):
        return None
    return capability


def discard_owner_capability(
    *, namespace: str, name: str, capability_abi: int, capability: Callable[..., object]
) -> bool:
    """Conditionally revoke only the publishing owner generation's binding."""

    assert_main_thread("OwnedState", "discard_capability")
    owner_id, service_epoch, _transition_token = _current_execution_identity()
    table = process_infrastructure_table()
    key = shared_slot_key(namespace, name)
    raw = table.get(key)
    if not isinstance(raw, dict):
        return False
    record = cast(dict[str, object], raw)
    if (
        record.get("marker") != _CAPABILITY_MARKER
        or record.get("owner_id") != owner_id
        or record.get("service_epoch") != service_epoch
        or record.get("capability_abi") != capability_abi
        or record.get("capability") is not capability
    ):
        return False
    table.pop(key)
    return True


def revoke_owner_capabilities(*, owner_id: str, service_epoch: int, transition_token: str) -> tuple[str, ...]:
    """Revoke every trampoline target before stopping an old owner."""

    assert_main_thread("OwnedState", "revoke_capabilities")
    _validate_cleanup_identity(
        owner_id=owner_id,
        service_epoch=service_epoch,
        transition_token=transition_token,
        resource_label="capability",
    )
    _require_transition_cleanup_owner(
        owner_id=owner_id,
        transition_token=transition_token,
        resource_label="capability",
    )
    table = process_infrastructure_table()
    removed: list[str] = []
    for key, raw in tuple(table.items()):
        if not isinstance(raw, dict):
            continue
        record = cast(dict[str, object], raw)
        if (
            record.get("marker") == _CAPABILITY_MARKER
            and record.get("owner_id") == owner_id
            and record.get("service_epoch") == service_epoch
        ):
            table.pop(key)
            removed.append(key)
    return tuple(removed)


__all__ = [
    "bind_transition_access",
    "clear_owned_states",
    "discard_owned_state",
    "discard_owner_capability",
    "get_or_create_owned_state",
    "get_owner_capability",
    "get_owned_state",
    "list_owned_state_metadata",
    "publish_owner_capability",
    "revoke_owner_capabilities",
]
