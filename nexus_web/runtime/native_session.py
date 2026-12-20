"""Concrete native bridge and symbol services for session orchestration."""

from __future__ import annotations

from pathlib import Path

from ..contracts.errors import WebSessionErrorCode
from ..native.platforms import NativeBridgePlatform, bridge_bundle_root
from ..native.surface_import import NativeSurfaceBridge
from ..native.symbols import (
    SymbolResolutionStatus,
    format_symbol_resolution_failure_message,
    probe_windows_blender_symbol_resolution,
)
from .session.error_codes import symbol_resolution_session_error_code
from .session.surface.native_bridge import NativeSessionBridge


def load_native_session_bridge(
    web_root: Path,
    layout: NativeBridgePlatform,
) -> NativeSessionBridge:
    """Load the concrete bridge selected for one session platform."""

    bridge = NativeSurfaceBridge.load(bridge_bundle_root(web_root, layout))
    if layout.platform_name == "windows":
        from ..backend.environment import current_gpu_backend_type
        from ..backend.viewport.draw import request_cleanup_draw

        if current_gpu_backend_type() == "OPENGL":
            bridge.request_cleanup_draw = request_cleanup_draw
    return bridge


def native_session_symbol_error(
    web_root: Path,
    layout: NativeBridgePlatform,
) -> tuple[WebSessionErrorCode, str] | None:
    """Return the current Windows symbol-resolution blocker, if any."""

    if layout.platform_name != "windows":
        return None
    result = probe_windows_blender_symbol_resolution(web_root)
    if result.status in (SymbolResolutionStatus.READY, SymbolResolutionStatus.NOT_APPLICABLE):
        return None
    if result.status == SymbolResolutionStatus.IN_PROGRESS:
        return WebSessionErrorCode.NATIVE_BRIDGE_PREPARING, result.message
    if result.status == SymbolResolutionStatus.FAILED:
        return (
            symbol_resolution_session_error_code(result.error_code),
            format_symbol_resolution_failure_message(result),
        )
    return None


def native_session_bridge_matches_symbols(
    bridge: NativeSessionBridge,
    web_root: Path,
    layout: NativeBridgePlatform,
) -> bool:
    """Return whether one loaded bridge matches the current Blender symbols."""

    if layout.platform_name != "windows":
        return True
    result = probe_windows_blender_symbol_resolution(web_root)
    if result.status == SymbolResolutionStatus.NOT_APPLICABLE:
        return True
    if result.status != SymbolResolutionStatus.READY:
        return False
    return (
        bridge.symbol_pdb_guid == result.pdb_guid
        and bridge.symbol_pdb_age == result.pdb_age
        and bridge.symbol_target_set == (result.config.target_set if result.config is not None else None)
        and bridge.symbol_required_set_hash == (result.config.required_set_hash if result.config is not None else None)
    )


__all__ = [
    "load_native_session_bridge",
    "native_session_bridge_matches_symbols",
    "native_session_symbol_error",
]
