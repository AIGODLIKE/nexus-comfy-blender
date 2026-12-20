"""Native bridge metadata resolution and ABI self-checking."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from pathlib import Path

from ..contracts.dynlib import load_cdll_path
from .abi import (
    BRIDGE_MANIFEST_FILENAME,
    EXPECTED_FRAME_RESULT_SIZE,
    EXPECTED_PROBE_RESULT_SIZE,
    BridgeManifestError,
    load_bridge_manifest,
    supported_bridge_abi,
)
from .bridge_ffi import configure_required_bridge_symbols
from .bridge_load_types import (
    NATIVE_BRIDGE_LOAD_ERROR_MESSAGES,
    CFunctionLike,
    NativeBridgeCandidate,
    NativeBridgeLibrary,
    NativeBridgeLoadError,
    NativeBridgeLoadErrorCode,
    NativeBridgeSelfCheck,
)
from .windows_bridge_config import check_windows_gpu_backend, configure_windows_bridge_backend


@dataclass(frozen=True, slots=True)
class _LoadedBridgeParts:
    candidate: NativeBridgeCandidate
    library: ctypes.CDLL
    symbols: dict[str, CFunctionLike]
    version: str
    abi_version: int
    probe_result_size: int
    frame_result_size: int
    max_slots: int


def resolve_native_bridge_candidate(bundle_root: Path) -> NativeBridgeCandidate:
    """Resolve bridge manifest and binary paths without loading native code."""

    manifest_path = bundle_root / BRIDGE_MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise NativeBridgeLoadError(NativeBridgeLoadErrorCode.MANIFEST_MISSING, manifest_path)

    try:
        manifest = load_bridge_manifest(manifest_path)
    except BridgeManifestError as exc:
        raise NativeBridgeLoadError(NativeBridgeLoadErrorCode.MANIFEST_INVALID, manifest_path, str(exc)) from exc
    if manifest.status != "ready":
        raise NativeBridgeLoadError(NativeBridgeLoadErrorCode.NATIVE_BRIDGE_NOT_READY, manifest_path)

    bridge_path = bundle_root / manifest.bridge_filename
    try:
        resolved_bundle_root = bundle_root.resolve(strict=False)
        resolved_bridge_path = bridge_path.resolve(strict=False)
        resolved_bridge_path.relative_to(resolved_bundle_root)
    except ValueError as exc:
        raise NativeBridgeLoadError(NativeBridgeLoadErrorCode.NATIVE_BRIDGE_PATH_INVALID, bridge_path) from exc
    if not bridge_path.is_file():
        raise NativeBridgeLoadError(NativeBridgeLoadErrorCode.NATIVE_BRIDGE_MISSING, bridge_path)
    return NativeBridgeCandidate(
        manifest_path=manifest_path,
        bridge_path=bridge_path,
        manifest=manifest,
    )


def _decode_version(raw_version: object, candidate: NativeBridgeCandidate) -> str:
    if isinstance(raw_version, bytes):
        try:
            return raw_version.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise NativeBridgeLoadError(
                NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA,
                candidate.bridge_path,
                "version is not valid UTF-8",
            ) from exc
    if isinstance(raw_version, str) and raw_version:
        return raw_version
    raise NativeBridgeLoadError(
        NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA,
        candidate.bridge_path,
        "version is empty or not a string",
    )


def _call_uint32_symbol(
    symbols: dict[str, CFunctionLike],
    symbol_name: str,
    candidate: NativeBridgeCandidate,
) -> int:
    raw_value = symbols[symbol_name]()
    if isinstance(raw_value, int) and raw_value >= 0:
        return raw_value
    raise NativeBridgeLoadError(
        NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA,
        candidate.bridge_path,
        f"{symbol_name} returned invalid metadata",
    )


def _validate_loaded_bridge_metadata(
    candidate: NativeBridgeCandidate,
    *,
    abi_version: int,
    probe_result_size: int,
    frame_result_size: int,
    max_slots: int,
) -> None:
    expected_abi = supported_bridge_abi(candidate.manifest.platform, candidate.manifest.arch)
    if abi_version != expected_abi:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_ABI_MISMATCH,
            candidate.bridge_path,
            f"expected {expected_abi}, got {abi_version}",
        )
    if probe_result_size != EXPECTED_PROBE_RESULT_SIZE:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH,
            candidate.bridge_path,
            f"probe result expected {EXPECTED_PROBE_RESULT_SIZE}, got {probe_result_size}",
        )
    if frame_result_size != EXPECTED_FRAME_RESULT_SIZE:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH,
            candidate.bridge_path,
            f"frame result expected {EXPECTED_FRAME_RESULT_SIZE}, got {frame_result_size}",
        )
    if max_slots <= 0:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA,
            candidate.bridge_path,
            "max_slots must be positive",
        )


def _load_native_bridge_parts(candidate: NativeBridgeCandidate) -> _LoadedBridgeParts:
    check_windows_gpu_backend(candidate)
    try:
        library = load_cdll_path(candidate.bridge_path, required=True, tag="nexus_web.native_bridge")
    except RuntimeError as exc:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_LOAD_FAILED,
            candidate.bridge_path,
            str(exc),
        ) from exc
    if library is None:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_LOAD_FAILED,
            candidate.bridge_path,
            "shared loader returned no library",
        )

    symbols = configure_required_bridge_symbols(library, candidate)
    version = _decode_version(symbols["nexus_web_bridge_version"](), candidate)
    abi_version = _call_uint32_symbol(symbols, "nexus_web_bridge_abi_version", candidate)
    probe_result_size = _call_uint32_symbol(symbols, "nexus_web_bridge_probe_result_size", candidate)
    frame_result_size = _call_uint32_symbol(symbols, "nexus_web_bridge_frame_result_size", candidate)
    max_slots = _call_uint32_symbol(symbols, "nexus_web_bridge_max_slots", candidate)
    _validate_loaded_bridge_metadata(
        candidate,
        abi_version=abi_version,
        probe_result_size=probe_result_size,
        frame_result_size=frame_result_size,
        max_slots=max_slots,
    )
    return _LoadedBridgeParts(
        candidate=candidate,
        library=library,
        symbols=symbols,
        version=version,
        abi_version=abi_version,
        probe_result_size=probe_result_size,
        frame_result_size=frame_result_size,
        max_slots=max_slots,
    )


def load_native_bridge_base_library(candidate: NativeBridgeCandidate) -> NativeBridgeLibrary:
    """Load the native bridge and validate ABI metadata without Blender symbols."""

    parts = _load_native_bridge_parts(candidate)
    return NativeBridgeLibrary(
        candidate=parts.candidate,
        library=parts.library,
        version=parts.version,
        abi_version=parts.abi_version,
        probe_result_size=parts.probe_result_size,
        frame_result_size=parts.frame_result_size,
        max_slots=parts.max_slots,
    )


def load_native_bridge_library(candidate: NativeBridgeCandidate) -> NativeBridgeLibrary:
    """Load the native bridge and configure all required C symbols."""

    parts = _load_native_bridge_parts(candidate)
    config = configure_windows_bridge_backend(parts.symbols, candidate)
    symbol_target_set = None
    symbol_required_set_hash = None
    if config is not None:
        symbol_target_set = config.target_set
        symbol_required_set_hash = config.required_set_hash
    return NativeBridgeLibrary(
        candidate=parts.candidate,
        library=parts.library,
        version=parts.version,
        abi_version=parts.abi_version,
        probe_result_size=parts.probe_result_size,
        frame_result_size=parts.frame_result_size,
        max_slots=parts.max_slots,
        symbol_pdb_guid=None if config is None else config.pdb_guid,
        symbol_pdb_age=None if config is None else config.pdb_age,
        symbol_target_set=symbol_target_set,
        symbol_required_set_hash=symbol_required_set_hash,
    )


def self_check_native_bridge(bundle_root: Path) -> NativeBridgeSelfCheck:
    """Load the native bridge and validate ABI metadata without configuring Blender symbols."""

    candidate = resolve_native_bridge_candidate(bundle_root)
    library = load_native_bridge_base_library(candidate)

    return NativeBridgeSelfCheck(
        candidate=candidate,
        version=library.version,
        abi_version=library.abi_version,
        probe_result_size=library.probe_result_size,
        frame_result_size=library.frame_result_size,
        max_slots=library.max_slots,
    )


__all__ = [
    "NATIVE_BRIDGE_LOAD_ERROR_MESSAGES",
    "NativeBridgeCandidate",
    "NativeBridgeLibrary",
    "NativeBridgeLoadError",
    "NativeBridgeLoadErrorCode",
    "NativeBridgeSelfCheck",
    "load_native_bridge_base_library",
    "load_native_bridge_library",
    "resolve_native_bridge_candidate",
    "self_check_native_bridge",
]
