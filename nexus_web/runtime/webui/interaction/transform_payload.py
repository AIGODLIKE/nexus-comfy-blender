"""Payload validation for high-frequency transform interactions."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ....contracts.json import JSONValue
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from .transform_backend import InteractionTransformTargetSpec

MAX_INTERACTION_TRANSFORM_TARGETS = 64
MAX_INTERACTION_TRANSFORM_UPDATES = 128
_ALLOWED_PROPERTY_PATHS = frozenset({"location", "rotation", "rotation_euler", "scale"})
_ROTATION_PROPERTY_PATHS = frozenset({"rotation", "rotation_euler"})


def transform_lock_key(target_id: str, property_path: str) -> tuple[str, str]:
    """Return the per-object channel lock key shared by old and new rotation paths."""

    channel = "rotation" if property_path in _ROTATION_PROPERTY_PATHS else property_path
    return (target_id, channel)


@dataclass(frozen=True, slots=True)
class InteractionTransformBeginPayload:
    interaction_id: str
    targets: tuple[InteractionTransformTargetSpec, ...]


@dataclass(frozen=True, slots=True)
class InteractionTransformEndPayload:
    interaction_id: str
    seq: int
    page_timestamp_ms: float
    updates: tuple[InteractionTransformUpdateItem, ...]


@dataclass(frozen=True, slots=True)
class InteractionTransformCancelPayload:
    interaction_id: str


@dataclass(frozen=True, slots=True)
class InteractionTransformUpdatePayload:
    interaction_id: str
    seq: int
    page_timestamp_ms: float
    updates: tuple[InteractionTransformUpdateItem, ...]


@dataclass(frozen=True, slots=True)
class InteractionTransformUpdateItem:
    target_id: str
    property_path: str
    value: tuple[float, float, float]


def parse_interaction_transform_begin_payload(payload: JSONValue) -> InteractionTransformBeginPayload:
    raw = _object_payload(payload)
    interaction_id = _string_field(raw, "interactionId")
    raw_targets = raw.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI interaction targets must be a non-empty array.")
    if len(raw_targets) > MAX_INTERACTION_TRANSFORM_TARGETS:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "WebUI interaction has too many targets.")
    targets = tuple(_parse_target_spec(item) for item in raw_targets)
    if len({transform_lock_key(target.target_id, target.property_path) for target in targets}) != len(targets):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI interaction targets must be unique.")
    return InteractionTransformBeginPayload(interaction_id=interaction_id, targets=targets)


def parse_interaction_transform_update_payload(payload: JSONValue) -> InteractionTransformUpdatePayload:
    parsed = _parse_transform_values_payload(payload, field_label="updates")
    return InteractionTransformUpdatePayload(
        interaction_id=parsed.interaction_id,
        seq=parsed.seq,
        page_timestamp_ms=parsed.page_timestamp_ms,
        updates=parsed.updates,
    )


def parse_interaction_transform_end_payload(payload: JSONValue) -> InteractionTransformEndPayload:
    parsed = _parse_transform_values_payload(payload, field_label="final values")
    if len({(item.target_id, item.property_path) for item in parsed.updates}) != len(parsed.updates):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI interaction final values must be unique.")
    return InteractionTransformEndPayload(
        interaction_id=parsed.interaction_id,
        seq=parsed.seq,
        page_timestamp_ms=parsed.page_timestamp_ms,
        updates=parsed.updates,
    )


def parse_interaction_transform_cancel_payload(payload: JSONValue) -> InteractionTransformCancelPayload:
    raw = _object_payload(payload)
    return InteractionTransformCancelPayload(interaction_id=_string_field(raw, "interactionId"))


def _parse_transform_values_payload(payload: JSONValue, *, field_label: str) -> InteractionTransformUpdatePayload:
    raw = _object_payload(payload)
    interaction_id = _string_field(raw, "interactionId")
    seq = _int_field(raw, "seq")
    page_timestamp_ms = _number_field(raw, "pageTimestampMs")
    raw_updates = raw.get("updates")
    if not isinstance(raw_updates, list) or not raw_updates:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            f"WebUI interaction {field_label} must be a non-empty array.",
        )
    if len(raw_updates) > MAX_INTERACTION_TRANSFORM_UPDATES:
        raise WebUIProtocolError(
            WebUIErrorCode.PAYLOAD_TOO_LARGE,
            f"WebUI interaction {field_label} has too many entries.",
        )
    return InteractionTransformUpdatePayload(
        interaction_id=interaction_id,
        seq=seq,
        page_timestamp_ms=page_timestamp_ms,
        updates=tuple(_parse_update_item(item) for item in raw_updates),
    )


def _parse_target_spec(value: JSONValue) -> InteractionTransformTargetSpec:
    raw = _object_payload(value)
    target_id = _string_field(raw, "targetId")
    property_path = _property_path(raw)
    return InteractionTransformTargetSpec(target_id=target_id, property_path=property_path)


def _parse_update_item(value: JSONValue) -> InteractionTransformUpdateItem:
    raw = _object_payload(value)
    return InteractionTransformUpdateItem(
        target_id=_string_field(raw, "targetId"),
        property_path=_property_path(raw),
        value=_vector3_field(raw, "value"),
    )


def _object_payload(payload: JSONValue) -> dict[str, JSONValue]:
    if not isinstance(payload, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI interaction payload must be an object.")
    return payload


def _string_field(payload: dict[str, JSONValue], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI interaction field {key!r} is required.")
    return value


def _property_path(payload: dict[str, JSONValue]) -> str:
    value = _string_field(payload, "propertyPath")
    if value not in _ALLOWED_PROPERTY_PATHS:
        raise WebUIProtocolError(WebUIErrorCode.PERMISSION_DENIED, "WebUI interaction property is not allowed.")
    return value


def _int_field(payload: dict[str, JSONValue], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS, f"WebUI interaction field {key!r} must be a non-negative integer."
        )
    return value


def _number_field(payload: dict[str, JSONValue], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI interaction field {key!r} must be a number.")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI interaction field {key!r} is out of range.")
    return number


def _vector3_field(payload: dict[str, JSONValue], key: str) -> tuple[float, float, float]:
    value = payload.get(key)
    if not isinstance(value, list) or len(value) != 3:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI interaction field {key!r} must be a 3D vector.")
    components = [_vector_component(item, key=key) for item in value]
    return (components[0], components[1], components[2])


def _vector_component(value: JSONValue, *, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI interaction field {key!r} must be numeric.")
    number = float(value)
    if not math.isfinite(number):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI interaction field {key!r} must be finite.")
    return number


__all__ = [
    "MAX_INTERACTION_TRANSFORM_TARGETS",
    "MAX_INTERACTION_TRANSFORM_UPDATES",
    "InteractionTransformBeginPayload",
    "InteractionTransformCancelPayload",
    "InteractionTransformEndPayload",
    "InteractionTransformUpdateItem",
    "InteractionTransformUpdatePayload",
    "parse_interaction_transform_begin_payload",
    "parse_interaction_transform_cancel_payload",
    "parse_interaction_transform_end_payload",
    "parse_interaction_transform_update_payload",
    "transform_lock_key",
]
