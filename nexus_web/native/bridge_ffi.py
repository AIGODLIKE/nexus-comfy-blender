"""ctypes symbol binding for the native bridge."""

from __future__ import annotations

import ctypes
from typing import TypeGuard

from .abi import (
    NEXUS_WEB_BRIDGE_REQUIRED_SYMBOLS,
    NexusWebBridgeBlenderSymbolsConfig,
    NexusWebBridgeFrameResult,
    NexusWebBridgeProbeResult,
    NexusWebBridgeSlotStartConfig,
)
from .bridge_load_types import (
    CFunctionLike,
    NativeBridgeCandidate,
    NativeBridgeLoadError,
    NativeBridgeLoadErrorCode,
)

_UINT32_METADATA_SYMBOLS: tuple[str, ...] = (
    "nexus_web_bridge_abi_version",
    "nexus_web_bridge_probe_result_size",
    "nexus_web_bridge_frame_result_size",
    "nexus_web_bridge_max_slots",
)
_WINDOWS_REQUIRED_SYMBOLS: tuple[str, ...] = (
    "nexus_web_bridge_configure_blender_symbols",
    "nexus_web_bridge_configure_opengl_backend",
    "nexus_web_bridge_windows_cursor_apply",
    "nexus_web_bridge_windows_cursor_release",
)


def configure_required_bridge_symbols(
    library: ctypes.CDLL,
    candidate: NativeBridgeCandidate,
) -> dict[str, CFunctionLike]:
    """Resolve and configure the bridge symbols used by Python."""

    symbols = {name: _required_symbol(library, name, candidate) for name in NEXUS_WEB_BRIDGE_REQUIRED_SYMBOLS}
    if candidate.manifest.platform == "windows":
        symbols.update({name: _required_symbol(library, name, candidate) for name in _WINDOWS_REQUIRED_SYMBOLS})
    _configure_metadata_symbols(symbols)
    _configure_upstream_symbols(symbols)
    _configure_slot_symbols(symbols)
    if candidate.manifest.platform == "windows":
        _configure_windows_config_symbols(symbols)
    return symbols


def _required_symbol(library: ctypes.CDLL, symbol_name: str, candidate: NativeBridgeCandidate) -> CFunctionLike:
    try:
        symbol = getattr(library, symbol_name)
    except AttributeError as exc:
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_MISSING,
            candidate.bridge_path,
            f"missing symbol: {symbol_name}",
        ) from exc
    if not _is_c_function_like(symbol):
        raise NativeBridgeLoadError(
            NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA,
            candidate.bridge_path,
            f"symbol is not callable: {symbol_name}",
        )
    return symbol


def _is_c_function_like(value: object) -> TypeGuard[CFunctionLike]:
    return callable(value) and hasattr(value, "argtypes") and hasattr(value, "restype")


def _configure_metadata_symbols(symbols: dict[str, CFunctionLike]) -> None:
    symbols["nexus_web_bridge_version"].argtypes = []
    symbols["nexus_web_bridge_version"].restype = ctypes.c_char_p
    for name in _UINT32_METADATA_SYMBOLS:
        symbols[name].argtypes = []
        symbols[name].restype = ctypes.c_uint32


def _configure_slot_symbols(symbols: dict[str, CFunctionLike]) -> None:
    symbols["nexus_web_bridge_probe"].argtypes = [ctypes.POINTER(NexusWebBridgeProbeResult)]
    symbols["nexus_web_bridge_probe"].restype = ctypes.c_int
    symbols["nexus_web_bridge_slot_start"].argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(NexusWebBridgeSlotStartConfig),
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    symbols["nexus_web_bridge_slot_start"].restype = ctypes.c_int
    symbols["nexus_web_bridge_slot_draw"].argtypes = [
        ctypes.c_uint32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_int32,
        ctypes.POINTER(NexusWebBridgeFrameResult),
    ]
    symbols["nexus_web_bridge_slot_draw"].restype = ctypes.c_int
    symbols["nexus_web_bridge_slot_stop"].argtypes = [ctypes.c_uint32]
    symbols["nexus_web_bridge_slot_stop"].restype = ctypes.c_int
    symbols["nexus_web_bridge_shutdown"].argtypes = []
    symbols["nexus_web_bridge_shutdown"].restype = ctypes.c_int


def _configure_upstream_symbols(symbols: dict[str, CFunctionLike]) -> None:
    symbols["nexus_web_bridge_upstream_copy_fault"].argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    symbols["nexus_web_bridge_upstream_copy_fault"].restype = ctypes.c_int
    symbols["nexus_web_bridge_upstream_copy_faults"].argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    symbols["nexus_web_bridge_upstream_copy_faults"].restype = ctypes.c_int
    symbols["nexus_web_bridge_upstream_copy_ready_and_consume"].argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint64,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint8),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    symbols["nexus_web_bridge_upstream_copy_ready_and_consume"].restype = ctypes.c_int


def _configure_windows_config_symbols(symbols: dict[str, CFunctionLike]) -> None:
    symbols["nexus_web_bridge_configure_blender_symbols"].argtypes = [
        ctypes.POINTER(NexusWebBridgeBlenderSymbolsConfig),
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    symbols["nexus_web_bridge_configure_blender_symbols"].restype = ctypes.c_int
    symbols["nexus_web_bridge_configure_opengl_backend"].argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint32,
    ]
    symbols["nexus_web_bridge_configure_opengl_backend"].restype = ctypes.c_int
    symbols["nexus_web_bridge_windows_cursor_apply"].argtypes = [
        ctypes.c_uint64,
        ctypes.c_uint64,
    ]
    symbols["nexus_web_bridge_windows_cursor_apply"].restype = ctypes.c_int
    symbols["nexus_web_bridge_windows_cursor_release"].argtypes = []
    symbols["nexus_web_bridge_windows_cursor_release"].restype = ctypes.c_int


__all__ = ["configure_required_bridge_symbols"]
