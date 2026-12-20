"""Native bridge load result types and errors."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from .abi import BridgeManifest


class NativeBridgeLoadErrorCode(StrEnum):
    MANIFEST_MISSING = "manifest_missing"
    MANIFEST_INVALID = "manifest_invalid"
    NATIVE_BRIDGE_NOT_READY = "native_bridge_not_ready"
    NATIVE_BRIDGE_MISSING = "native_bridge_missing"
    NATIVE_BRIDGE_PATH_INVALID = "native_bridge_path_invalid"
    NATIVE_BRIDGE_LOAD_FAILED = "native_bridge_load_failed"
    NATIVE_BRIDGE_SYMBOL_MISSING = "native_bridge_symbol_missing"
    NATIVE_BRIDGE_ABI_MISMATCH = "native_bridge_abi_mismatch"
    NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH = "native_bridge_struct_size_mismatch"
    NATIVE_BRIDGE_INVALID_METADATA = "native_bridge_invalid_metadata"
    NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED = "native_bridge_gpu_backend_unsupported"
    NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING = "native_bridge_symbol_config_missing"
    NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED = "native_bridge_symbol_config_failed"


NATIVE_BRIDGE_LOAD_ERROR_MESSAGES: dict[NativeBridgeLoadErrorCode, str] = {
    NativeBridgeLoadErrorCode.MANIFEST_MISSING: "Native bridge manifest is missing.",
    NativeBridgeLoadErrorCode.MANIFEST_INVALID: "Native bridge manifest is invalid.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_NOT_READY: "Native bridge bundle is still a placeholder.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_MISSING: "Native bridge binary is missing.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_PATH_INVALID: "Native bridge path escapes the bundle root.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_LOAD_FAILED: "Native bridge dynamic library could not be loaded.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_MISSING: "Native bridge is missing a required C symbol.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_ABI_MISMATCH: "Native bridge ABI version does not match Python.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH: (
        "Native bridge C structure size does not match Python."
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA: "Native bridge returned invalid metadata.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED: (
        "Native bridge requires a supported Blender GPU backend."
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING: "Blender internal symbol config is missing.",
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED: "Blender internal symbol config failed.",
}


class NativeBridgeLoadError(RuntimeError):
    """Raised when the native bridge package is incomplete."""

    def __init__(self, code: NativeBridgeLoadErrorCode, path: Path, detail: str | None = None) -> None:
        self.code = code
        self.path = path
        self.detail = detail
        message = f"{code.value}: {path}"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class NativeBridgeCandidate:
    manifest_path: Path
    bridge_path: Path
    manifest: BridgeManifest


@dataclass(frozen=True, slots=True)
class NativeBridgeLibrary:
    """Loaded native bridge with configured ctypes symbols."""

    candidate: NativeBridgeCandidate
    library: ctypes.CDLL
    version: str
    abi_version: int
    probe_result_size: int
    frame_result_size: int
    max_slots: int
    symbol_pdb_guid: str | None = None
    symbol_pdb_age: int | None = None
    symbol_target_set: str | None = None
    symbol_required_set_hash: int | None = None


@dataclass(frozen=True, slots=True)
class NativeBridgeSelfCheck:
    """Result of loading the bridge and validating its C ABI metadata."""

    candidate: NativeBridgeCandidate
    version: str
    abi_version: int
    probe_result_size: int
    frame_result_size: int
    max_slots: int


class CFunctionLike(Protocol):
    restype: object
    argtypes: object

    def __call__(self, *args: object) -> object: ...


__all__ = [
    "NATIVE_BRIDGE_LOAD_ERROR_MESSAGES",
    "CFunctionLike",
    "NativeBridgeCandidate",
    "NativeBridgeLibrary",
    "NativeBridgeLoadError",
    "NativeBridgeLoadErrorCode",
    "NativeBridgeSelfCheck",
]
