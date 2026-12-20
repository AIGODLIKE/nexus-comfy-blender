"""Validation helpers for neutral provider operation payloads."""

from __future__ import annotations

import math
from pathlib import Path
from typing import TypeVar, cast

from ..contracts.provider import require_provider_int_field

_T = TypeVar("_T")


def payload_dict(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise RuntimeError("Nexus Web provider operation payload must be a string-keyed dictionary.")
    raw = cast(dict[object, object], payload)
    if not all(isinstance(key, str) for key in raw):
        raise RuntimeError("Nexus Web provider operation payload must be a string-keyed dictionary.")
    return cast(dict[str, object], payload)


def client_instance_id(payload: object) -> str:
    return required_text(payload_dict(payload), "client_instance_id")


def required_text(data: dict[str, object], field: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value or "\0" in value:
        raise RuntimeError(f"Nexus Web provider field is invalid: {field}.")
    return value


def required_text_tuple(data: dict[str, object], field: str) -> tuple[str, ...]:
    value = data.get(field)
    if not isinstance(value, tuple):
        raise RuntimeError(f"Nexus Web provider field is invalid: {field}.")
    items = cast(tuple[object, ...], value)
    if not all(isinstance(item, str) and bool(item) and "\0" not in item for item in items):
        raise RuntimeError(f"Nexus Web provider field is invalid: {field}.")
    return cast(tuple[str, ...], value)


required_int = require_provider_int_field


def required_float(data: dict[str, object], field: str) -> float:
    value = data.get(field)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise RuntimeError(f"Nexus Web provider field is invalid: {field}.")
    return float(value)


def required_bool(data: dict[str, object], field: str) -> bool:
    value = data.get(field)
    if not isinstance(value, bool):
        raise RuntimeError(f"Nexus Web provider field is invalid: {field}.")
    return value


def required_type(data: dict[str, object], field: str, value_type: type[_T]) -> _T:
    value = data.get(field)
    if not isinstance(value, value_type):
        raise RuntimeError(f"Nexus Web provider field is invalid: {field}.")
    return value


def optional_root(value: object) -> Path | str | None:
    if value is None or isinstance(value, (Path, str)):
        return value
    raise RuntimeError("Nexus Web provider default_root is invalid.")


def optional_position(value: object) -> tuple[float, float] | None:
    if value is None:
        return None
    if not isinstance(value, tuple):
        raise RuntimeError("Nexus Web provider manual position is invalid.")
    items = cast(tuple[object, ...], value)
    if len(items) != 2:
        raise RuntimeError("Nexus Web provider manual position is invalid.")
    x, y = items
    if not _is_finite_number(x) or not _is_finite_number(y):
        raise RuntimeError("Nexus Web provider manual position is invalid.")
    return float(cast(float | int, x)), float(cast(float | int, y))


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
