"""Shared JSON type aliases and strict field-extraction primitives."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import TypeAlias, TypeGuard

JSONScalar: TypeAlias = str | int | float | bool | None
JSONValue: TypeAlias = JSONScalar | list["JSONValue"] | dict[str, "JSONValue"]
JSONScalarObject: TypeAlias = dict[str, JSONScalar]


def stable_json_file_text(value: JSONValue | JSONScalarObject) -> str:
    """Return deterministic, human-readable JSON text for persisted files."""

    return json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n"


def is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    """Narrow an arbitrary object to a ``Mapping`` (parsed-JSON root guard)."""

    return isinstance(value, Mapping)


def is_json_scalar(value: object) -> TypeGuard[JSONScalar]:
    """Narrow an arbitrary object to a JSON scalar (``None``/str/int/float/bool)."""

    return value is None or isinstance(value, str | int | float | bool)


def expect_str(payload: Mapping[str, object], key: str, *, error: Callable[[str], Exception]) -> str:
    """Require ``key`` to be a non-empty string, raising the caller's error otherwise."""

    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise error(key)
    return value


def expect_int(payload: Mapping[str, object], key: str, *, error: Callable[[str], Exception]) -> int:
    """Require ``key`` to be an integer (bool excluded), raising the caller's error otherwise."""

    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise error(key)
    return value


def expect_optional_int(payload: Mapping[str, object], key: str, *, error: Callable[[str], Exception]) -> int | None:
    """Allow ``key`` to be missing/``None`` or an integer (bool excluded)."""

    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise error(key)


def expect_optional_str(payload: Mapping[str, object], key: str, *, error: Callable[[str], Exception]) -> str | None:
    """Allow ``key`` to be missing/``None`` or a string."""

    value = payload.get(key)
    if value is None or isinstance(value, str):
        return value
    raise error(key)


# The strict field-extraction primitives and ``is_object_mapping`` are shared
# internal helpers, imported directly by upper layers. They are deliberately
# kept out of ``__all__`` so they never enter the locked public contract surface
# (snapshotted from ``__all__`` in test_public_api_surface); they stay non-private
# so cross-module imports don't trip pyright's reportUnusedFunction.
__all__ = ["JSONScalar", "JSONScalarObject", "JSONValue"]
