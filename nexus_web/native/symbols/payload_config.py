"""Payload and cache config parsing for Windows Blender symbols."""

from __future__ import annotations

import json
from json import JSONDecodeError
from pathlib import Path
from typing import NoReturn, cast

from ...contracts.errors import WebSessionErrorCode
from . import payload as _payload
from .contract import (
    CONSTANT_ID_BY_NAME,
    OFFSET_ID_BY_NAME,
    REQUIRED_CONSTANTS,
    REQUIRED_OFFSETS,
    REQUIRED_SYMBOLS,
    SYMBOL_ID_BY_NAME,
)
from .fsutil import _windows_extended_path
from .models import (
    _CACHE_FORMAT_VERSION,
    _EXTRACTOR_BUILD_VERSION,
    BlenderConstantEntry,
    BlenderOffsetEntry,
    BlenderSymbolEntry,
    BlenderSymbolResolverError,
    BlenderSymbolsConfig,
    SymbolResolverErrorCode,
)
from .payload import JsonObject, JsonValue, PeRsdsIdentity, SymbolPayloadError

__all__ = [
    "_cache_payload",
    "_config_from_entry",
    "_json_int",
    "_json_object",
    "_json_str",
    "_raise_payload_error",
    "_read_json",
]

_UINT32_MAX = 0xFFFFFFFF
_INT32_MAX = 0x7FFFFFFF


def _raise_payload_error(exc: SymbolPayloadError, path: Path | None = None) -> NoReturn:
    raise BlenderSymbolResolverError(exc.code, exc.message, path) from exc


def _json_object(value: JsonValue, label: str) -> JsonObject:
    try:
        return _payload.json_object(value, label)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)


def _json_str(value: JsonValue, label: str) -> str:
    try:
        return _payload.json_str(value, label)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)


def _json_int(value: JsonValue, label: str) -> int:
    try:
        return _payload.json_int(value, label)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)


def _json_uint32(
    value: JsonValue,
    label: str,
    *,
    code: SymbolResolverErrorCode,
    allow_zero: bool,
) -> int:
    result = _json_int(value, label)
    if result < 0 or result > _UINT32_MAX or (result == 0 and not allow_zero):
        raise BlenderSymbolResolverError(code, f"{label} is outside the supported uint32 range")
    return result


def _json_non_negative_int32(value: JsonValue, label: str, *, code: SymbolResolverErrorCode) -> int:
    result = _json_int(value, label)
    if result < 0 or result > _INT32_MAX:
        raise BlenderSymbolResolverError(code, f"{label} is outside the supported int32 range")
    return result


def _read_json(path: Path) -> JsonObject:
    try:
        with open(_windows_extended_path(path), encoding="utf-8-sig") as handle:
            raw_json = json.load(handle)
    except (OSError, JSONDecodeError) as exc:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
            f"could not read symbol config: {path}",
        ) from exc
    return _json_object(cast(JsonValue, raw_json), str(path))


def _symbol_entries(raw_symbols: JsonObject) -> tuple[BlenderSymbolEntry, ...]:
    entries: list[BlenderSymbolEntry] = []
    for symbol in REQUIRED_SYMBOLS:
        raw = _json_object(raw_symbols.get(symbol.name), f"symbol {symbol.name}")
        rva = _json_uint32(
            raw.get("rva"),
            f"symbol {symbol.name} rva",
            code=WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_MISSING,
            allow_zero=False,
        )
        entries.append(BlenderSymbolEntry(id=SYMBOL_ID_BY_NAME[symbol.name], rva=rva))
    return tuple(entries)


def _offset_entries(raw_offsets: JsonObject) -> tuple[BlenderOffsetEntry, ...]:
    entries: list[BlenderOffsetEntry] = []
    for offset in REQUIRED_OFFSETS:
        raw = _json_object(raw_offsets.get(offset.name), f"offset {offset.name}")
        value = _json_uint32(
            raw.get("offset"),
            f"offset {offset.name}",
            code=WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_MISSING,
            allow_zero=True,
        )
        entries.append(BlenderOffsetEntry(id=OFFSET_ID_BY_NAME[offset.name], offset=value))
    return tuple(entries)


def _constant_entries(raw_constants: JsonObject) -> tuple[BlenderConstantEntry, ...]:
    entries: list[BlenderConstantEntry] = []
    for constant in REQUIRED_CONSTANTS:
        raw = _json_object(raw_constants.get(constant.name), f"constant {constant.name}")
        value = _json_non_negative_int32(
            raw.get("value"),
            f"constant {constant.name}",
            code=WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_MISSING,
        )
        entries.append(BlenderConstantEntry(id=CONSTANT_ID_BY_NAME[constant.name], value=value))
    return tuple(entries)


def _config_from_entry(source: str, identity: PeRsdsIdentity, entry: JsonObject) -> BlenderSymbolsConfig:
    try:
        parsed = _payload.payload_from_entry(entry, identity, label=source)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)
    symbol_entries = _symbol_entries(parsed.symbols)
    offset_entries = _offset_entries(parsed.offsets)
    constant_entries = _constant_entries(parsed.constants)
    return BlenderSymbolsConfig(
        source=source,
        pdb_guid=identity.pdb_guid,
        pdb_age=identity.pdb_age,
        pdb_path=identity.pdb_path,
        symbol_entries=symbol_entries,
        offset_entries=offset_entries,
        constant_entries=constant_entries,
    )


def _cache_payload(
    *,
    identity: PeRsdsIdentity,
    symbols: JsonObject,
    offsets: JsonObject,
    constants: JsonObject,
    exe_path: Path,
    pdb_dir: Path | None,
    constant_source: str,
) -> JsonObject:
    try:
        return _payload.cache_payload(
            identity=identity,
            symbols=symbols,
            offsets=offsets,
            constants=constants,
            exe_path=exe_path,
            pdb_dir=pdb_dir,
            constant_source=constant_source,
            cache_format_version=_CACHE_FORMAT_VERSION,
            extractor_build_version=_EXTRACTOR_BUILD_VERSION,
        )
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)
