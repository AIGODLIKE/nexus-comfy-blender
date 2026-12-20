"""Windows backend configuration for the native bridge."""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import TYPE_CHECKING

from .abi import (
    NEXUS_WEB_BRIDGE_BLENDER_PDB_GUID_SIZE,
    NexusWebBridgeBlenderConstantEntry,
    NexusWebBridgeBlenderOffsetEntry,
    NexusWebBridgeBlenderSymbolEntry,
    NexusWebBridgeBlenderSymbolsConfig,
)
from .bridge_load_types import CFunctionLike, NativeBridgeCandidate, NativeBridgeLoadError, NativeBridgeLoadErrorCode
from .render_policy import get_render_policy_snapshot
from .symbols.models import (
    SYMBOL_CONFIG_MISSING_RESOLVER_CODES,
    SymbolResolverErrorCode,
    coerce_symbol_resolver_error_code,
)

if TYPE_CHECKING:
    from .symbols import BlenderSymbolsConfig


def check_windows_gpu_backend(candidate: NativeBridgeCandidate) -> None:
    """Reject unsupported Windows GPU backends before loading the bridge."""

    if candidate.manifest.platform != "windows":
        return
    backend_type = _current_gpu_backend_type()
    # Both backends have a zero-copy GPU route: Vulkan imports through Blender's
    # VkDevice, OpenGL imports the shared D3D11 texture with raw GL. A None
    # backend (gpu module unavailable at load) defers to the Vulkan/symbol path.
    if backend_type is None or backend_type in {"VULKAN", "OPENGL"}:
        return
    raise NativeBridgeLoadError(
        NativeBridgeLoadErrorCode.NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED,
        candidate.bridge_path,
        f"Windows Web GPU route requires Blender Vulkan or OpenGL backend, current backend is {backend_type}.",
    )


def configure_windows_bridge_backend(
    symbols: dict[str, CFunctionLike],
    candidate: NativeBridgeCandidate,
) -> BlenderSymbolsConfig | None:
    """Activate the native backend matching Blender's current GPU backend."""

    if candidate.manifest.platform != "windows":
        return None
    from .symbols import windows_blender_symbols_required

    if not windows_blender_symbols_required(_current_gpu_backend_type()):
        _configure_windows_opengl_backend(symbols, candidate)
        return None
    return _configure_windows_blender_symbols(symbols, candidate)


def _current_gpu_backend_type() -> str | None:
    return get_render_policy_snapshot().backend_type


def _configure_windows_opengl_backend(
    symbols: dict[str, CFunctionLike],
    candidate: NativeBridgeCandidate,
) -> None:
    _call_config_symbol(
        symbols["nexus_web_bridge_configure_opengl_backend"],
        candidate,
        non_integer_detail="native bridge returned non-integer OpenGL backend config status",
        failure_detail="native bridge rejected OpenGL backend config",
    )


def _configure_windows_blender_symbols(
    symbols: dict[str, CFunctionLike],
    candidate: NativeBridgeCandidate,
) -> BlenderSymbolsConfig:
    config = _resolve_windows_blender_symbols(candidate)
    c_config = _build_bridge_symbols_config(config, candidate)
    _call_config_symbol(
        symbols["nexus_web_bridge_configure_blender_symbols"],
        candidate,
        ctypes.byref(c_config),
        non_integer_detail="native bridge returned non-integer Blender symbol config status",
        failure_detail="native bridge rejected Blender symbol config",
    )
    return config


def _resolve_windows_blender_symbols(candidate: NativeBridgeCandidate) -> BlenderSymbolsConfig:
    from .symbols import BlenderSymbolResolverError, resolve_windows_blender_symbol_config

    try:
        return resolve_windows_blender_symbol_config(_bridge_web_root(candidate))
    except BlenderSymbolResolverError as exc:
        raise NativeBridgeLoadError(
            _symbol_config_error_code_from_resolver_code(exc.code),
            candidate.bridge_path,
            str(exc),
        ) from exc


def _build_bridge_symbols_config(
    config: BlenderSymbolsConfig,
    candidate: NativeBridgeCandidate,
) -> NexusWebBridgeBlenderSymbolsConfig:
    from .symbols.contract import REQUIRED_CONSTANTS, REQUIRED_OFFSETS, REQUIRED_SET_HASH, REQUIRED_SYMBOLS

    c_config = NexusWebBridgeBlenderSymbolsConfig()
    symbol_entries = _symbol_entries(config)
    offset_entries = _offset_entries(config)
    constant_entries = _constant_entries(config)
    c_config.struct_size = ctypes.sizeof(NexusWebBridgeBlenderSymbolsConfig)
    c_config.schema_version = config.schema_version
    c_config.target_set_id = config.target_set_id
    c_config.required_symbol_count = len(REQUIRED_SYMBOLS)
    c_config.required_offset_count = len(REQUIRED_OFFSETS)
    c_config.required_constant_count = len(REQUIRED_CONSTANTS)
    c_config.symbol_count = len(symbol_entries)
    c_config.offset_count = len(offset_entries)
    c_config.constant_count = len(constant_entries)
    c_config.pdb_age = config.pdb_age
    c_config.required_set_hash = REQUIRED_SET_HASH
    c_config.pdb_guid = _encoded_pdb_guid(config, candidate)
    c_config.symbols = symbol_entries
    c_config.offsets = offset_entries
    c_config.constants = constant_entries
    return c_config


def _symbol_entries(config: BlenderSymbolsConfig) -> ctypes.Array[NexusWebBridgeBlenderSymbolEntry]:
    symbol_entries = (NexusWebBridgeBlenderSymbolEntry * len(config.symbol_entries))()
    for index, symbol_entry in enumerate(config.symbol_entries):
        symbol_entries[index].id = symbol_entry.id
        symbol_entries[index].reserved0 = 0
        symbol_entries[index].rva = symbol_entry.rva
    return symbol_entries


def _offset_entries(config: BlenderSymbolsConfig) -> ctypes.Array[NexusWebBridgeBlenderOffsetEntry]:
    offset_entries = (NexusWebBridgeBlenderOffsetEntry * len(config.offset_entries))()
    for index, offset_entry in enumerate(config.offset_entries):
        offset_entries[index].id = offset_entry.id
        offset_entries[index].offset = offset_entry.offset
    return offset_entries


def _constant_entries(config: BlenderSymbolsConfig) -> ctypes.Array[NexusWebBridgeBlenderConstantEntry]:
    constant_entries = (NexusWebBridgeBlenderConstantEntry * len(config.constant_entries))()
    for index, constant_entry in enumerate(config.constant_entries):
        constant_entries[index].id = constant_entry.id
        constant_entries[index].value = constant_entry.value
    return constant_entries


def _encoded_pdb_guid(config: BlenderSymbolsConfig, candidate: NativeBridgeCandidate) -> bytes:
    pdb_guid = config.pdb_guid.encode("ascii")
    if len(pdb_guid) >= NEXUS_WEB_BRIDGE_BLENDER_PDB_GUID_SIZE:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED,
            candidate.bridge_path,
            "PDB GUID is too long",
        )
    return pdb_guid


def _call_config_symbol(
    symbol: CFunctionLike,
    candidate: NativeBridgeCandidate,
    *args: object,
    non_integer_detail: str,
    failure_detail: str,
) -> None:
    message = ctypes.create_string_buffer(256)
    raw_status = symbol(*args, message, ctypes.c_uint32(len(message)))
    if not isinstance(raw_status, int):
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED,
            candidate.bridge_path,
            non_integer_detail,
        )
    if raw_status != 0:
        detail = message.raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED,
            candidate.bridge_path,
            detail or failure_detail,
        )


def _bridge_web_root(candidate: NativeBridgeCandidate) -> Path:
    return candidate.manifest_path.parent.parent.parent.parent


def _symbol_config_error_code_from_resolver_code(code: SymbolResolverErrorCode | str) -> NativeBridgeLoadErrorCode:
    resolved_code = coerce_symbol_resolver_error_code(code)
    if resolved_code in SYMBOL_CONFIG_MISSING_RESOLVER_CODES:
        return NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING
    return NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED


__all__ = ["check_windows_gpu_backend", "configure_windows_bridge_backend"]
