"""State provider registry and canonical query helpers for the WebUI bridge."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Final, Protocol, TypeGuard, cast

from ....contracts.client_context import (
    WebClientContextLike,
    bind_client_context,
    client_scope_key,
)
from ....contracts.errors import ignore_exception
from ....contracts.json import JSONValue
from ....identity.resolution import shared_namespace
from ....public import (
    WebStateContext,
    WebStateFieldSchema,
    WebStateHandler,
    WebStateQuery,
    WebStateSensitivity,
    WebStateShape,
)
from ....sharing import get_or_create_owned_state
from ..protocol_base import WebUIErrorCode, WebUIProtocolError, new_debug_id, validate_json_value
from .provider_context import StateProviderContext, bind_state_provider_context
from .query import (
    canonical_key,
    describe_provider,
    finalize_provider_schema,
    normalize_field_schema,
    normalize_limit,
    normalize_permissions,
    normalize_query,
    normalize_query_keys,
    normalize_query_list_limits,
    project_provider_result,
    validate_plugin_state_key,
    validate_sensitivity,
    validate_shape,
    validate_state_key,
)
from .types import CanonicalStateQuery, RegisteredState, StateSnapshotResult

_WEBUI_STATE_NAMESPACE = shared_namespace("webui")
_WEBUI_STATE_REGISTRY_NAME = "state_registry"
_BUILTIN_STATE_PREFIX = "blender."
_PLUGIN_STATE_PREFIX = "plugin."
_BUILTIN_STATE_KEY_RE = re.compile(r"^blender\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$")
# Plugin state providers are user callback code: convert Exception subclasses to
# provider_failed, but let BaseException control-flow interrupts propagate.
_USER_STATE_EXCEPTIONS: Final[tuple[type[Exception], ...]] = (Exception,)


class _ContextManagerLike(Protocol):
    def __enter__(self) -> object: ...

    def __exit__(
        self,
        typ: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...


@dataclass(frozen=True, slots=True)
class StateProviderSchema:
    """Declarative schema shared by plugin and builtin state providers."""

    shape: WebStateShape = "item"
    fields: Mapping[str, WebStateFieldSchema] | None = None
    default_fields: tuple[str, ...] = ()
    filterable: tuple[str, ...] = ()
    sortable: tuple[str, ...] = ()
    default_limit: int | None = None
    max_limit: int | None = None
    permissions: tuple[str, ...] = ("nexus_web.state.plugin.read",)
    sensitivity: WebStateSensitivity = "safe_metadata"


@dataclass(frozen=True, slots=True)
class BuiltinStateQuerySchema:
    """Query contract owned only by builtin state providers."""

    query_keys: tuple[str, ...] = ()
    required_query_any: tuple[str, ...] = ()
    max_query_list_lengths: Mapping[str, int] | None = None


DEFAULT_STATE_PROVIDER_SCHEMA: Final = StateProviderSchema()
DEFAULT_BUILTIN_STATE_QUERY_SCHEMA: Final = BuiltinStateQuerySchema()


def register_state_provider(
    *,
    client_context: WebClientContextLike,
    key: str,
    handler: WebStateHandler,
    schema: StateProviderSchema,
) -> RegisteredState:
    """Register one plugin-owned state provider."""

    state_key = validate_plugin_state_key(key)
    provider = RegisteredState(
        scope="client",
        client_context=client_context,
        key=state_key,
        handler=handler,
        shape=validate_shape(schema.shape),
        fields=normalize_field_schema(schema.fields),
        default_fields=(),
        filterable=(),
        sortable=(),
        default_limit=normalize_limit(schema.default_limit, label="default_limit"),
        max_limit=normalize_limit(schema.max_limit, label="max_limit"),
        query_keys=(),
        required_query_any=(),
        max_query_list_lengths={},
        permissions=normalize_permissions(schema.permissions),
        sensitivity=validate_sensitivity(schema.sensitivity),
    )
    provider = finalize_provider_schema(
        provider,
        default_fields=schema.default_fields,
        filterable=schema.filterable,
        sortable=schema.sortable,
    )
    if (
        provider.max_limit is not None
        and provider.default_limit is not None
        and provider.default_limit > provider.max_limit
    ):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state default_limit exceeds max_limit.")
    states = _states_for_client(client_context.scope_key)
    if state_key in states:
        raise WebUIProtocolError(
            WebUIErrorCode.DUPLICATE_REGISTRATION,
            f"WebUI state is already registered: {state_key}.",
        )
    states[state_key] = provider
    return provider


def register_builtin_state_provider(
    *,
    key: str,
    handler: WebStateHandler,
    schema: StateProviderSchema,
    query: BuiltinStateQuerySchema = DEFAULT_BUILTIN_STATE_QUERY_SCHEMA,
    replace_existing: bool = False,
) -> RegisteredState:
    """Register one host-owned builtin state provider."""

    state_key = validate_builtin_state_key(key)
    normalized_query_keys = normalize_query_keys(query.query_keys, label="query_keys")
    normalized_required_query_any = normalize_query_keys(query.required_query_any, label="required_query_any")
    if any(key not in normalized_query_keys for key in normalized_required_query_any):
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            "WebUI state required_query_any keys must be declared query_keys.",
        )
    provider = RegisteredState(
        scope="builtin",
        client_context=None,
        key=state_key,
        handler=handler,
        shape=validate_shape(schema.shape),
        fields=normalize_field_schema(schema.fields),
        default_fields=(),
        filterable=(),
        sortable=(),
        default_limit=normalize_limit(schema.default_limit, label="default_limit"),
        max_limit=normalize_limit(schema.max_limit, label="max_limit"),
        query_keys=normalized_query_keys,
        required_query_any=normalized_required_query_any,
        max_query_list_lengths=normalize_query_list_limits(
            query.max_query_list_lengths,
            query_keys=normalized_query_keys,
        ),
        permissions=normalize_permissions(schema.permissions),
        sensitivity=validate_sensitivity(schema.sensitivity),
    )
    provider = finalize_provider_schema(
        provider,
        default_fields=schema.default_fields,
        filterable=schema.filterable,
        sortable=schema.sortable,
    )
    if (
        provider.max_limit is not None
        and provider.default_limit is not None
        and provider.default_limit > provider.max_limit
    ):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state default_limit exceeds max_limit.")
    states = _builtin_states()
    if state_key in states and not replace_existing:
        raise WebUIProtocolError(
            WebUIErrorCode.DUPLICATE_REGISTRATION,
            f"WebUI builtin state is already registered: {state_key}.",
        )
    states[state_key] = provider
    return provider


def remove_state_provider(*, scope_key: str, key: str) -> None:
    """Remove one plugin-owned state provider, if present."""

    state_key = validate_plugin_state_key(key)
    _states_for_client(scope_key).pop(state_key, None)


def discard_client_state_providers(*, scope_key: str) -> None:
    """Discard all state providers registered by one plugin client."""

    _store_section("states").pop(scope_key, None)


def discard_builtin_state_providers() -> None:
    """Discard every host-owned builtin state provider."""

    _store()["builtin_states"] = {}


def canonicalize_state_query(
    key: str,
    query: JSONValue = None,
    *,
    plugin_id: str,
    client_key: str,
) -> CanonicalStateQuery:
    """Return the host-canonical form for one state key and query."""

    provider = _require_state_provider(plugin_id=plugin_id, client_key=client_key, key=key)
    state_query = normalize_query(provider, query)
    canonical_query = dict(state_query.raw)
    query_key = canonical_key(provider.key, canonical_query)
    return CanonicalStateQuery(
        key=provider.key,
        query=canonical_query,
        canonical_key=query_key,
        provider=provider,
        state_query=state_query,
    )


def get_state_snapshot(
    key: str,
    query: JSONValue = None,
    *,
    plugin_id: str,
    client_key: str,
    origin: str,
    window_key: str | None,
    snapshot_revision: int = 1,
    allow_missing_result: bool = False,
    provider_context: StateProviderContext | None = None,
) -> StateSnapshotResult:
    """Return one provider snapshot for the canonical state query."""

    canonical = canonicalize_state_query(
        key,
        query,
        plugin_id=plugin_id,
        client_key=client_key,
    )
    raw_result: JSONValue
    try:
        raw_result = _call_provider(
            canonical.provider,
            query=canonical.state_query,
            context=WebStateContext(origin=origin, window_key=window_key),
            provider_context=provider_context,
        )
    except WebUIProtocolError as exc:
        if allow_missing_result and canonical.provider.shape == "item" and exc.code == WebUIErrorCode.STATE_NOT_FOUND:
            raw_result = cast(JSONValue, {"item": None})
        else:
            raise
    projected = project_provider_result(canonical.provider, raw_result, canonical.state_query)
    snapshot: dict[str, JSONValue] = {"snapshotRevision": snapshot_revision}
    snapshot.update(projected)
    return StateSnapshotResult(canonical_key=canonical.canonical_key, snapshot=snapshot)


def describe_state(
    key: str | None = None,
    *,
    plugin_id: str,
    client_key: str,
) -> dict[str, JSONValue]:
    """Return describe schemas for registered state providers."""

    providers = _state_providers_for_scope(plugin_id=plugin_id, client_key=client_key)
    state_key = None if key is None else _validate_state_key_for_lookup(key)
    states: list[JSONValue] = []
    for provider in providers:
        if state_key is not None and provider.key != state_key:
            continue
        states.append(describe_provider(provider))
    if state_key is not None and not states:
        raise WebUIProtocolError(WebUIErrorCode.STATE_NOT_FOUND, "WebUI state key is not registered.")
    return {"states": states}


def _require_state_provider(*, plugin_id: str, client_key: str, key: str) -> RegisteredState:
    state_key = _validate_state_key_for_lookup(key)
    if state_key.startswith(_PLUGIN_STATE_PREFIX):
        scope_key = client_scope_key(plugin_id, client_key)
        provider = _states_for_client(scope_key).get(state_key)
        if not _is_registered_state(provider):
            raise WebUIProtocolError(WebUIErrorCode.STATE_NOT_FOUND, "WebUI state key is not registered.")
        if (
            provider.scope != "client"
            or provider.client_context is None
            or provider.client_context.scope_key != scope_key
            or provider.client_context.plugin_id != plugin_id
        ):
            raise WebUIProtocolError(WebUIErrorCode.STATE_NOT_FOUND, "WebUI state key is not registered.")
        try:
            provider.client_context.require_active(operation=f"read WebUI state '{state_key}'")
        except RuntimeError as exc:
            raise WebUIProtocolError(
                WebUIErrorCode.SESSION_CLOSED, "WebUI state provider is no longer active."
            ) from exc
        return provider
    provider = _builtin_states().get(state_key)
    if not _is_registered_state(provider):
        raise WebUIProtocolError(WebUIErrorCode.STATE_NOT_FOUND, "WebUI state key is not registered.")
    if provider.scope != "builtin" or provider.client_context is not None:
        raise WebUIProtocolError(WebUIErrorCode.STATE_NOT_FOUND, "WebUI state key is not registered.")
    return provider


def _state_providers_for_scope(*, plugin_id: str, client_key: str) -> tuple[RegisteredState, ...]:
    scope_key = client_scope_key(plugin_id, client_key)
    providers = [provider for provider in _states_for_client(scope_key).values() if _is_registered_state(provider)]
    providers.extend(provider for provider in _builtin_states().values() if _is_registered_state(provider))
    return tuple(sorted(providers, key=lambda provider: provider.key))


def _call_provider(
    provider: RegisteredState,
    *,
    query: WebStateQuery,
    context: WebStateContext,
    provider_context: StateProviderContext | None,
) -> JSONValue:
    try:
        with bind_state_provider_context(provider_context):
            if provider.client_context is None:
                return validate_json_value(provider.handler(query, context))
            provider.client_context.require_active(operation=f"execute WebUI state '{provider.key}'")
            with _bind_client_context(provider.client_context):
                return validate_json_value(provider.handler(query, context))
    except WebUIProtocolError:
        raise
    except _USER_STATE_EXCEPTIONS as exc:
        debug_id = new_debug_id()
        ignore_exception(
            "WebUIBridge",
            exc,
            f"state provider failed ({debug_id})",
            throttle_key=f"WebUIBridge:state_provider:{provider.key}",
        )
        raise WebUIProtocolError(WebUIErrorCode.PROVIDER_FAILED, "WebUI state provider failed.") from exc


def _store() -> dict[str, object]:
    raw = get_or_create_owned_state(
        namespace=_WEBUI_STATE_NAMESPACE,
        name=_WEBUI_STATE_REGISTRY_NAME,
        state_kind="runtime.webui.state_registry",
        state_abi=1,
        factory=_new_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError("WebUI state registry shared slot is not a dict.")


def _store_section(name: str) -> dict[str, object]:
    section = _store().setdefault(name, {})
    if isinstance(section, dict):
        return cast(dict[str, object], section)
    raise RuntimeError(f"WebUI state registry section {name!r} is not a dict.")


def _new_store() -> object:
    return {"builtin_states": {}, "states": {}}


def _builtin_states() -> dict[str, RegisteredState]:
    states = _store().setdefault("builtin_states", {})
    if isinstance(states, dict):
        return cast(dict[str, RegisteredState], states)
    raise RuntimeError("WebUI builtin state registry entry is not a dict.")


def _states_for_client(scope_key: str) -> dict[str, RegisteredState]:
    states = _store_section("states").setdefault(scope_key, {})
    if isinstance(states, dict):
        return cast(dict[str, RegisteredState], states)
    raise RuntimeError("WebUI state registry entry is not a dict.")


def _is_registered_state(value: object) -> TypeGuard[RegisteredState]:
    return isinstance(value, RegisteredState)


def _bind_client_context(client_context: WebClientContextLike) -> _ContextManagerLike:
    return bind_client_context(client_context)


def validate_builtin_state_key(key: str) -> str:
    """Validate a host-owned builtin state key."""

    value = str(key).strip()
    if not value.startswith(_BUILTIN_STATE_PREFIX):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "Builtin states must use the blender.* namespace.")
    if not _BUILTIN_STATE_KEY_RE.fullmatch(value):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state key is invalid.")
    return value


def _validate_state_key_for_lookup(key: str) -> str:
    value = str(key).strip()
    if value.startswith(_BUILTIN_STATE_PREFIX):
        return validate_builtin_state_key(value)
    return validate_state_key(value)


__all__ = [
    "BuiltinStateQuerySchema",
    "CanonicalStateQuery",
    "RegisteredState",
    "StateSnapshotResult",
    "StateProviderSchema",
    "canonicalize_state_query",
    "describe_state",
    "discard_builtin_state_providers",
    "discard_client_state_providers",
    "get_state_snapshot",
    "register_builtin_state_provider",
    "register_state_provider",
    "remove_state_provider",
]
