"""ResourceRef protocol object for WebUI resource descriptors."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ....contracts.json import JSONValue
from ...web_limits import WEBUI_MIME_MAX_LENGTH
from ..protocol_base import WebUIErrorCode, WebUIProtocolError, validate_json_value

_RESOURCE_ID_MAX_LENGTH = 128
_RESOURCE_REF_FIELD_NAMES = frozenset(("resourceId", "kind", "mime", "byteLength", "revision"))
_RESOURCE_REF_FORBIDDEN_EXTRA_KEYS = _RESOURCE_REF_FIELD_NAMES | frozenset(("__proto__", "constructor", "prototype"))
_KIND_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_MIME_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


def _new_extra_fields() -> dict[str, JSONValue]:
    return {}


@dataclass(frozen=True, slots=True)
class WebUIResourceRef:
    """Stable, page-visible descriptor for one registered resource revision."""

    resource_id: str
    kind: str
    mime: str
    byte_length: int
    revision: int
    extra: dict[str, JSONValue] = field(default_factory=_new_extra_fields)


def parse_resource_ref(value: JSONValue) -> WebUIResourceRef:
    """Validate and return one nested ``resourceRef`` protocol object."""

    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI resourceRef must be an object.")
    resource_id = _resource_id(_required_string(value, "resourceId"))
    kind = _resource_kind(_required_string(value, "kind"))
    mime = _resource_mime(_required_string(value, "mime"))
    byte_length = _non_negative_int(value.get("byteLength"), field_name="byteLength")
    revision = _positive_int(value.get("revision"), field_name="revision")
    extras: dict[str, JSONValue] = {}
    for key, item in value.items():
        if key in _RESOURCE_REF_FIELD_NAMES:
            continue
        extra_key = _validate_extra_key(key)
        extras[extra_key] = validate_json_value(item)
    return WebUIResourceRef(
        resource_id=resource_id,
        kind=kind,
        mime=mime,
        byte_length=byte_length,
        revision=revision,
        extra=extras,
    )


def resource_ref_to_json(ref: WebUIResourceRef) -> dict[str, JSONValue]:
    """Return the wire shape for one validated resource descriptor."""

    payload: dict[str, JSONValue] = {
        "resourceId": ref.resource_id,
        "kind": ref.kind,
        "mime": ref.mime,
        "byteLength": ref.byte_length,
        "revision": ref.revision,
    }
    for key, item in ref.extra.items():
        extra_key = _validate_extra_key(key)
        payload[extra_key] = validate_json_value(item)
    return payload


def _required_string(value: dict[str, JSONValue], field_name: str) -> str:
    candidate = value.get(field_name)
    if not isinstance(candidate, str) or not candidate:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            f"WebUI resourceRef field {field_name!r} must be a non-empty string.",
        )
    return candidate


def _resource_id(value: str) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > _RESOURCE_ID_MAX_LENGTH or "\0" in normalized:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI resourceId is invalid.")
    return normalized


def _resource_kind(value: str) -> str:
    normalized = value.strip()
    if not _KIND_RE.fullmatch(normalized):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI resource kind is invalid.")
    return normalized


def _resource_mime(value: str) -> str:
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > WEBUI_MIME_MAX_LENGTH
        or not _MIME_RE.fullmatch(normalized)
        or "\0" in normalized
        or "\r" in normalized
        or "\n" in normalized
    ):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI resource mime is invalid.")
    return normalized


def _non_negative_int(value: JSONValue | None, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            f"WebUI resourceRef field {field_name!r} must be an integer.",
        )
    if value < 0:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            f"WebUI resourceRef field {field_name!r} is out of range.",
        )
    return value


def _positive_int(value: JSONValue | None, *, field_name: str) -> int:
    number = _non_negative_int(value, field_name=field_name)
    if number <= 0:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            f"WebUI resourceRef field {field_name!r} is out of range.",
        )
    return number


def _validate_extra_key(value: object) -> str:
    if not isinstance(value, str):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI resourceRef optional field is invalid.")
    key = value.strip()
    if not key or "\0" in key or key in _RESOURCE_REF_FORBIDDEN_EXTRA_KEYS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI resourceRef optional field is invalid.")
    return key


__all__ = [
    "WebUIResourceRef",
    "parse_resource_ref",
    "resource_ref_to_json",
]
