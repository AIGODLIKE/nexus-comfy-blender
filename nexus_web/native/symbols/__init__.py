"""Resolve Windows Blender internal symbols for the native Web bridge."""

from __future__ import annotations

from .identity import default_blender_exe_path, read_pe_rsds
from .models import (
    BlenderConstantEntry,
    BlenderOffsetEntry,
    BlenderSymbolEntry,
    BlenderSymbolResolverError,
    BlenderSymbolsConfig,
    SymbolResolutionDiagnostic,
    SymbolResolutionResult,
    SymbolResolutionStatus,
)
from .payload import PeRsdsIdentity
from .pdb_dirs import clear_selected_pdb_dir, remember_selected_pdb_dir, selected_pdb_dir
from .resolver import (
    clear_windows_blender_symbol_resolution_state,
    format_symbol_resolution_failure_message,
    probe_windows_blender_symbol_resolution,
    resolve_windows_blender_symbol_config,
    windows_blender_symbols_required,
)

__all__ = [
    "BlenderConstantEntry",
    "BlenderOffsetEntry",
    "BlenderSymbolEntry",
    "BlenderSymbolResolverError",
    "BlenderSymbolsConfig",
    "PeRsdsIdentity",
    "SymbolResolutionDiagnostic",
    "SymbolResolutionResult",
    "SymbolResolutionStatus",
    "clear_selected_pdb_dir",
    "clear_windows_blender_symbol_resolution_state",
    "default_blender_exe_path",
    "format_symbol_resolution_failure_message",
    "probe_windows_blender_symbol_resolution",
    "read_pe_rsds",
    "remember_selected_pdb_dir",
    "resolve_windows_blender_symbol_config",
    "selected_pdb_dir",
    "windows_blender_symbols_required",
]
