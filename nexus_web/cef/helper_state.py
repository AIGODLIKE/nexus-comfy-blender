"""Persisted identity for local CEF helper processes."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TypeAlias, TypeGuard, cast

from ..contracts.json import JSONScalar, JSONScalarObject, is_json_scalar
from ..identity.paths import WebHelperDataPaths

HELPER_STATE_FILE = "helper-state.json"

_HELPER_IDENTITY_JSON_KIND = "json_kind"
_REQUIRED_STR_JSON_KIND = "required_str"
_OPTIONAL_STR_JSON_KIND = "optional_str"
_REQUIRED_INT_JSON_KIND = "required_int"
_OPTIONAL_INT_JSON_KIND = "optional_int"


@dataclass(frozen=True, slots=True)
class PersistedHelperIdentity:
    """Persisted identity of the last helper owned by this runtime data root."""

    runtime_id: str = field(metadata={_HELPER_IDENTITY_JSON_KIND: _REQUIRED_STR_JSON_KIND})
    process_token: str | None = field(metadata={_HELPER_IDENTITY_JSON_KIND: _OPTIONAL_STR_JSON_KIND})
    helper_pid: int = field(metadata={_HELPER_IDENTITY_JSON_KIND: _REQUIRED_INT_JSON_KIND})
    helper_process_group: int | None = field(metadata={_HELPER_IDENTITY_JSON_KIND: _OPTIONAL_INT_JSON_KIND})
    host_pid: int = field(metadata={_HELPER_IDENTITY_JSON_KIND: _REQUIRED_INT_JSON_KIND})
    executable: str = field(metadata={_HELPER_IDENTITY_JSON_KIND: _REQUIRED_STR_JSON_KIND})


@dataclass(frozen=True, slots=True)
class HelperStateIdentity:
    """Runtime identity used to persist one launched helper process."""

    runtime_id: str
    helper_pid: int
    helper_process_group: int | None
    host_pid: int
    executable: Path
    process_token: str | None = None


_PersistedHelperIdentityArgs: TypeAlias = tuple[
    str,
    str | None,
    int,
    int | None,
    int,
    str,
]


class _InvalidHelperIdentityValue:
    pass


_INVALID_HELPER_IDENTITY_VALUE = _InvalidHelperIdentityValue()


def helper_state_path(helper_paths: WebHelperDataPaths) -> Path:
    """Return the persisted helper state path for a runtime namespace."""

    return helper_paths.state_dir / HELPER_STATE_FILE


def _persisted_helper_identity_payload(identity: PersistedHelperIdentity) -> JSONScalarObject:
    payload: JSONScalarObject = {}
    for item in fields(PersistedHelperIdentity):
        value = getattr(identity, item.name)
        parsed_value = _parse_persisted_helper_identity_value(
            item.metadata.get(_HELPER_IDENTITY_JSON_KIND),
            value,
        )
        if isinstance(parsed_value, _InvalidHelperIdentityValue):
            raise TypeError(f"persisted helper identity field {item.name!r} does not match its JSON schema")
        payload[item.name] = parsed_value
    return payload


def _validated_persisted_helper_identity_values(payload: JSONScalarObject) -> JSONScalarObject | None:
    values: JSONScalarObject = {}
    for item in fields(PersistedHelperIdentity):
        parsed_value = _parse_persisted_helper_identity_value(
            item.metadata.get(_HELPER_IDENTITY_JSON_KIND),
            payload.get(item.name),
        )
        if isinstance(parsed_value, _InvalidHelperIdentityValue):
            return None
        values[item.name] = parsed_value
    return values


def _parse_persisted_helper_identity_value(
    kind: object,
    value: object,
) -> JSONScalar | _InvalidHelperIdentityValue:
    if kind == _REQUIRED_STR_JSON_KIND and isinstance(value, str):
        return value
    if kind == _OPTIONAL_STR_JSON_KIND and (value is None or isinstance(value, str)):
        return value
    if kind == _REQUIRED_INT_JSON_KIND and _is_json_int(value):
        return value
    if kind == _OPTIONAL_INT_JSON_KIND and (value is None or _is_json_int(value)):
        return value
    return _INVALID_HELPER_IDENTITY_VALUE


def _persisted_helper_identity_from_values(values: JSONScalarObject) -> PersistedHelperIdentity:
    args = tuple(values[item.name] for item in fields(PersistedHelperIdentity))
    return PersistedHelperIdentity(*cast(_PersistedHelperIdentityArgs, args))


def write_helper_state(
    helper_paths: WebHelperDataPaths,
    identity: HelperStateIdentity,
) -> None:
    """Persist the helper identity used for later stale-process cleanup."""

    persisted_identity = PersistedHelperIdentity(
        runtime_id=identity.runtime_id,
        process_token=identity.process_token,
        helper_pid=identity.helper_pid,
        helper_process_group=identity.helper_process_group,
        host_pid=identity.host_pid,
        executable=str(identity.executable),
    )
    payload = _persisted_helper_identity_payload(persisted_identity)
    path = helper_state_path(helper_paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.parent / f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        temp_path.write_text(json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temp_path, path)
    except OSError as exc:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as cleanup_exc:
            raise OSError(f"{exc}; helper state temporary file cleanup failed: {cleanup_exc}") from exc
        raise


def clear_helper_state(helper_paths: WebHelperDataPaths) -> None:
    """Remove the persisted helper state if present."""

    try:
        helper_state_path(helper_paths).unlink()
    except FileNotFoundError:
        return


def read_helper_state(helper_paths: WebHelperDataPaths) -> PersistedHelperIdentity | None:
    return read_helper_state_file(helper_state_path(helper_paths))


def read_helper_state_file(path: Path) -> PersistedHelperIdentity | None:
    try:
        raw_payload: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not _is_json_object(raw_payload):
        return None
    values = _validated_persisted_helper_identity_values(raw_payload)
    if values is None:
        return None
    return _persisted_helper_identity_from_values(values)


def _is_json_object(value: object) -> TypeGuard[JSONScalarObject]:
    if not isinstance(value, Mapping):
        return False
    mapping = cast(Mapping[object, object], value)
    for key, item in mapping.items():
        if not isinstance(key, str) or not is_json_scalar(item):
            return False
    return True


def _is_json_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


__all__ = [
    "HELPER_STATE_FILE",
    "HelperStateIdentity",
    "PersistedHelperIdentity",
    "clear_helper_state",
    "helper_state_path",
    "read_helper_state",
    "read_helper_state_file",
    "write_helper_state",
]
