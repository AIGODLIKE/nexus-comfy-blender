"""Native bridge ABI metadata helpers."""

from __future__ import annotations

import ctypes
import json
from dataclasses import dataclass
from enum import IntEnum
from json import JSONDecodeError
from pathlib import Path
from typing import Mapping

from ..contracts.json import (
    expect_int,
    expect_optional_int,
    expect_optional_str,
    expect_str,
)
from ..contracts.native_surface import (
    NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC,
    NEXUS_WEB_FRAME_TRANSPORT_NONE,
    NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY,
)
from ..identity.cross_copy import is_cross_copy_instance

SUPPORTED_BRIDGE_ABI_BY_PLATFORM: dict[tuple[str, str], int] = {
    ("macos", "arm64"): 6,
    ("windows", "x64"): 10,
}
BRIDGE_MANIFEST_FILENAME = "bridge.json"
NEXUS_WEB_BRIDGE_MESSAGE_SIZE = 256
NEXUS_WEB_BRIDGE_BLENDER_PDB_GUID_SIZE = 40
_READY_STATUS = "ready"
_PLACEHOLDER_STATUS = "placeholder"
_EXPECTED_BRIDGE_FILENAMES: dict[tuple[str, str], str] = {
    ("macos", "arm64"): "libnexus_web_bridge_macos_arm64.dylib",
    ("windows", "x64"): "nexus_web_bridge_windows_x64.dll",
}
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
NEXUS_WEB_BRIDGE_REQUIRED_SYMBOLS: tuple[str, ...] = (
    "nexus_web_bridge_version",
    "nexus_web_bridge_abi_version",
    "nexus_web_bridge_probe_result_size",
    "nexus_web_bridge_frame_result_size",
    "nexus_web_bridge_max_slots",
    "nexus_web_bridge_probe",
    "nexus_web_bridge_upstream_copy_ready_and_consume",
    "nexus_web_bridge_upstream_copy_fault",
    "nexus_web_bridge_upstream_copy_faults",
    "nexus_web_bridge_slot_start",
    "nexus_web_bridge_slot_draw",
    "nexus_web_bridge_slot_stop",
    "nexus_web_bridge_shutdown",
)


class NativeTeardownStatus(IntEnum):
    """Native resource retirement state returned by the Windows ABI."""

    COMPLETE = 0
    PENDING = 1
    TERMINAL = 2


class NexusWebBridgeProbeResult(ctypes.Structure):
    """ctypes mirror of ``NexusWebBridgeProbeResult`` from the C ABI."""

    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("struct_size", ctypes.c_uint32),
        ("status", ctypes.c_uint32),
        ("max_slots", ctypes.c_uint32),
        ("route_a_available", ctypes.c_uint32),
        ("reserved0", ctypes.c_uint32),
        ("context_ptr", ctypes.c_uint64),
        ("framebuffer_ptr", ctypes.c_uint64),
        ("message", ctypes.c_char * NEXUS_WEB_BRIDGE_MESSAGE_SIZE),
    ]


class NexusWebBridgeFrameResult(ctypes.Structure):
    """ctypes mirror of ``NexusWebBridgeFrameResult`` from the C ABI."""

    _fields_ = [
        ("status", ctypes.c_uint32),
        ("receive_status", ctypes.c_uint32),
        ("import_status", ctypes.c_uint32),
        ("draw_status", ctypes.c_uint32),
        ("native_surface_id", ctypes.c_uint32),
        ("surface_width", ctypes.c_uint32),
        ("surface_height", ctypes.c_uint32),
        ("bytes_per_row", ctypes.c_uint32),
        ("pixel_format", ctypes.c_uint32),
        ("fresh_frame", ctypes.c_uint32),
        ("frame_sequence", ctypes.c_uint32),
        ("paint_count", ctypes.c_uint32),
        ("queue_depth_at_start", ctypes.c_uint32),
        ("received_frame_count", ctypes.c_uint32),
        ("context_ptr", ctypes.c_uint64),
        ("framebuffer_ptr", ctypes.c_uint64),
        ("texture_ptr", ctypes.c_uint64),
        ("metal_texture_ptr", ctypes.c_uint64),
        ("viewport", ctypes.c_int32 * 4),
        ("old_scissor", ctypes.c_int32 * 4),
        ("draw_rect", ctypes.c_int32 * 4),
        ("texture_size", ctypes.c_int32 * 2),
        ("message", ctypes.c_char * NEXUS_WEB_BRIDGE_MESSAGE_SIZE),
    ]


class NexusWebBridgeSlotStartConfig(ctypes.Structure):
    """ctypes mirror of ``NexusWebBridgeSlotStartConfig`` from the C ABI."""

    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("frame_transport", ctypes.c_uint32),
        ("frame_channel_id", ctypes.c_char_p),
        ("frame_auth_token", ctypes.c_char_p),
        ("frame_broker_service", ctypes.c_char_p),
        ("frame_file", ctypes.c_char_p),
        ("runtime_id", ctypes.c_char_p),
        ("helper_key", ctypes.c_char_p),
        ("session_id", ctypes.c_char_p),
        ("slot_index", ctypes.c_uint32),
        ("reserved0", ctypes.c_uint32),
    ]


class NexusWebBridgeBlenderSymbolEntry(ctypes.Structure):
    """ctypes mirror of one Blender function RVA entry in the Windows ABI."""

    _fields_ = [
        ("id", ctypes.c_uint32),
        ("reserved0", ctypes.c_uint32),
        ("rva", ctypes.c_uint64),
    ]


class NexusWebBridgeBlenderOffsetEntry(ctypes.Structure):
    """ctypes mirror of one Blender internal-field offset entry in the Windows ABI."""

    _fields_ = [
        ("id", ctypes.c_uint32),
        ("offset", ctypes.c_uint32),
    ]


class NexusWebBridgeBlenderConstantEntry(ctypes.Structure):
    """ctypes mirror of one Blender internal constant entry in the Windows ABI."""

    _fields_ = [
        ("id", ctypes.c_uint32),
        ("value", ctypes.c_int32),
    ]


class NexusWebBridgeBlenderSymbolsConfig(ctypes.Structure):
    """ctypes mirror of the Windows Blender symbol configuration ABI."""

    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("schema_version", ctypes.c_uint32),
        ("target_set_id", ctypes.c_uint32),
        ("required_symbol_count", ctypes.c_uint32),
        ("required_offset_count", ctypes.c_uint32),
        ("required_constant_count", ctypes.c_uint32),
        ("symbol_count", ctypes.c_uint32),
        ("offset_count", ctypes.c_uint32),
        ("constant_count", ctypes.c_uint32),
        ("pdb_age", ctypes.c_uint32),
        ("required_set_hash", ctypes.c_uint64),
        ("pdb_guid", ctypes.c_char * NEXUS_WEB_BRIDGE_BLENDER_PDB_GUID_SIZE),
        ("symbols", ctypes.POINTER(NexusWebBridgeBlenderSymbolEntry)),
        ("offsets", ctypes.POINTER(NexusWebBridgeBlenderOffsetEntry)),
        ("constants", ctypes.POINTER(NexusWebBridgeBlenderConstantEntry)),
    ]


EXPECTED_PROBE_RESULT_SIZE = ctypes.sizeof(NexusWebBridgeProbeResult)
EXPECTED_FRAME_RESULT_SIZE = ctypes.sizeof(NexusWebBridgeFrameResult)


class BridgeManifestError(ValueError):
    """Raised when a bridge manifest does not match the expected schema."""


@dataclass(frozen=True, slots=True)
class BridgeManifest:
    schema_version: int
    status: str
    platform: str
    arch: str
    bridge_filename: str
    bridge_abi: int | None
    sha256: str | None


_MANIFEST_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "status",
        "platform",
        "arch",
        "bridge_filename",
        "bridge_abi",
        "sha256",
    }
)


def _require_str(payload: Mapping[str, object], key: str) -> str:
    return expect_str(
        payload,
        key,
        error=lambda field: BridgeManifestError(f"bridge manifest field {field!r} must be a non-empty string"),
    )


def _require_int(payload: Mapping[str, object], key: str) -> int:
    return expect_int(
        payload, key, error=lambda field: BridgeManifestError(f"bridge manifest field {field!r} must be an integer")
    )


def _require_optional_int(payload: Mapping[str, object], key: str) -> int | None:
    return expect_optional_int(
        payload,
        key,
        error=lambda field: BridgeManifestError(f"bridge manifest field {field!r} must be an integer or null"),
    )


def _require_optional_str(payload: Mapping[str, object], key: str) -> str | None:
    return expect_optional_str(
        payload,
        key,
        error=lambda field: BridgeManifestError(f"bridge manifest field {field!r} must be a string or null"),
    )


def _validate_manifest_semantics(
    *,
    status: str,
    platform: str,
    arch: str,
    bridge_filename: str,
    bridge_abi: int | None,
    sha256: str | None,
) -> None:
    if status not in {_PLACEHOLDER_STATUS, _READY_STATUS}:
        raise BridgeManifestError("bridge manifest status must be 'placeholder' or 'ready'")
    expected_filename = _EXPECTED_BRIDGE_FILENAMES.get((platform, arch))
    if expected_filename is None:
        raise BridgeManifestError(f"bridge manifest platform/arch is unsupported: {platform}/{arch}")
    if bridge_filename != expected_filename:
        raise BridgeManifestError(f"bridge manifest bridge_filename must be {expected_filename!r}")
    if status == _PLACEHOLDER_STATUS:
        if bridge_abi is not None or sha256 is not None:
            raise BridgeManifestError("placeholder bridge manifest must not declare bridge_abi or sha256")
        return
    expected_abi = supported_bridge_abi(platform, arch)
    if bridge_abi != expected_abi:
        raise BridgeManifestError(f"ready bridge manifest requires bridge_abi {expected_abi}")
    if sha256 is None or len(sha256) != 64 or any(char not in _HEX_DIGITS for char in sha256):
        raise BridgeManifestError("ready bridge manifest requires a 64-character hex sha256")


def supported_bridge_abi(platform: str, arch: str) -> int:
    """Return the expected bridge ABI for a platform bundle."""

    try:
        return SUPPORTED_BRIDGE_ABI_BY_PLATFORM[(platform, arch)]
    except KeyError as exc:
        raise BridgeManifestError(f"bridge manifest platform/arch is unsupported: {platform}/{arch}") from exc


def expected_bridge_filename(platform: str, arch: str) -> str:
    """Return the expected native bridge filename for a platform bundle.

    Single source of truth so platform descriptors and build scripts do not
    re-spell the filename independently.
    """

    try:
        return _EXPECTED_BRIDGE_FILENAMES[(platform, arch)]
    except KeyError as exc:
        raise BridgeManifestError(f"bridge manifest platform/arch is unsupported: {platform}/{arch}") from exc


def parse_bridge_manifest_payload(payload: Mapping[str, object]) -> BridgeManifest:
    """Parse a bridge manifest mapping into typed metadata."""

    unknown_keys = tuple(key for key in payload if key not in _MANIFEST_KEYS)
    if unknown_keys:
        raise BridgeManifestError(f"bridge manifest contains unknown fields: {unknown_keys!r}")
    schema_version = _require_int(payload, "schema_version")
    if schema_version != 1:
        raise BridgeManifestError("bridge manifest schema_version must be 1")
    status = _require_str(payload, "status")
    platform = _require_str(payload, "platform")
    arch = _require_str(payload, "arch")
    bridge_filename = _require_str(payload, "bridge_filename")
    bridge_abi = _require_optional_int(payload, "bridge_abi")
    sha256 = _require_optional_str(payload, "sha256")
    _validate_manifest_semantics(
        status=status,
        platform=platform,
        arch=arch,
        bridge_filename=bridge_filename,
        bridge_abi=bridge_abi,
        sha256=sha256,
    )
    return BridgeManifest(
        schema_version=schema_version,
        status=status,
        platform=platform,
        arch=arch,
        bridge_filename=bridge_filename,
        bridge_abi=bridge_abi,
        sha256=sha256,
    )


def _manifest_object_pairs(pairs: list[tuple[str, object]]) -> BridgeManifest:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise BridgeManifestError(f"bridge manifest contains duplicate field: {key!r}")
        payload[key] = value
    return parse_bridge_manifest_payload(payload)


def load_bridge_manifest(path: Path) -> BridgeManifest:
    """Load and validate a bridge manifest from JSON."""

    try:
        raw: object = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_manifest_object_pairs)
    except (OSError, JSONDecodeError) as exc:
        raise BridgeManifestError(f"bridge manifest cannot be read: {path}") from exc
    if not is_cross_copy_instance(raw, BridgeManifest):
        raise BridgeManifestError("bridge manifest root must be an object")
    return raw


__all__ = [
    "BridgeManifest",
    "BridgeManifestError",
    "BRIDGE_MANIFEST_FILENAME",
    "EXPECTED_FRAME_RESULT_SIZE",
    "EXPECTED_PROBE_RESULT_SIZE",
    "NEXUS_WEB_BRIDGE_BLENDER_PDB_GUID_SIZE",
    "NEXUS_WEB_BRIDGE_MESSAGE_SIZE",
    "NEXUS_WEB_BRIDGE_REQUIRED_SYMBOLS",
    "NEXUS_WEB_FRAME_TRANSPORT_NONE",
    "NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC",
    "NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY",
    "NativeTeardownStatus",
    "NexusWebBridgeBlenderConstantEntry",
    "NexusWebBridgeBlenderOffsetEntry",
    "NexusWebBridgeBlenderSymbolEntry",
    "NexusWebBridgeBlenderSymbolsConfig",
    "NexusWebBridgeFrameResult",
    "NexusWebBridgeProbeResult",
    "NexusWebBridgeSlotStartConfig",
    "SUPPORTED_BRIDGE_ABI_BY_PLATFORM",
    "expected_bridge_filename",
    "load_bridge_manifest",
    "parse_bridge_manifest_payload",
    "supported_bridge_abi",
]
