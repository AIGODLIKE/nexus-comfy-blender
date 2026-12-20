"""Validated caller-owned callback capabilities used by the active provider."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar, Protocol, cast

from ..contracts.client_context import WebClientContextLike, bind_client_context
from ..contracts.errors import RECOVERABLE_EXCEPTIONS
from ..public import WebTakenResource
from .codec import decode_neutral, encode_error, encode_neutral, raise_decoded_error
from .hooks import ProviderEnvelope

_CALLBACK_ABI = 1


class _CallbackCandidate(Protocol):
    __nexus_web_callback_capability__: object
    callback_abi: object
    client_instance_id: object
    callback_kind: object
    invoke: Callable[[object], ProviderEnvelope]


class _OpaqueCandidate(Protocol):
    __nexus_web_opaque_capability__: object
    callback_abi: object
    client_instance_id: object
    value_kind: object
    value: object


class _ActionResourceCandidate(Protocol):
    __nexus_web_action_resource_capability__: object
    callback_abi: object
    client_instance_id: object
    invoke: Callable[[object], ProviderEnvelope]


@dataclass(frozen=True, slots=True)
class ProviderCallbackCapability:
    """A callable that always re-enters the facade copy and its context."""

    __nexus_web_callback_capability__: ClassVar[bool] = True

    callback_abi: int
    client_instance_id: str
    callback_kind: str
    invoke: Callable[[object], ProviderEnvelope]


@dataclass(frozen=True, slots=True)
class ProviderOpaqueCapability:
    """Transient carrier for an explicitly supported Blender-owned object."""

    __nexus_web_opaque_capability__: ClassVar[bool] = True

    callback_abi: int
    client_instance_id: str
    value_kind: str
    value: object


@dataclass(frozen=True, slots=True)
class ProviderActionResourceCapability:
    """Provider-owned action resource operation exposed as a neutral call."""

    __nexus_web_action_resource_capability__: ClassVar[bool] = True

    callback_abi: int
    client_instance_id: str
    invoke: Callable[[object], ProviderEnvelope]

    def take(self, resource_id: str) -> WebTakenResource:
        return _take_action_resource(cast(_ActionResourceCandidate, self), resource_id)


@dataclass(frozen=True, slots=True)
class ProviderActionResourceProxy:
    """Caller-local public resource shape backed by the provider capability."""

    _capability: object

    def take(self, resource_id: str) -> WebTakenResource:
        candidate = _validated_action_resource_capability(self._capability)
        return _take_action_resource(candidate, resource_id)


def _take_action_resource(capability: _ActionResourceCandidate, resource_id: str) -> WebTakenResource:
    envelope = capability.invoke(encode_neutral((resource_id,)))
    if len(envelope) != 2 or envelope[0] not in {"ok", "error"}:
        raise RuntimeError("Nexus Web action resource returned an invalid envelope.")
    if envelope[0] == "error":
        raise_decoded_error(envelope[1])
    result = decode_neutral(envelope[1])
    if not isinstance(result, WebTakenResource):
        raise RuntimeError("Nexus Web action resource returned an invalid result.")
    return result


def create_callback_capability(
    *,
    callback_kind: str,
    client_context: WebClientContextLike,
    callback: Callable[..., object],
    require_open: Callable[[], None] | None = None,
) -> ProviderCallbackCapability:
    """Wrap a local plugin callback behind neutral argument/result payloads."""

    kind = callback_kind.strip()
    if not kind or not callable(callback):
        raise RuntimeError("Nexus Web callback capability input is invalid.")

    def invoke(payload: object) -> ProviderEnvelope:
        try:
            client_context.require_active(operation=f"invoke WebUI {kind} callback")
            from ..sharing import get_client_lease

            lease = get_client_lease(client_context.scope_key)
            if (
                lease is None
                or lease.client_instance_id != client_context.client_instance_id
                or lease.state != "active"
            ):
                raise RuntimeError("Nexus Web callback client lease is unavailable.")
            decoded = decode_neutral(payload)
            if not isinstance(decoded, tuple):
                raise RuntimeError("Nexus Web callback arguments are invalid.")
            with bind_client_context(client_context):
                if require_open is not None:
                    require_open()
                result = callback(*decoded)
            return ("ok", encode_neutral(result))
        except RECOVERABLE_EXCEPTIONS as exc:
            error = exc if isinstance(exc, RuntimeError) else RuntimeError(str(exc))
            return ("error", encode_error(error))

    return ProviderCallbackCapability(
        callback_abi=_CALLBACK_ABI,
        client_instance_id=client_context.client_instance_id,
        callback_kind=kind,
        invoke=invoke,
    )


def _callback_candidate(value: object) -> _CallbackCandidate | None:
    try:
        candidate = cast(_CallbackCandidate, value)
        valid = (
            candidate.__nexus_web_callback_capability__ is True
            and candidate.callback_abi == _CALLBACK_ABI
            and not isinstance(candidate.callback_abi, bool)
            and isinstance(candidate.client_instance_id, str)
            and bool(candidate.client_instance_id)
            and isinstance(candidate.callback_kind, str)
            and bool(candidate.callback_kind)
            and callable(candidate.invoke)
        )
    except AttributeError:
        return None
    return candidate if valid else None


def require_callback_capability(
    value: object,
    *,
    client_instance_id: str,
    callback_kind: str,
) -> _CallbackCandidate:
    """Require one callback to belong to the registering client and role."""

    candidate = _callback_candidate(value)
    if candidate is None:
        raise RuntimeError("Nexus Web callback capability is invalid.")
    if candidate.client_instance_id != client_instance_id or candidate.callback_kind != callback_kind:
        raise RuntimeError("Nexus Web callback capability identity is invalid.")
    return candidate


def create_opaque_capability(
    *, client_context: WebClientContextLike, value_kind: str, value: object | None
) -> ProviderOpaqueCapability | None:
    if value is None:
        return None
    kind = value_kind.strip()
    if not kind:
        raise RuntimeError("Nexus Web opaque value kind must be non-empty.")
    return ProviderOpaqueCapability(
        callback_abi=_CALLBACK_ABI,
        client_instance_id=client_context.client_instance_id,
        value_kind=kind,
        value=value,
    )


def create_action_resource_capability(*, client_instance_id: str, resource: object) -> ProviderActionResourceCapability:
    take = getattr(resource, "take", None)
    if not callable(take):
        raise RuntimeError("Nexus Web action resource is invalid.")

    def invoke(payload: object) -> ProviderEnvelope:
        try:
            from ..sharing import list_client_leases

            if not any(
                lease.client_instance_id == client_instance_id and lease.state == "active"
                for lease in list_client_leases()
            ):
                raise RuntimeError("Nexus Web action resource client lease is unavailable.")
            decoded = decode_neutral(payload)
            if not isinstance(decoded, tuple):
                raise RuntimeError("Nexus Web action resource request is invalid.")
            items = cast(tuple[object, ...], decoded)
            if len(items) != 1 or not isinstance(items[0], str):
                raise RuntimeError("Nexus Web action resource request is invalid.")
            return ("ok", encode_neutral(take(items[0])))
        except RECOVERABLE_EXCEPTIONS as exc:
            error = exc if isinstance(exc, RuntimeError) else RuntimeError(str(exc))
            return ("error", encode_error(error))

    return ProviderActionResourceCapability(
        callback_abi=_CALLBACK_ABI,
        client_instance_id=client_instance_id,
        invoke=invoke,
    )


def action_resource_proxy(capability: object) -> ProviderActionResourceProxy:
    _validated_action_resource_capability(capability)
    return ProviderActionResourceProxy(capability)


def _validated_action_resource_capability(capability: object) -> _ActionResourceCandidate:
    try:
        candidate = cast(_ActionResourceCandidate, capability)
        valid = (
            candidate.__nexus_web_action_resource_capability__ is True
            and candidate.callback_abi == _CALLBACK_ABI
            and not isinstance(candidate.callback_abi, bool)
            and isinstance(candidate.client_instance_id, str)
            and bool(candidate.client_instance_id)
            and callable(candidate.invoke)
        )
    except AttributeError as exc:
        raise RuntimeError("Nexus Web action resource capability is invalid.") from exc
    if not valid:
        raise RuntimeError("Nexus Web action resource capability is invalid.")
    return candidate


def unwrap_opaque_capability(value: object, *, client_instance_id: str, value_kind: str) -> object | None:
    if value is None:
        return None
    try:
        candidate = cast(_OpaqueCandidate, value)
        marker = candidate.__nexus_web_opaque_capability__
        abi = candidate.callback_abi
        owner = candidate.client_instance_id
        kind = candidate.value_kind
        payload = candidate.value
    except AttributeError as exc:
        raise RuntimeError("Nexus Web opaque value capability is invalid.") from exc
    if (
        marker is not True
        or abi != _CALLBACK_ABI
        or isinstance(abi, bool)
        or owner != client_instance_id
        or kind != value_kind
    ):
        raise RuntimeError("Nexus Web opaque value capability identity is invalid.")
    return payload


def invoke_callback_capability(
    capability: object,
    *args: object,
    client_instance_id: str,
    callback_kind: str,
) -> object:
    """Invoke a structurally validated capability and decode its result."""

    candidate = require_callback_capability(
        capability,
        client_instance_id=client_instance_id,
        callback_kind=callback_kind,
    )
    envelope = candidate.invoke(encode_neutral(tuple(args)))
    if len(envelope) != 2 or envelope[0] not in {"ok", "error"}:
        raise RuntimeError("Nexus Web callback returned an invalid envelope.")
    if envelope[0] == "error":
        raise_decoded_error(envelope[1])
    return decode_neutral(envelope[1])


__all__ = [
    "ProviderActionResourceCapability",
    "ProviderActionResourceProxy",
    "ProviderCallbackCapability",
    "ProviderOpaqueCapability",
    "action_resource_proxy",
    "create_action_resource_capability",
    "create_callback_capability",
    "create_opaque_capability",
    "invoke_callback_capability",
    "require_callback_capability",
    "unwrap_opaque_capability",
]
