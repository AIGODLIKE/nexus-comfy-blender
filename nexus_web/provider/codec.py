"""Neutral payload codec for calls crossing installed Nexus Web copies."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import Field, fields, is_dataclass
from enum import Enum
from importlib import import_module
from pathlib import Path
from typing import ClassVar, Protocol, TypeGuard, cast

from ..contracts.errors import WebRuntimeUnavailableError, WebSessionError
from ..identity.resolution import current_package_root, web_package_index

_TYPE_MARKER = "nexus_web.type/v1"
_ENUM_MARKER = "nexus_web.enum/v1"
_PATH_MARKER = "nexus_web.path/v1"
_ERROR_MARKER = "nexus_web.error/v1"
_VALUE_ERROR_MARKER = "nexus_web.exception/v1"
_LIST_MARKER = "nexus_web.list/v1"
_TUPLE_MARKER = "nexus_web.tuple/v1"


class _DataclassInstance(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


class ProviderOperationError(RuntimeError):
    """Caller-local projection of a structured provider failure."""

    code: str

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _local_root() -> str:
    return current_package_root(package_name=__package__, module_name=__name__)


def _type_key(value_type: type[object]) -> str:
    parts = tuple(value_type.__module__.split("."))
    try:
        index = web_package_index(parts)
    except ValueError as exc:
        raise RuntimeError(f"Nexus Web provider cannot encode foreign type: {value_type.__module__}.") from exc
    return f"{'.'.join(parts[index + 1 :])}:{value_type.__qualname__}"


def _resolve_type(type_key: str) -> type[object]:
    module_suffix, separator, qualname = type_key.partition(":")
    if not separator or not module_suffix or not qualname or "<locals>" in qualname:
        raise RuntimeError("Nexus Web neutral type key is invalid.")
    allowed_modules = {"area_targets", "public", "windowing"}
    allowed_packages = ("contracts.", "host.", "runtime.")
    if module_suffix not in allowed_modules and not module_suffix.startswith(allowed_packages):
        raise RuntimeError(f"Nexus Web neutral type is outside the provider contract: {module_suffix}.")
    module = import_module(f"{_local_root()}.{module_suffix}")
    value: object = module
    for part in qualname.split("."):
        value = getattr(value, part)
    if not isinstance(value, type):
        raise RuntimeError("Nexus Web neutral type target is not a class.")
    return cast(type[object], value)


def encode_neutral(value: object) -> object:
    """Encode Nexus-owned declarations/results into basic process values."""

    if _is_passthrough_capability(value):
        return value
    if isinstance(value, Path):
        return (_PATH_MARKER, str(value))
    if isinstance(value, Enum):
        return (_ENUM_MARKER, _type_key(type(value)), encode_neutral(value.value))
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value
    if isinstance(value, BaseException):
        raw_code = getattr(value, "code", None)
        code = raw_code.value if isinstance(raw_code, Enum) else raw_code
        return (_VALUE_ERROR_MARKER, code if isinstance(code, str) else "", str(value))
    if is_dataclass(value) and not isinstance(value, type):
        return _encode_dataclass(value)
    return _encode_collection(value)


def _encode_dataclass(value: object) -> tuple[object, ...]:
    encoded_fields: list[tuple[str, object]] = []
    for field in fields(cast(_DataclassInstance, value)):
        field_value = cast(object, getattr(value, field.name))
        if field_value is None and field.metadata.get("omit_if_none") is True:
            continue
        encoded_fields.append((field.name, encode_neutral(field_value)))
    return _TYPE_MARKER, _type_key(type(value)), tuple(encoded_fields)


def _encode_collection(value: object) -> object:
    if isinstance(value, tuple):
        return _TUPLE_MARKER, tuple(encode_neutral(item) for item in cast(tuple[object, ...], value))
    if isinstance(value, list):
        return _LIST_MARKER, tuple(encode_neutral(item) for item in cast(list[object], value))
    if isinstance(value, Mapping):
        encoded: dict[str, object] = {}
        for key, item in cast(Mapping[object, object], value).items():
            if not isinstance(key, str):
                raise RuntimeError("Nexus Web neutral dictionaries require string keys.")
            encoded[key] = encode_neutral(item)
        return encoded
    raise RuntimeError(f"Nexus Web provider cannot encode value of type {type(value).__name__}.")


def decode_neutral(value: object) -> object:
    """Rebuild Nexus-owned values with the calling copy's classes."""

    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value
    if _is_callable_capability(value, "__nexus_web_action_resource_capability__"):
        from .callbacks import action_resource_proxy

        return action_resource_proxy(value)
    if _is_passthrough_capability(value):
        return value
    if isinstance(value, dict):
        return {key: decode_neutral(item) for key, item in cast(dict[str, object], value).items()}
    if not isinstance(value, tuple):
        raise RuntimeError("Nexus Web neutral payload contains an unsupported object.")
    items = cast(tuple[object, ...], value)
    return _decode_tuple(items)


def _decode_tuple(items: tuple[object, ...]) -> object:
    if len(items) == 2:
        return _decode_pair(items)
    if len(items) == 3:
        return _decode_triple(items)
    raise RuntimeError("Nexus Web neutral tuple record is invalid.")


def _decode_pair(items: tuple[object, ...]) -> object:
    if items[0] == _PATH_MARKER and isinstance(items[1], str):
        return Path(items[1])
    if items[0] == _LIST_MARKER and isinstance(items[1], tuple):
        return [decode_neutral(item) for item in cast(tuple[object, ...], items[1])]
    if items[0] == _TUPLE_MARKER and isinstance(items[1], tuple):
        return tuple(decode_neutral(item) for item in cast(tuple[object, ...], items[1]))
    raise RuntimeError("Nexus Web neutral tuple record is invalid.")


def _decode_triple(items: tuple[object, ...]) -> object:
    if items[0] == _VALUE_ERROR_MARKER:
        return _decode_value_error(items[1], items[2])
    if items[0] == _ENUM_MARKER:
        return _decode_enum(items[1], items[2])
    if items[0] == _TYPE_MARKER:
        return _decode_dataclass(items[1], items[2])
    raise RuntimeError("Nexus Web neutral tuple record is invalid.")


def _decode_value_error(raw_code: object, raw_message: object) -> RuntimeError:
    if not isinstance(raw_code, str) or not isinstance(raw_message, str):
        raise RuntimeError("Nexus Web neutral exception payload is invalid.")
    if raw_code:
        return ProviderOperationError(raw_code, raw_message)
    return RuntimeError(raw_message)


def _is_callable_capability(value: object, marker: str) -> bool:
    return getattr(value, marker, None) is True and callable(getattr(value, "invoke", None))


def _is_passthrough_capability(value: object) -> bool:
    return (
        _is_callable_capability(value, "__nexus_web_callback_capability__")
        or _is_callable_capability(value, "__nexus_web_action_resource_capability__")
        or getattr(value, "__nexus_web_opaque_capability__", None) is True
    )


def _decode_enum(type_key: object, raw_value: object) -> object:
    if not isinstance(type_key, str):
        raise RuntimeError("Nexus Web neutral enum key is invalid.")
    enum_type = _resolve_type(type_key)
    if not issubclass(enum_type, Enum):
        raise RuntimeError("Nexus Web neutral enum target is invalid.")
    return enum_type(decode_neutral(raw_value))


def _decode_dataclass(type_key: object, raw_fields: object) -> object:
    if not isinstance(type_key, str) or not isinstance(raw_fields, tuple):
        raise RuntimeError("Nexus Web neutral record is invalid.")
    target_type = _resolve_type(type_key)
    if not is_dataclass(target_type):
        raise RuntimeError("Nexus Web neutral record target is invalid.")
    kwargs: dict[str, object] = {}
    for raw_pair in cast(tuple[object, ...], raw_fields):
        if not isinstance(raw_pair, tuple):
            raise RuntimeError("Nexus Web neutral record fields are invalid.")
        pair = cast(tuple[object, ...], raw_pair)
        if len(pair) != 2 or not isinstance(pair[0], str):
            raise RuntimeError("Nexus Web neutral record fields are invalid.")
        kwargs[pair[0]] = decode_neutral(pair[1])
    return target_type(**kwargs)


def encode_error(error: RuntimeError) -> tuple[object, ...]:
    """Encode an expected provider failure without exporting its class."""

    if isinstance(error, WebSessionError):
        return (_ERROR_MARKER, "web_session", error.code.value, str(error))
    if isinstance(error, WebRuntimeUnavailableError):
        return (_ERROR_MARKER, "runtime_unavailable", str(error))
    raw_code = getattr(error, "code", None)
    code = raw_code.value if isinstance(raw_code, Enum) else raw_code
    if isinstance(code, str) and code:
        return (_ERROR_MARKER, "structured", code, str(error))
    return (_ERROR_MARKER, "runtime", str(error))


def _is_error_envelope(value: object) -> TypeGuard[tuple[object, ...]]:
    if not isinstance(value, tuple):
        return False
    items = cast(tuple[object, ...], value)
    return bool(items) and items[0] == _ERROR_MARKER


def raise_decoded_error(value: object) -> None:
    """Raise a caller-copy exception from a neutral error envelope."""

    if not _is_error_envelope(value):
        raise RuntimeError("Nexus Web provider error envelope is invalid.")
    if len(value) == 4:
        _raise_four_part_error(value)
    if len(value) == 3:
        _raise_three_part_error(value)
    raise RuntimeError("Nexus Web provider error envelope is invalid.")


def _raise_four_part_error(value: tuple[object, ...]) -> None:
    if not isinstance(value[2], str) or not isinstance(value[3], str):
        raise RuntimeError("Nexus Web provider error envelope is invalid.")
    if value[1] == "web_session":
        raise WebSessionError(value[2], value[3])
    if value[1] == "structured":
        raise ProviderOperationError(value[2], value[3])
    raise RuntimeError("Nexus Web provider error envelope is invalid.")


def _raise_three_part_error(value: tuple[object, ...]) -> None:
    if not isinstance(value[2], str):
        raise RuntimeError("Nexus Web provider error envelope is invalid.")
    if value[1] == "runtime_unavailable":
        raise WebRuntimeUnavailableError(value[2])
    if value[1] == "runtime":
        raise RuntimeError(value[2])
    raise RuntimeError("Nexus Web provider error envelope is invalid.")


__all__ = ["decode_neutral", "encode_error", "encode_neutral", "raise_decoded_error"]
