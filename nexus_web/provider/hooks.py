"""Validated provider endpoints and caller-copy projections."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Protocol, TypeGuard, cast

from ..contracts.provider import PROVIDER_ENDPOINT_ABI
from .codec import decode_neutral, encode_neutral, raise_decoded_error

ProviderOperation = str
ProviderEnvelope = tuple[str, object]


class ProviderInvoke(Protocol):
    def __call__(self, operation: ProviderOperation, payload: object) -> ProviderEnvelope: ...


class ProviderActivateHost(Protocol):
    def __call__(self, service_epoch: int, transition_token: str) -> None: ...


class ProviderDeactivateHost(Protocol):
    def __call__(self, transition_token: str) -> None: ...


class ProviderCleanupOwner(Protocol):
    def __call__(self, client_instance_id: str | None, transition_token: str | None) -> None: ...


class ProviderHasResources(Protocol):
    def __call__(self) -> bool: ...


class _ProviderEndpointCandidate(Protocol):
    __nexus_web_provider_endpoint__: object
    __nexus_web_provider_endpoint_schema__: object
    endpoint_abi: object
    invoke: object
    activate_host: object
    deactivate_host: object
    cleanup_owner: object
    has_client_resources: object


@dataclass(frozen=True, slots=True)
class ProviderEndpoint:
    """Owner-local execution capabilities stored behind neutral metadata."""

    __nexus_web_provider_endpoint__: ClassVar[bool] = True
    __nexus_web_provider_endpoint_schema__: ClassVar[int] = 1

    endpoint_abi: int
    invoke: ProviderInvoke
    activate_host: ProviderActivateHost
    deactivate_host: ProviderDeactivateHost
    cleanup_owner: ProviderCleanupOwner
    has_client_resources: ProviderHasResources


def coerce_provider_endpoint(value: object) -> ProviderEndpoint | None:
    """Structurally validate an endpoint from another installed copy."""

    try:
        candidate = cast(_ProviderEndpointCandidate, value)
        endpoint_abi = candidate.endpoint_abi
        if (
            candidate.__nexus_web_provider_endpoint__ is not True
            or candidate.__nexus_web_provider_endpoint_schema__ != 1
            or not isinstance(endpoint_abi, int)
            or isinstance(endpoint_abi, bool)
            or endpoint_abi != PROVIDER_ENDPOINT_ABI
            or not callable(candidate.invoke)
            or not callable(candidate.activate_host)
            or not callable(candidate.deactivate_host)
            or not callable(candidate.cleanup_owner)
            or not callable(candidate.has_client_resources)
        ):
            return None
        return ProviderEndpoint(
            endpoint_abi=endpoint_abi,
            invoke=cast(ProviderInvoke, candidate.invoke),
            activate_host=cast(ProviderActivateHost, candidate.activate_host),
            deactivate_host=cast(ProviderDeactivateHost, candidate.deactivate_host),
            cleanup_owner=cast(ProviderCleanupOwner, candidate.cleanup_owner),
            has_client_resources=cast(ProviderHasResources, candidate.has_client_resources),
        )
    except AttributeError:
        return None


def require_provider_endpoint(value: object) -> ProviderEndpoint:
    """Return one compatible endpoint or reject the stored provider candidate."""

    endpoint = coerce_provider_endpoint(value)
    if endpoint is None:
        raise RuntimeError("Nexus Web provider endpoint is incompatible.")
    return endpoint


@dataclass(frozen=True, slots=True)
class WebProviderHook:
    """Caller-copy projection of the committed active provider generation."""

    owner_id: str
    publisher_id: str
    runtime_root: str
    priority: int
    service_epoch: int
    release_version: str
    web_api_version: str
    web_protocol_version: int
    capability_abi: int
    capability_set: tuple[str, ...]
    endpoint: ProviderEndpoint

    def call(self, operation: ProviderOperation, payload: object = ()) -> object:
        """Invoke one validated operation and rebuild the result locally."""

        return call_provider_endpoint(self.endpoint, operation, payload)


def call_provider_endpoint(endpoint: ProviderEndpoint, operation: ProviderOperation, payload: object = ()) -> object:
    """Invoke one validated endpoint without constructing a public hook projection."""

    envelope = endpoint.invoke(operation, encode_neutral(payload))
    if not _is_envelope(envelope):
        raise RuntimeError("Nexus Web provider returned an invalid result envelope.")
    status, result = envelope
    if status == "error":
        raise_decoded_error(result)
    return decode_neutral(result)


def _is_envelope(value: object) -> TypeGuard[ProviderEnvelope]:
    if not isinstance(value, tuple):
        return False
    items = cast(tuple[object, ...], value)
    return len(items) == 2 and items[0] in {"ok", "error"}


@dataclass(frozen=True, slots=True)
class ProviderRecoverySnapshot:
    """Neutral provider transition result projected into the caller copy."""

    active_owner_id: str | None
    active_publisher_id: str | None
    provider_count: int
    service_epoch: int
    reason: str
    availability_status: str
    transition_state: str = "idle"
    registry_revision: int = 0


def candidate_metadata(value: object) -> dict[str, object] | None:
    """Validate one neutral registry candidate without accepting legacy shapes."""

    if not isinstance(value, dict):
        return None
    candidate = cast(dict[str, object], value)
    if not _candidate_identity_is_valid(candidate) or not _candidate_capabilities_are_valid(candidate):
        return None
    return candidate


def _candidate_identity_is_valid(candidate: dict[str, object]) -> bool:
    required_text = ("owner_id", "publisher_id", "runtime_root", "release_version", "web_api_version")
    if any(not isinstance(candidate.get(field), str) or not candidate[field] for field in required_text):
        return False
    for field in ("priority", "web_protocol_version", "capability_abi"):
        if not isinstance(candidate.get(field), int) or isinstance(candidate[field], bool):
            return False
    return cast(int, candidate["web_protocol_version"]) > 0 and cast(int, candidate["capability_abi"]) > 0


def _candidate_capabilities_are_valid(candidate: dict[str, object]) -> bool:
    capabilities = candidate.get("capability_set")
    if not isinstance(capabilities, tuple):
        return False
    capability_items = cast(tuple[object, ...], capabilities)
    if not all(isinstance(item, str) and bool(item) for item in capability_items):
        return False
    return len(set(capability_items)) == len(capability_items)


__all__ = [
    "ProviderEndpoint",
    "ProviderEnvelope",
    "ProviderInvoke",
    "ProviderOperation",
    "ProviderRecoverySnapshot",
    "WebProviderHook",
    "call_provider_endpoint",
    "candidate_metadata",
    "coerce_provider_endpoint",
]
