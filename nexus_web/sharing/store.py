"""Process-lifetime storage owned by Nexus UI Web.

Blender clears ``bpy.app.driver_namespace`` while loading a file.  Web control
state therefore lives in a fixed, neutral ``sys.modules`` anchor and only the
separate cross-host protocol continues to use Blender's namespace.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from types import ModuleType
from typing import TypeGuard, TypeVar, cast

from ..identity.resolution import WEB_SHARED_NAMESPACE_PREFIX

_T = TypeVar("_T")

_ANCHOR_MODULE_NAME = "_nexus_web_process_anchor_v1"
_ANCHOR_MARKER = "nexus_web.process_anchor"
_ANCHOR_SCHEMA = 1
_ANCHOR_MARKER_ATTR = "__nexus_web_process_anchor__"
_ANCHOR_SCHEMA_ATTR = "schema_version"
_CONTROL_ATTR = "control_plane"
_EXECUTION_ATTR = "execution_state"
_INFRASTRUCTURE_ATTR = "infrastructure"
# INTENTIONAL_KEEP: schema-v1 anchors created by older installed copies expose
# this table, so every schema-v1 copy must keep accepting the same layout.
_SHARED_ATTR = "shared_objects"
_INFRASTRUCTURE_MARKER = "nexus_web.process_infrastructure"


def _new_anchor() -> ModuleType:
    anchor = ModuleType(_ANCHOR_MODULE_NAME)
    setattr(anchor, _ANCHOR_MARKER_ATTR, _ANCHOR_MARKER)
    setattr(anchor, _ANCHOR_SCHEMA_ATTR, _ANCHOR_SCHEMA)
    setattr(anchor, _CONTROL_ATTR, {})
    setattr(anchor, _EXECUTION_ATTR, {})
    setattr(anchor, _INFRASTRUCTURE_ATTR, {})
    setattr(anchor, _SHARED_ATTR, {})
    return anchor


def _is_string_object_dict(value: object) -> TypeGuard[dict[str, object]]:
    if not isinstance(value, dict):
        return False
    return all(isinstance(key, str) for key in cast(dict[object, object], value))


def _validate_anchor(value: object) -> ModuleType:
    if not isinstance(value, ModuleType):
        raise RuntimeError("Nexus Web process anchor name is occupied by a foreign object.")
    if getattr(value, _ANCHOR_MARKER_ATTR, None) != _ANCHOR_MARKER:
        raise RuntimeError("Nexus Web process anchor marker is invalid.")
    if getattr(value, _ANCHOR_SCHEMA_ATTR, None) != _ANCHOR_SCHEMA:
        raise RuntimeError("Nexus Web process anchor schema is incompatible.")
    for attribute in (_CONTROL_ATTR, _EXECUTION_ATTR, _INFRASTRUCTURE_ATTR, _SHARED_ATTR):
        if not _is_string_object_dict(getattr(value, attribute, None)):
            raise RuntimeError(f"Nexus Web process anchor table is invalid: {attribute}.")
    return value


def process_anchor() -> ModuleType:
    """Return the one neutral anchor shared by every installed package copy."""

    existing = sys.modules.get(_ANCHOR_MODULE_NAME)
    if existing is not None:
        return _validate_anchor(existing)
    candidate = _new_anchor()
    published = sys.modules.setdefault(_ANCHOR_MODULE_NAME, candidate)
    return _validate_anchor(published)


def _anchor_table(attribute: str) -> dict[str, object]:
    table = getattr(process_anchor(), attribute)
    if not _is_string_object_dict(table):
        raise RuntimeError(f"Nexus Web process anchor table is invalid: {attribute}.")
    return table


def process_control_table() -> dict[str, object]:
    """Return the neutral provider/lease control plane."""

    return _anchor_table(_CONTROL_ATTR)


def process_execution_table() -> dict[str, object]:
    """Return owner-tagged executable state records."""

    return _anchor_table(_EXECUTION_ATTR)


def process_infrastructure_table() -> dict[str, object]:
    """Return explicitly process-lifetime native infrastructure."""

    return _anchor_table(_INFRASTRUCTURE_ATTR)


def _normalize_namespace(namespace: str) -> str:
    normalized = namespace.strip(".")
    if not normalized:
        raise RuntimeError("Nexus Web shared namespace must be non-empty.")
    if normalized == WEB_SHARED_NAMESPACE_PREFIX or normalized.startswith(f"{WEB_SHARED_NAMESPACE_PREFIX}."):
        return normalized
    raise RuntimeError(f"Nexus Web shared namespace must start with {WEB_SHARED_NAMESPACE_PREFIX!r}.")


def _normalize_name(name: str) -> str:
    normalized = name.strip(".")
    if not normalized:
        raise RuntimeError("Nexus Web shared slot name must be non-empty.")
    return normalized


def shared_slot_key(namespace: str, name: str) -> str:
    """Return the fully qualified Web-owned slot key."""

    return f"{_normalize_namespace(namespace)}.{_normalize_name(name)}"


def setdefault_process_infrastructure(
    *,
    namespace: str,
    name: str,
    infrastructure_kind: str,
    infrastructure_abi: int,
    factory: Callable[[], _T],
) -> _T:
    """Publish one ABI-checked process-lifetime native/FFI object."""

    key = shared_slot_key(namespace, name)
    table = process_infrastructure_table()
    kind = infrastructure_kind.strip()
    if not kind:
        raise RuntimeError("Nexus Web process infrastructure kind must be non-empty.")
    if type(infrastructure_abi) is not int or infrastructure_abi <= 0:
        raise RuntimeError("Nexus Web process infrastructure ABI must be a positive integer.")
    raw = table.get(key)
    if raw is None:
        record: dict[str, object] = {
            "marker": _INFRASTRUCTURE_MARKER,
            "infrastructure_kind": kind,
            "infrastructure_abi": infrastructure_abi,
            "value": factory(),
        }
        table.setdefault(key, record)
        raw = table[key]
    if not isinstance(raw, dict):
        raise RuntimeError(f"Nexus Web process infrastructure slot is invalid: {key}.")
    record = cast(dict[str, object], raw)
    if (
        record.get("marker") != _INFRASTRUCTURE_MARKER
        or record.get("infrastructure_kind") != kind
        or record.get("infrastructure_abi") != infrastructure_abi
        or "value" not in record
    ):
        raise RuntimeError(f"Nexus Web process infrastructure identity mismatch: {key}.")
    return cast(_T, record["value"])


__all__ = [
    "process_anchor",
    "process_control_table",
    "process_execution_table",
    "process_infrastructure_table",
    "setdefault_process_infrastructure",
    "shared_slot_key",
]
