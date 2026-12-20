"""Query, schema, and projection helpers for WebUI state providers."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import cast

from ....contracts.json import JSONValue
from ....public import WebStateFieldSchema, WebStateQuery, WebStateSensitivity, WebStateShape
from ..declaration_tokens import normalize_webui_declaration_tokens
from ..protocol_base import WebUIErrorCode, WebUIProtocolError, validate_json_value
from .types import RegisteredState

_STATE_KEY_RE = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
_FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLUGIN_STATE_PREFIX = "plugin."
_SUPPORTED_SHAPES = frozenset({"item", "list"})
_SUPPORTED_SENSITIVITY = frozenset({"safe_metadata", "user_content"})
_SUPPORTED_FIELD_TYPES = frozenset({"string", "number", "integer", "boolean", "object", "array", "null"})
_SCHEMA_KEYS = frozenset({"type", "nullable", "enum", "sensitivity", "permissions"})
_QUERY_CORE_KEYS = frozenset({"fields", "filter", "sort", "limit"})


def normalize_query(provider: RegisteredState, value: JSONValue) -> WebStateQuery:
    """Return the canonical query accepted by one provider."""

    if value is None:
        raw: dict[str, JSONValue] = {}
    elif isinstance(value, dict):
        raw = cast(dict[str, JSONValue], value)
    else:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query must be an object.")
    supported_keys = _QUERY_CORE_KEYS | frozenset(provider.query_keys)
    unknown_keys = tuple(key for key in raw if key not in supported_keys)
    if unknown_keys:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query contains unsupported keys.")
    _validate_query_list_lengths(provider, raw)
    fields = query_fields(provider, raw.get("fields"))
    filter_value = query_filter(provider, raw.get("filter"))
    sort = query_sort(provider, raw.get("sort"))
    limit = query_limit(provider, raw.get("limit"))
    canonical = _canonical_extra_query(provider, raw)
    if fields:
        canonical["fields"] = list(fields)
    if filter_value:
        canonical["filter"] = filter_value
    if sort:
        canonical["sort"] = list(sort)
    if limit is not None:
        canonical["limit"] = limit
    if provider.required_query_any and not any(key in canonical for key in provider.required_query_any):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query is missing required parameters.")
    return WebStateQuery(
        fields=fields,
        filter=MappingProxyType(filter_value),
        sort=sort,
        limit=limit,
        raw=MappingProxyType(canonical),
    )


def _canonical_extra_query(provider: RegisteredState, raw: dict[str, JSONValue]) -> dict[str, JSONValue]:
    canonical: dict[str, JSONValue] = {}
    for extra_key in provider.query_keys:
        if extra_key not in raw or raw[extra_key] is None:
            continue
        extra_value = canonicalize_value(raw[extra_key])
        if extra_value not in ({}, [], ""):
            canonical[extra_key] = extra_value
    return canonical


def query_fields(provider: RegisteredState, value: JSONValue) -> tuple[str, ...]:
    """Normalize requested fields."""

    requested = _requested_fields(provider, value)
    unknown = tuple(field for field in requested if field not in provider.fields)
    if unknown:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query field is not declared.")
    return requested


def query_filter(provider: RegisteredState, value: JSONValue) -> dict[str, JSONValue]:
    """Normalize a state filter object."""

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query filter must be an object.")
    normalized: dict[str, JSONValue] = {}
    for key in sorted(value):
        if key not in provider.filterable:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query filter field is not filterable.")
        normalized[key] = canonicalize_value(value[key])
    return normalized


def query_sort(provider: RegisteredState, value: JSONValue) -> tuple[JSONValue, ...]:
    """Normalize a state sort declaration."""

    if value is None:
        return ()
    if not isinstance(value, list):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query sort must be an array.")
    return tuple(_sort_entry(provider, item) for item in value)


def query_limit(provider: RegisteredState, value: JSONValue) -> int | None:
    """Normalize a state result limit."""

    if value is None:
        return provider.default_limit
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query limit must be a positive integer.")
    if provider.max_limit is not None and value > provider.max_limit:
        raise WebUIProtocolError(WebUIErrorCode.QUERY_TOO_EXPENSIVE, "WebUI state query limit exceeds max_limit.")
    return value


def project_provider_result(
    provider: RegisteredState,
    raw_result: JSONValue,
    query: WebStateQuery,
) -> dict[str, JSONValue]:
    """Apply query projection to a provider result."""

    if provider.shape == "list":
        return project_list_result(raw_result, query)
    return project_item_result(
        raw_result,
        query,
        project_nested_items=provider.key == "blender.object" and "ids" in query.raw,
    )


def project_list_result(raw_result: JSONValue, query: WebStateQuery) -> dict[str, JSONValue]:
    """Project a list-shaped provider result."""

    if isinstance(raw_result, list):
        items = raw_result
        extra: dict[str, JSONValue] = {}
    elif isinstance(raw_result, dict):
        items_value = raw_result.get("items")
        if not isinstance(items_value, list):
            raise WebUIProtocolError(WebUIErrorCode.PROVIDER_FAILED, "WebUI list state provider must return items.")
        items = items_value
        extra = {key: value for key, value in raw_result.items() if key != "items"}
    else:
        raise WebUIProtocolError(WebUIErrorCode.PROVIDER_FAILED, "WebUI list state provider must return an object.")
    limited = items if query.limit is None else items[: query.limit]
    projected: list[JSONValue] = [project_item(item, query.fields) for item in limited]
    extra["items"] = projected
    ids = [item["id"] for item in projected if isinstance(item, dict) and isinstance(item.get("id"), str)]
    extra.pop("ids", None)
    if ids:
        extra["ids"] = ids
    if query.limit is not None and len(items) > query.limit:
        extra["truncated"] = True
    return extra


def project_item_result(
    raw_result: JSONValue,
    query: WebStateQuery,
    *,
    project_nested_items: bool,
) -> dict[str, JSONValue]:
    """Project an item-shaped provider result."""

    if isinstance(raw_result, dict) and "item" in raw_result:
        item = raw_result["item"]
        extra = {key: value for key, value in raw_result.items() if key != "item"}
    else:
        item = raw_result
        extra = {}
    if project_nested_items and isinstance(item, dict) and isinstance(item.get("items"), list):
        extra["item"] = project_list_result(item, query)
        return extra
    extra["item"] = project_item(item, query.fields)
    return extra


def project_item(item: JSONValue, fields: tuple[str, ...]) -> JSONValue:
    """Return one item narrowed to the requested fields."""

    if not fields or not isinstance(item, dict):
        return item
    return {field: item[field] for field in fields if field in item}


def describe_provider(provider: RegisteredState) -> dict[str, JSONValue]:
    """Return the public describe schema for one provider."""

    return {
        "key": provider.key,
        "shape": provider.shape,
        "methods": ["state.get", "state.subscribe", "state.unsubscribe", "state.describe"],
        "fieldSchema": cast(JSONValue, provider.fields),
        "query": {
            "fields": list(provider.default_fields),
            "filterable": list(provider.filterable),
            "sortable": list(provider.sortable),
            "defaultLimit": provider.default_limit,
            "maxLimit": provider.max_limit,
            "parameters": list(provider.query_keys),
            "requiredAny": list(provider.required_query_any),
            "maxListLengths": dict(provider.max_query_list_lengths),
        },
        "subscription": {"supported": True, "snapshotRevisionStartsAt": 1},
        "permissions": list(provider.permissions),
        "sensitivity": provider.sensitivity,
    }


def finalize_provider_schema(
    provider: RegisteredState,
    *,
    default_fields: tuple[str, ...],
    filterable: tuple[str, ...],
    sortable: tuple[str, ...],
) -> RegisteredState:
    """Attach validated field lists to a provider."""

    return replace(
        provider,
        default_fields=normalize_declared_fields(provider, default_fields, label="default_fields"),
        filterable=normalize_declared_fields(provider, filterable, label="filterable"),
        sortable=normalize_declared_fields(provider, sortable, label="sortable"),
    )


def normalize_field_schema(fields: Mapping[str, WebStateFieldSchema] | None) -> dict[str, dict[str, JSONValue]]:
    """Normalize and validate a provider field schema."""

    if not fields:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state fields must be declared.")
    normalized: dict[str, dict[str, JSONValue]] = {}
    for raw_name, raw_schema in fields.items():
        name = validate_field_name(raw_name)
        schema = schema_to_json(raw_schema)
        if "sensitivity" not in schema:
            schema["sensitivity"] = "safe_metadata"
        schema_sensitivity(schema, fallback="safe_metadata")
        schema_permissions(schema)
        normalized[name] = schema
    return normalized


def normalize_declared_fields(provider: RegisteredState, fields: tuple[str, ...], *, label: str) -> tuple[str, ...]:
    """Normalize declared provider fields."""

    normalized = tuple(dict.fromkeys(validate_field_name(field) for field in fields))
    for field in normalized:
        if field not in provider.fields:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI state {label} field is not declared.")
    return normalized


def normalize_permissions(permissions: tuple[str, ...]) -> tuple[str, ...]:
    """Normalize state provider permissions."""

    return normalize_webui_declaration_tokens(permissions, label="permission")


def schema_to_json(value: WebStateFieldSchema) -> dict[str, JSONValue]:
    """Return a JSON-safe field schema object."""

    result: dict[str, JSONValue] = {}
    for raw_key, item in value.items():
        key_candidate = cast(object, raw_key)
        if not isinstance(key_candidate, str) or not key_candidate:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field schema keys must be strings.")
        if key_candidate not in _SCHEMA_KEYS:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field schema key is unsupported.")
        result[key_candidate] = schema_value_to_json(item)
    _validate_field_schema(result)
    return result


def schema_value_to_json(value: object) -> JSONValue:
    """Return a JSON-safe field schema value."""

    if isinstance(value, tuple):
        tuple_items = cast(tuple[object, ...], value)
        return [schema_value_to_json(item) for item in tuple_items]
    if isinstance(value, list):
        list_items = cast(list[object], value)
        return [schema_value_to_json(item) for item in list_items]
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        return _schema_mapping_to_json(mapping)
    return validate_json_value(value)


def _validate_field_schema(schema: dict[str, JSONValue]) -> None:
    field_type = schema.get("type")
    if field_type is not None and field_type not in _SUPPORTED_FIELD_TYPES:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field type is invalid.")
    nullable = schema.get("nullable")
    if nullable is not None and not isinstance(nullable, bool):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field nullable must be a boolean.")
    enum = schema.get("enum")
    if enum is not None:
        if not isinstance(enum, list) or any(isinstance(item, dict | list) for item in enum):
            raise WebUIProtocolError(
                WebUIErrorCode.INVALID_PARAMS, "WebUI state field enum must contain scalar values."
            )


def schema_permissions(schema: dict[str, JSONValue]) -> tuple[str, ...]:
    """Return field-level permissions from a schema object."""

    raw = schema.get("permissions")
    if raw is None:
        return ()
    if not isinstance(raw, list) or any(not isinstance(item, str) or not item for item in raw):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field permissions must be strings.")
    permissions = [item for item in raw if isinstance(item, str)]
    return tuple(dict.fromkeys(permissions))


def schema_sensitivity(schema: dict[str, JSONValue], *, fallback: WebStateSensitivity) -> WebStateSensitivity:
    """Return field sensitivity from a schema object."""

    raw = schema.get("sensitivity", fallback)
    if raw not in _SUPPORTED_SENSITIVITY:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state sensitivity is invalid.")
    return cast(WebStateSensitivity, raw)


def validate_plugin_state_key(key: str) -> str:
    """Validate a plugin-owned state key."""

    state_key = validate_state_key(key)
    if not state_key.startswith(_PLUGIN_STATE_PREFIX):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "Plugin states must use the plugin.* namespace.")
    return state_key


def validate_state_key(key: str) -> str:
    """Validate any state key."""

    value = str(key).strip()
    if not _STATE_KEY_RE.fullmatch(value):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state key is invalid.")
    return value


def validate_field_name(field: str) -> str:
    """Validate one provider field name."""

    candidate = cast(object, field)
    if not isinstance(candidate, str):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field name is invalid.")
    value = candidate.strip()
    if not _FIELD_NAME_RE.fullmatch(value):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field name is invalid.")
    return value


def validate_shape(shape: WebStateShape) -> WebStateShape:
    """Validate a provider shape."""

    if shape not in _SUPPORTED_SHAPES:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state shape is invalid.")
    return shape


def validate_sensitivity(sensitivity: WebStateSensitivity) -> WebStateSensitivity:
    """Validate provider-level sensitivity."""

    if sensitivity not in _SUPPORTED_SENSITIVITY:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state sensitivity is invalid.")
    return sensitivity


def normalize_limit(value: int | None, *, label: str) -> int | None:
    """Normalize a provider limit declaration."""

    if value is None:
        return None
    candidate = cast(object, value)
    if not isinstance(candidate, int) or isinstance(candidate, bool) or candidate <= 0:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI state {label} must be a positive integer.")
    return candidate


def normalize_query_keys(keys: tuple[str, ...], *, label: str) -> tuple[str, ...]:
    """Normalize provider-specific query parameter names."""

    normalized = tuple(dict.fromkeys(validate_field_name(key) for key in keys))
    if any(key in _QUERY_CORE_KEYS for key in normalized):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI state {label} duplicates a core query key.")
    return normalized


def normalize_query_list_limits(
    limits: Mapping[str, int] | None,
    *,
    query_keys: tuple[str, ...],
) -> dict[str, int]:
    """Normalize provider-specific query list length limits."""

    if not limits:
        return {}
    normalized: dict[str, int] = {}
    supported = frozenset(query_keys)
    for raw_key, raw_limit in limits.items():
        key = validate_field_name(raw_key)
        limit = cast(object, raw_limit)
        if key not in supported:
            raise WebUIProtocolError(
                WebUIErrorCode.INVALID_PARAMS,
                "WebUI state query list limit key is not declared.",
            )
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            raise WebUIProtocolError(
                WebUIErrorCode.INVALID_PARAMS,
                "WebUI state query list limit must be a positive integer.",
            )
        normalized[key] = limit
    return normalized


def canonicalize_value(value: JSONValue) -> JSONValue:
    """Return the deterministic representation of one query value."""

    if isinstance(value, dict):
        return canonicalize_object(cast(dict[str, JSONValue], value))
    if isinstance(value, list):
        return [canonicalize_value(item) for item in value if item is not None]
    return validate_json_value(value)


def _validate_query_list_lengths(provider: RegisteredState, raw: dict[str, JSONValue]) -> None:
    for key, max_length in provider.max_query_list_lengths.items():
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, list):
            continue
        if len(value) > max_length:
            raise WebUIProtocolError(
                WebUIErrorCode.QUERY_TOO_EXPENSIVE,
                "WebUI state query list exceeds the provider limit.",
            )


def canonicalize_object(value: dict[str, JSONValue]) -> dict[str, JSONValue]:
    """Return the deterministic representation of one query object."""

    normalized: dict[str, JSONValue] = {}
    for key in sorted(value):
        item = value[key]
        if item is None:
            continue
        canonical_item = canonicalize_value(item)
        if canonical_item in ({}, [], ""):
            continue
        normalized[key] = canonical_item
    return normalized


def canonical_key(key: str, query: dict[str, JSONValue]) -> str:
    """Return the stable host-side key for one provider query."""

    return key + ":" + json.dumps(query, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _requested_fields(provider: RegisteredState, value: JSONValue) -> tuple[str, ...]:
    if value is None:
        return provider.default_fields or tuple(sorted(provider.fields))
    if not isinstance(value, list):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query fields must be an array.")
    strings: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query fields must be strings.")
        strings.append(item)
    return tuple(sorted(set(strings)))


def _sort_entry(provider: RegisteredState, item: JSONValue) -> JSONValue:
    if isinstance(item, str):
        if item not in provider.sortable:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query sort field is not sortable.")
        return item
    if not isinstance(item, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query sort entry is invalid.")
    normalized = canonicalize_object(cast(dict[str, JSONValue], item))
    field = normalized.get("field")
    direction = normalized.get("direction")
    if field not in provider.sortable or direction not in {"asc", "desc"}:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_QUERY, "WebUI state query sort entry is invalid.")
    return normalized


def _schema_mapping_to_json(value: Mapping[object, object]) -> dict[str, JSONValue]:
    out: dict[str, JSONValue] = {}
    for raw_key, item in value.items():
        if not isinstance(raw_key, str) or not raw_key:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI state field schema keys must be strings.")
        out[raw_key] = schema_value_to_json(item)
    return out


__all__ = [
    "canonical_key",
    "describe_provider",
    "finalize_provider_schema",
    "normalize_field_schema",
    "normalize_limit",
    "normalize_permissions",
    "normalize_query_list_limits",
    "normalize_query_keys",
    "normalize_query",
    "project_provider_result",
    "validate_plugin_state_key",
    "validate_sensitivity",
    "validate_shape",
    "validate_state_key",
]
