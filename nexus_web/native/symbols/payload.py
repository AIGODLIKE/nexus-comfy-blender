"""Shared Windows Blender symbol payload parsing and validation."""

from __future__ import annotations

import struct
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, TypeAlias, cast

from ...contracts.errors import WebSessionErrorCode
from ...contracts.json import JSONValue
from .contract import (
    EXTRACTOR_BUILD_VERSION,
    PINNED_STABLE_CONSTANT_NAMES,
    REQUIRED_CONSTANT_NAMES,
    REQUIRED_OFFSET_NAMES,
    REQUIRED_SYMBOL_NAMES,
    SCHEMA_VERSION,
    SEMANTIC_EVIDENCE_STRATEGIES,
    TARGET_SET,
)

JsonValue: TypeAlias = JSONValue
JsonObject: TypeAlias = dict[str, JsonValue]

CACHE_FORMAT_VERSION = 5
CONSTANT_SOURCE_EXTRACTOR = "extractor"
TRUSTED_CONSTANT_SOURCES = frozenset({CONSTANT_SOURCE_EXTRACTOR})
EVIDENCE_SOURCE_BINARY = "binary"
EVIDENCE_SOURCE_PDB = "pdb"
EVIDENCE_SOURCE_PINNED_STABLE_ENUM = "pinned_stable_enum"
TRUSTED_CONSTANT_EVIDENCE_SOURCES = frozenset({EVIDENCE_SOURCE_BINARY, EVIDENCE_SOURCE_PINNED_STABLE_ENUM})
TRUSTED_OFFSET_EVIDENCE_SOURCES = frozenset({EVIDENCE_SOURCE_BINARY})
TRUSTED_SYMBOL_EVIDENCE_SOURCES = frozenset({EVIDENCE_SOURCE_PDB})

_RSDS_SIGNATURE = b"RSDS"
_HIGH_CONFIDENCE = "high"
_MEDIUM_CONFIDENCE = "medium"
_UINT32_MAX, _INT32_MAX = 0xFFFFFFFF, 0x7FFFFFFF


class SymbolPayloadError(RuntimeError):
    """Raised when a symbol payload is incomplete or unsafe to use."""

    def __init__(self, code: WebSessionErrorCode | str, message: str) -> None:
        self.code = code if isinstance(code, WebSessionErrorCode) else WebSessionErrorCode(code)
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class PeRsdsIdentity:
    pdb_guid: str
    pdb_age: int
    pdb_path: str

    @property
    def key(self) -> str:
        return f"{self.pdb_guid}:{self.pdb_age}"


@dataclass(frozen=True, slots=True)
class SymbolPayload:
    symbols: JsonObject
    offsets: JsonObject
    constants: JsonObject
    constant_source: str


def json_object(value: JsonValue, label: str) -> JsonObject:
    if not isinstance(value, dict):
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} must be an object")
    return cast(JsonObject, value)


def json_str(value: JsonValue, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        requirement = "a string" if allow_empty else "a non-empty string"
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} must be {requirement}")
    return value


def json_int(value: JsonValue, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} must be an integer")
    return value


def read_at(handle: BinaryIO, offset: int, size: int) -> bytes:
    handle.seek(offset)
    data = handle.read(size)
    if len(data) != size:
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING, "unexpected end of blender.exe")
    return data


def u16(data: bytes, offset: int) -> int:
    return cast(int, struct.unpack_from("<H", data, offset)[0])


def u32(data: bytes, offset: int) -> int:
    return cast(int, struct.unpack_from("<I", data, offset)[0])


def rva_to_file_offset(sections: list[dict[str, int]], rva: int) -> int | None:
    for section in sections:
        start = section["virtual_address"]
        size = section["raw_size"]
        if size and start <= rva < start + size:
            return section["raw_pointer"] + (rva - start)
    return None


def _default_open_binary(path: Path) -> BinaryIO:
    return path.open("rb")


@dataclass(frozen=True, slots=True)
class _PeDebugLayout:
    section_count: int
    section_offset: int
    debug_rva: int
    debug_size: int


def _pe_debug_layout(handle: BinaryIO) -> _PeDebugLayout:
    dos = read_at(handle, 0, 64)
    if dos[:2] != b"MZ":
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING, "selected executable is not a PE file"
        )
    pe_offset = u32(dos, 0x3C)
    if read_at(handle, pe_offset, 4) != b"PE\0\0":
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING, "PE signature was not found")
    file_header = read_at(handle, pe_offset + 4, 20)
    section_count = u16(file_header, 2)
    optional_size = u16(file_header, 16)
    optional = read_at(handle, pe_offset + 24, optional_size)
    magic = u16(optional, 0)
    data_dir_offset = 112 if magic == 0x20B else 96 if magic == 0x10B else None
    if data_dir_offset is None:
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING, "unsupported PE optional header")
    debug_dir_offset = data_dir_offset + 6 * 8
    return _PeDebugLayout(
        section_count=section_count,
        section_offset=pe_offset + 24 + optional_size,
        debug_rva=u32(optional, debug_dir_offset),
        debug_size=u32(optional, debug_dir_offset + 4),
    )


def _pe_sections(handle: BinaryIO, layout: _PeDebugLayout) -> list[dict[str, int]]:
    sections: list[dict[str, int]] = []
    for index in range(layout.section_count):
        raw = read_at(handle, layout.section_offset + index * 40, 40)
        sections.append(
            {
                "virtual_size": u32(raw, 8),
                "virtual_address": u32(raw, 12),
                "raw_size": u32(raw, 16),
                "raw_pointer": u32(raw, 20),
            }
        )
    return sections


def _decode_pdb_path(raw_path: bytes) -> str:
    try:
        return raw_path.decode("utf-8")
    except UnicodeDecodeError:
        return raw_path.decode("mbcs", errors="replace")


def _rsds_identity(handle: BinaryIO, layout: _PeDebugLayout) -> PeRsdsIdentity | None:
    debug_file_offset = rva_to_file_offset(_pe_sections(handle, layout), layout.debug_rva)
    if debug_file_offset is None:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING,
            "debug directory could not be mapped",
        )
    for index in range(layout.debug_size // 28):
        entry = read_at(handle, debug_file_offset + index * 28, 28)
        data_size = u32(entry, 16)
        data_pointer = u32(entry, 24)
        if u32(entry, 12) != 2 or data_size < 24 or data_pointer == 0:
            continue
        codeview = read_at(handle, data_pointer, data_size)
        if codeview[:4] != _RSDS_SIGNATURE:
            continue
        return PeRsdsIdentity(
            pdb_guid="{" + str(uuid.UUID(bytes_le=codeview[4:20])).upper() + "}",
            pdb_age=u32(codeview, 20),
            pdb_path=_decode_pdb_path(codeview[24:].split(b"\0", 1)[0]),
        )
    return None


def read_pe_rsds(exe_path: Path, open_binary: Callable[[Path], BinaryIO] | None = None) -> PeRsdsIdentity:
    """Read the PE RSDS PDB identity embedded in ``blender.exe``."""

    opener: Callable[[Path], BinaryIO] = open_binary if open_binary is not None else _default_open_binary
    identity: PeRsdsIdentity | None = None
    try:
        with opener(exe_path) as handle:
            identity = _rsds_identity(handle, _pe_debug_layout(handle))
    except struct.error as exc:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING, "malformed PE debug directory"
        ) from exc
    except OSError as exc:
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_BLENDER_EXE_NOT_FOUND, str(exc)) from exc
    if identity is not None:
        return identity
    raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING, "RSDS debug record was not found")


def _require_uint32(value: int, label: str, *, allow_zero: bool) -> None:
    if value < 0 or value > _UINT32_MAX or (value == 0 and not allow_zero):
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} is outside the supported uint32 range"
        )


def _require_int32_non_negative(value: int, label: str) -> None:
    if value < 0 or value > _INT32_MAX:
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_MISSING, f"{label} has an invalid value")


def _require_extractor_evidence(
    raw: JsonObject,
    label: str,
    *,
    allowed_sources: frozenset[str],
    medium_confidence_sources: frozenset[str] = frozenset(),
) -> str:
    confidence = json_str(raw.get("confidence"), f"{label} confidence")
    evidence = json_object(raw.get("evidence"), f"{label} evidence")
    source = json_str(evidence.get("source"), f"{label} evidence source")
    if source not in allowed_sources:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
            f"{label} has untrusted evidence source {source}",
        )
    if confidence == _HIGH_CONFIDENCE:
        _require_semantic_evidence(raw, evidence, label)
        return source
    if source in medium_confidence_sources and confidence == _MEDIUM_CONFIDENCE:
        return source
    raise SymbolPayloadError(
        WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
        f"{label} has insufficient confidence and will not be cached",
    )


def _require_semantic_evidence(raw: JsonObject, evidence: JsonObject, label: str) -> None:
    expected = SEMANTIC_EVIDENCE_STRATEGIES.get(label)
    if expected is None:
        return
    if evidence.get("strategy") != expected or raw.get("strategy") != expected:
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} strategy mismatch")
    counts = json_int(raw.get("candidate_count"), label), json_int(evidence.get("candidate_count"), label)
    if counts != (1, 1):
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} is not unique")
    for field in ("function_rva", "instruction_rva"):
        value = json_int(evidence.get(field), f"{label} {field}")
        _require_uint32(value, label, allow_zero=expected == "texture_format_named_data" and field == "function_rva")
        if raw.get(field) != value:
            raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} anchor mismatch")
    if expected == "vktexture_argument_store":
        bits = json_int(evidence.get("store_bits"), f"{label} store width")
        parameter = json_int(evidence.get("parameter_index"), f"{label} parameter")
        pairs = {(64, 2)} if label == "offset vk_texture.image" else {(8, 3), (8, 4)}
        if (bits, parameter) not in pairs:
            raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} argument mismatch")
        _require_uint32(json_int(evidence.get("base_function_rva"), label), label, allow_zero=False)
        base = json_int(evidence.get("base_offset"), label)
        _require_uint32(base, label, allow_zero=True)
        if raw.get("offset") == base:
            raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} aliases the base format")
    else:
        _require_uint32(json_int(evidence.get("table_rva"), label), label, allow_zero=False)
        count = json_int(evidence.get("table_entries"), label)
        value = json_int(raw.get("value"), label)
        if not 1 <= count <= 256 or not 0 <= value < (256 if expected == "texture_format_named_data" else count):
            raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, f"{label} lacks a bounded table")


def _require_extractor_build(raw: JsonObject, label: str, *, extractor_build_version: str) -> None:
    actual = json_str(raw.get("extractor_build"), f"{label} extractor_build")
    if actual != extractor_build_version:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
            f"{label} was produced by an unsupported extractor build",
        )


def symbols_from_symbol_map(raw_symbols: JsonObject, *, require_evidence: bool = True) -> JsonObject:
    symbols: JsonObject = {}
    for name, raw_value in raw_symbols.items():
        value = json_object(raw_value, f"symbol {name}")
        if "rva" not in value:
            continue
        if require_evidence:
            _require_extractor_evidence(
                value,
                f"symbol {name}",
                allowed_sources=TRUSTED_SYMBOL_EVIDENCE_SOURCES,
            )
        rva = json_int(value.get("rva"), f"symbol {name} rva")
        _require_uint32(rva, f"symbol {name} rva", allow_zero=False)
        rva_hex_value = value.get("rva_hex")
        rva_hex = json_str(rva_hex_value, f"symbol {name} rva_hex") if rva_hex_value is not None else f"0x{rva:X}"
        symbols[name] = {"rva": rva, "rva_hex": rva_hex}
    return symbols


def offsets_from_offset_map(raw_offsets: JsonObject, *, require_evidence: bool = True) -> JsonObject:
    offsets: JsonObject = {}
    for name, raw_value in raw_offsets.items():
        value = json_object(raw_value, f"offset {name}")
        if "offset" not in value:
            continue
        if require_evidence:
            _require_extractor_evidence(
                value,
                f"offset {name}",
                allowed_sources=TRUSTED_OFFSET_EVIDENCE_SOURCES,
            )
        offset = json_int(value.get("offset"), f"offset {name} offset")
        _require_uint32(offset, f"offset {name} offset", allow_zero=True)
        offset_hex_value = value.get("offset_hex")
        offset_hex = (
            json_str(offset_hex_value, f"offset {name} offset_hex") if offset_hex_value is not None else f"0x{offset:X}"
        )
        offsets[name] = {"offset": offset, "offset_hex": offset_hex}
    if require_evidence and {"vk_texture.device_format", "vk_texture.image"} <= raw_offsets.keys():
        format_field = json_object(raw_offsets["vk_texture.device_format"], "texture format")
        image_field = json_object(raw_offsets["vk_texture.image"], "texture image")
        format_proof = json_object(format_field.get("evidence"), "texture format evidence")
        image_proof = json_object(image_field.get("evidence"), "texture image evidence")
        if any(
            format_proof.get(field) != image_proof.get(field)
            for field in ("function_rva", "base_function_rva", "base_offset")
        ) or format_field.get("offset") == image_field.get("offset"):
            raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, "texture field evidence conflicts")
    return offsets


def constants_from_constant_map(raw_constants: JsonObject, *, require_evidence: bool = True) -> JsonObject:
    constants: JsonObject = {}
    for name, raw_value in raw_constants.items():
        value = json_object(raw_value, f"constant {name}")
        if "value" not in value:
            continue
        if require_evidence:
            evidence_source = _require_extractor_evidence(
                value,
                f"constant {name}",
                allowed_sources=TRUSTED_CONSTANT_EVIDENCE_SOURCES,
                medium_confidence_sources=frozenset({EVIDENCE_SOURCE_PINNED_STABLE_ENUM}),
            )
            if evidence_source == EVIDENCE_SOURCE_PINNED_STABLE_ENUM and name not in PINNED_STABLE_CONSTANT_NAMES:
                raise SymbolPayloadError(
                    WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
                    f"constant {name} uses pinned stable evidence outside the pinned set",
                )
        constant_value = json_int(value.get("value"), f"constant {name} value")
        _require_int32_non_negative(constant_value, name)
        constants[name] = {"value": constant_value}
    return constants


def require_complete_symbols(symbols: JsonObject) -> JsonObject:
    missing = sorted(REQUIRED_SYMBOL_NAMES.difference(symbols))
    extra = sorted(set(symbols).difference(REQUIRED_SYMBOL_NAMES))
    if missing:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_MISSING,
            "missing required symbols: " + ", ".join(missing),
        )
    if extra:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
            "unexpected symbols for target set: " + ", ".join(extra),
        )
    return symbols


def require_complete_offsets(offsets: JsonObject) -> JsonObject:
    missing = sorted(REQUIRED_OFFSET_NAMES.difference(offsets))
    extra = sorted(set(offsets).difference(REQUIRED_OFFSET_NAMES))
    if missing:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_MISSING,
            "missing required offsets: " + ", ".join(missing),
        )
    if extra:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
            "unexpected offsets for target set: " + ", ".join(extra),
        )
    return offsets


def require_complete_constants(constants: JsonObject) -> JsonObject:
    missing = sorted(REQUIRED_CONSTANT_NAMES.difference(constants))
    extra = sorted(set(constants).difference(REQUIRED_CONSTANT_NAMES))
    if missing:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_MISSING,
            "missing required constants: " + ", ".join(missing),
        )
    if extra:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
            "unexpected constants for target set: " + ", ".join(extra),
        )
    return constants


def symbols_from_raw(raw: JsonObject) -> JsonObject:
    return require_complete_symbols(symbols_from_symbol_map(json_object(raw.get("symbols"), "raw symbols")))


def offsets_from_raw(raw: JsonObject) -> JsonObject:
    return require_complete_offsets(offsets_from_offset_map(json_object(raw.get("offsets"), "raw offsets")))


def constant_failure_code(raw: JsonObject) -> WebSessionErrorCode:
    raw_diagnostics = raw.get("constant_diagnostics")
    if isinstance(raw_diagnostics, dict):
        statuses: set[str] = set()
        for raw_value in raw_diagnostics.values():
            if not isinstance(raw_value, dict):
                continue
            status = raw_value.get("status")
            if isinstance(status, str) and status != "ok":
                statuses.add(status)
        if "function_missing" in statuses:
            return WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_FUNCTION_MISSING
        if "type_missing" in statuses:
            return WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_TYPE_MISSING
        if "param_missing" in statuses:
            return WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_PARAM_MISSING
        if "enum_missing" in statuses:
            return WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_ENUM_MISSING
        if "member_missing" in statuses:
            return WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_MEMBER_MISSING
        if "ambiguous" in statuses:
            return WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_AMBIGUOUS
    return WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_MISSING


def _constant_diagnostic_detail(name: str, raw_value: JsonValue) -> str | None:
    if not isinstance(raw_value, dict):
        return None
    status = raw_value.get("status")
    if status == "ok":
        return None
    parts = [name]
    if isinstance(status, str) and status:
        parts.append(f"status={status}")
    source_function = raw_value.get("source_function")
    if isinstance(source_function, str) and source_function:
        parts.append(f"function={source_function}")
    source_param_index = raw_value.get("source_param_index")
    if isinstance(source_param_index, int) and not isinstance(source_param_index, bool):
        parts.append(f"param={source_param_index}")
    for key, label in (
        ("expected_enum", "enum"),
        ("member", "member"),
        ("message", "message"),
    ):
        value = raw_value.get(key)
        if isinstance(value, str) and value:
            parts.append(f"{label}={value}")
    return " ".join(parts)


def constant_failure_message(raw: JsonObject) -> str:
    raw_diagnostics = raw.get("constant_diagnostics")
    if not isinstance(raw_diagnostics, dict):
        return "extractor did not provide constants"
    details: list[str] = []
    for name, raw_value in raw_diagnostics.items():
        detail = _constant_diagnostic_detail(name, raw_value)
        if detail is not None:
            details.append(detail)
    if not details:
        return "extractor did not provide complete constants"
    return "extractor did not provide complete constants: " + "; ".join(details)


def constants_from_raw(raw: JsonObject) -> tuple[JsonObject, str]:
    raw_constants = raw.get("constants")
    if isinstance(raw_constants, dict):
        return require_complete_constants(constants_from_constant_map(raw_constants)), CONSTANT_SOURCE_EXTRACTOR
    raise SymbolPayloadError(constant_failure_code(raw), constant_failure_message(raw))


def require_trusted_constants(entry: JsonObject, label: str) -> str:
    constant_source = json_str(entry.get("constant_source"), f"{label} constant_source")
    if constant_source not in TRUSTED_CONSTANT_SOURCES:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CONFIG_INVALID,
            f"{label} constants were not produced by a trusted source",
        )
    return constant_source


def payload_from_entry(entry: JsonObject, identity: PeRsdsIdentity, *, label: str) -> SymbolPayload:
    # Trust model for cached payloads: integrity rests on same-user filesystem
    # isolation of the cache directory, which under the project's threat model
    # ("same user" is not a security boundary) is the accepted floor. The
    # require_trusted_constants check is a format/provenance label, NOT an
    # anti-tamper control -- a process that can write the cache file can also set
    # that field -- and evidence gating is intentionally relaxed here
    # (require_evidence=False) because the live extractor already vetted the data
    # with evidence before writing it. A pre-release hardening step could add a
    # keyed MAC over the cache file; that is a deliberate non-goal today (and the
    # runtime cache reader must stay free of content hashing of payload files).
    entry_key = json_str(entry.get("key"), "symbol entry key")
    if entry_key.upper() != identity.key.upper():
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_PDB_MISMATCH, "symbol entry key does not match blender.exe")
    constant_source = require_trusted_constants(entry, label)
    symbols = require_complete_symbols(
        symbols_from_symbol_map(json_object(entry.get("symbols"), "symbols"), require_evidence=False)
    )
    offsets = require_complete_offsets(
        offsets_from_offset_map(json_object(entry.get("offsets"), "offsets"), require_evidence=False)
    )
    constants = require_complete_constants(
        constants_from_constant_map(json_object(entry.get("constants"), "constants"), require_evidence=False)
    )
    return SymbolPayload(symbols=symbols, offsets=offsets, constants=constants, constant_source=constant_source)


def payload_from_extractor(
    raw: JsonObject,
    *,
    extractor_build_version: str = EXTRACTOR_BUILD_VERSION,
) -> SymbolPayload:
    _require_extractor_build(raw, "extractor payload", extractor_build_version=extractor_build_version)
    symbols = symbols_from_raw(raw)
    offsets = offsets_from_raw(raw)
    constants, constant_source = constants_from_raw(raw)
    return SymbolPayload(symbols=symbols, offsets=offsets, constants=constants, constant_source=constant_source)


def validate_cache_metadata(
    entry: JsonObject,
    *,
    cache_format_version: int = CACHE_FORMAT_VERSION,
    extractor_build_version: str = EXTRACTOR_BUILD_VERSION,
) -> None:
    if json_int(entry.get("schema_version"), "cache schema_version") != SCHEMA_VERSION:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CACHE_INVALID,
            "Cached Blender symbols use a different schema and were ignored.",
        )
    if json_str(entry.get("target_set"), "cache target_set") != TARGET_SET:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CACHE_INVALID,
            "Cached Blender symbols use a different target set and were ignored.",
        )
    if json_int(entry.get("cache_format_version"), "cache cache_format_version") != cache_format_version:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CACHE_INVALID,
            "Cached Blender symbols use an older cache format and were ignored.",
        )
    if json_str(entry.get("extractor_build"), "cache extractor_build") != extractor_build_version:
        raise SymbolPayloadError(
            WebSessionErrorCode.SYMBOL_CACHE_INVALID,
            "Cached Blender symbols were produced by a different extractor build and were ignored.",
        )
    require_trusted_constants(entry, "cache")


def cache_payload(
    *,
    identity: PeRsdsIdentity,
    symbols: JsonObject,
    offsets: JsonObject,
    constants: JsonObject,
    exe_path: Path,
    pdb_dir: Path | None,
    constant_source: str,
    cache_format_version: int = CACHE_FORMAT_VERSION,
    extractor_build_version: str = EXTRACTOR_BUILD_VERSION,
) -> JsonObject:
    if constant_source not in TRUSTED_CONSTANT_SOURCES:
        raise SymbolPayloadError(WebSessionErrorCode.SYMBOL_CONFIG_INVALID, "constant source is not trusted")
    return {
        "schema_version": SCHEMA_VERSION,
        "target_set": TARGET_SET,
        "cache_format_version": cache_format_version,
        "extractor_build": extractor_build_version,
        "constant_source": constant_source,
        "key": identity.key,
        "pdb_guid": identity.pdb_guid,
        "pdb_age": identity.pdb_age,
        "pdb_path": identity.pdb_path,
        "exe_path": str(exe_path),
        "pdb_dir": None if pdb_dir is None else str(pdb_dir),
        "symbols": symbols,
        "offsets": offsets,
        "constants": constants,
    }


__all__ = [
    "CACHE_FORMAT_VERSION",
    "CONSTANT_SOURCE_EXTRACTOR",
    "EVIDENCE_SOURCE_BINARY",
    "EVIDENCE_SOURCE_PDB",
    "EVIDENCE_SOURCE_PINNED_STABLE_ENUM",
    "JsonObject",
    "JsonValue",
    "PINNED_STABLE_CONSTANT_NAMES",
    "PeRsdsIdentity",
    "SymbolPayload",
    "SymbolPayloadError",
    "TRUSTED_CONSTANT_SOURCES",
    "TRUSTED_CONSTANT_EVIDENCE_SOURCES",
    "TRUSTED_OFFSET_EVIDENCE_SOURCES",
    "TRUSTED_SYMBOL_EVIDENCE_SOURCES",
    "cache_payload",
    "constant_failure_code",
    "constant_failure_message",
    "constants_from_constant_map",
    "constants_from_raw",
    "json_int",
    "json_object",
    "json_str",
    "offsets_from_offset_map",
    "offsets_from_raw",
    "payload_from_entry",
    "payload_from_extractor",
    "read_pe_rsds",
    "require_complete_constants",
    "require_complete_offsets",
    "require_complete_symbols",
    "require_trusted_constants",
    "rva_to_file_offset",
    "symbols_from_raw",
    "symbols_from_symbol_map",
    "validate_cache_metadata",
]
