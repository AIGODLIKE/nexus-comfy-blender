"""Shared WebUI wire protocol helpers."""

from __future__ import annotations

import base64
import binascii
import json
import math
import secrets
from enum import StrEnum
from typing import cast

from ...contracts.json import JSONValue

WEBUI_PROTOCOL_VERSION = 1
# 32 KiB: large enough for realistic action payloads (typed data, drag rects,
# hit shapes) while preventing a page from blowing up host-side JSON parsing.
WEBUI_MAX_JSON_BYTES = 32 * 1024
# depth + item caps together limit worst-case recursion and iteration cost
# for validate_json_value; depth 10 covers any realistic nested structure.
WEBUI_MAX_JSON_DEPTH = 10
WEBUI_MAX_JSON_ITEMS = 1024


class WebUIErrorCode(StrEnum):
    """Machine-readable WebUI error codes visible to the injected page bridge."""

    ACTION_NOT_FOUND = "action_not_found"
    BRIDGE_NOT_READY = "bridge_not_ready"
    CANCELLED = "cancelled"
    DUPLICATE_REGISTRATION = "duplicate_registration"
    HANDLER_FAILED = "handler_failed"
    INTERNAL_ERROR = "internal_error"
    INVALID_MESSAGE = "invalid_message"
    INVALID_PARAMS = "invalid_params"
    INVALID_QUERY = "invalid_query"
    INTERACTION_CONFLICT = "interaction_conflict"
    INTERACTION_NOT_ACTIVE = "interaction_not_active"
    INTERACTION_STALE = "interaction_stale"
    ORIGIN_NOT_ALLOWED = "origin_not_allowed"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    PERMISSION_DENIED = "permission_denied"
    PROVIDER_FAILED = "provider_failed"
    QUERY_TOO_EXPENSIVE = "query_too_expensive"
    RATE_LIMITED = "rate_limited"
    RESOURCE_NOT_AVAILABLE = "resource_not_available"
    RESYNC_REQUIRED = "resync_required"
    SERIALIZATION_FAILED = "serialization_failed"
    SESSION_CLOSED = "session_closed"
    SOURCE_NOT_ALLOWED = "source_not_allowed"
    STATE_NOT_FOUND = "state_not_found"
    SUBSCRIPTION_NOT_FOUND = "subscription_not_found"
    TIMEOUT = "timeout"
    TRANSPORT_FAILED = "transport_failed"
    UNSUPPORTED_FEATURE = "unsupported_feature"


class WebUIProtocolError(RuntimeError):
    """Structured WebUI protocol failure."""

    code: WebUIErrorCode
    message: str

    def __init__(self, code: WebUIErrorCode | str, message: str) -> None:
        super().__init__(message)
        self.code = WebUIErrorCode(code)
        self.message = message


def new_debug_id() -> str:
    """Return a short diagnostic id safe to expose to the page."""

    return f"dbg_{secrets.token_hex(8)}"


def decode_base64_json(payload64: str) -> JSONValue:
    """Decode one base64-encoded JSON value with the WebUI size guard."""

    try:
        raw = base64.b64decode(payload64.encode("ascii"), validate=True)
    except binascii.Error as exc:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Message payload is not valid base64.") from exc
    except UnicodeEncodeError as exc:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Message payload is not valid base64.") from exc
    except ValueError as exc:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Message payload is not valid base64.") from exc
    if len(raw) > WEBUI_MAX_JSON_BYTES:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "Message payload is too large.")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Message payload is not valid JSON.") from exc
    return validate_json_value(value)


def encode_base64_json(value: JSONValue) -> str:
    """Encode one validated JSON value as base64 for the helper bridge."""

    validated = validate_json_value(value)
    try:
        raw = json.dumps(validated, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise WebUIProtocolError(WebUIErrorCode.SERIALIZATION_FAILED, "Message payload cannot be serialized.") from exc
    if len(raw) > WEBUI_MAX_JSON_BYTES:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "Message payload is too large.")
    return base64.b64encode(raw).decode("ascii")


def validate_json_value(value: object, *, _depth: int = 0, _items: list[int] | None = None) -> JSONValue:
    """Return ``value`` narrowed to the JSON subset accepted by WebUI."""

    # use a list as a mutable int so the item counter is shared across all
    # recursive calls without needing nonlocal or a wrapper object.
    if _items is None:
        _items = [0]
    if _depth > WEBUI_MAX_JSON_DEPTH:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "Message payload is too deeply nested.")
    _items[0] += 1
    if _items[0] > WEBUI_MAX_JSON_ITEMS:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "Message payload contains too many values.")
    if value is None or isinstance(value, (bool, str)):
        return value
    # bool is a subclass of int in Python, so the isinstance(value, bool)
    # guard is required to keep True/False routed through the bool branch above.
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WebUIProtocolError(
                WebUIErrorCode.SERIALIZATION_FAILED, "Message payload contains a non-finite number."
            )
        return value
    if isinstance(value, list):
        values = cast(list[object], value)
        return [validate_json_value(item, _depth=_depth + 1, _items=_items) for item in values]
    if isinstance(value, dict):
        values_by_key = cast(dict[object, object], value)
        result: dict[str, JSONValue] = {}
        for key, item in values_by_key.items():
            if not isinstance(key, str):
                raise WebUIProtocolError(
                    WebUIErrorCode.SERIALIZATION_FAILED,
                    "Message payload object keys must be strings.",
                )
            result[key] = validate_json_value(item, _depth=_depth + 1, _items=_items)
        return result
    raise WebUIProtocolError(WebUIErrorCode.SERIALIZATION_FAILED, "Message payload is not JSON-compatible.")


def require_string_field(value: dict[str, JSONValue], key: str) -> str:
    candidate = value.get(key)
    if not isinstance(candidate, str) or not candidate:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_MESSAGE,
            f"WebUI request field {key!r} must be a non-empty string.",
        )
    return candidate


def require_object_field(value: dict[str, JSONValue], key: str) -> dict[str, JSONValue]:
    candidate = value.get(key)
    if not isinstance(candidate, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} must be an object.")
    return candidate


def require_int_field(value: dict[str, JSONValue], key: str, *, lower: int | None = None) -> int:
    candidate = value.get(key)
    if isinstance(candidate, bool) or not isinstance(candidate, int):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} must be an integer.")
    if lower is not None and candidate < lower:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} is out of range.")
    return candidate


def require_float_field(value: dict[str, JSONValue], key: str, *, lower: float | None = None) -> float:
    candidate = value.get(key)
    if isinstance(candidate, bool) or not isinstance(candidate, (int, float)):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} must be a number.")
    number = float(candidate)
    if not math.isfinite(number):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} must be finite.")
    if lower is not None and number < lower:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} is out of range.")
    return number


def optional_float_field(value: dict[str, JSONValue], key: str) -> float:
    candidate = value.get(key)
    if candidate is None:
        return 0.0
    if isinstance(candidate, bool) or not isinstance(candidate, (int, float)):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} must be a number.")
    number = float(candidate)
    if not math.isfinite(number) or number < 0.0:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"WebUI request field {key!r} is out of range.")
    return number


def json_number(value: JSONValue, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"Web {label} must be a number.")
    number = float(value)
    if not math.isfinite(number):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"Web {label} must be finite.")
    return number


__all__ = [
    "JSONValue",
    "WEBUI_MAX_JSON_BYTES",
    "WEBUI_MAX_JSON_DEPTH",
    "WEBUI_MAX_JSON_ITEMS",
    "WEBUI_PROTOCOL_VERSION",
    "WebUIErrorCode",
    "WebUIProtocolError",
    "decode_base64_json",
    "encode_base64_json",
    "json_number",
    "new_debug_id",
    "optional_float_field",
    "require_float_field",
    "require_int_field",
    "require_object_field",
    "require_string_field",
    "validate_json_value",
]
