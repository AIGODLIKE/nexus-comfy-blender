"""Shared models for Windows Blender symbol resolution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from ...contracts.errors import WebSessionErrorCode
from .contract import (
    EXTRACTOR_BUILD_VERSION,
    REQUIRED_SET_HASH,
    SCHEMA_VERSION,
    TARGET_SET,
    TARGET_SET_ID,
)
from .payload import (
    CACHE_FORMAT_VERSION,
    PeRsdsIdentity,
)

__all__ = [
    "BlenderConstantEntry",
    "BlenderOffsetEntry",
    "BlenderSymbolEntry",
    "BlenderSymbolResolverError",
    "BlenderSymbolsConfig",
    "SymbolResolutionDiagnostic",
    "SymbolResolutionResult",
    "SymbolResolutionStatus",
    "SymbolResolverErrorCode",
    "SYMBOL_CONFIG_MISSING_RESOLVER_CODES",
    "SYMBOL_PDB_CANDIDATE_RETRYABLE_CODES",
    "SYMBOL_RESOLVER_ERROR_CODES",
    "_CachedIdentity",
    "_PdbCandidateFailure",
    "_ResolverInput",
    "coerce_symbol_resolver_error_code",
]


_CACHE_ROOT_ENV = "NEXUS_BLENDER_SYMBOL_CACHE_DIR"
_BLENDER_EXE_ENV = "NEXUS_BLENDER_EXE"
_PDB_DIR_ENV = "NEXUS_BLENDER_PDB_DIR"
_EXTRACTOR_NAME = "blender_symbol_extractor.exe"
_STAGED_TOOL_DIR_NAME = "_resolver_tool"
_PDB_CONFIG_NAME = "blender_pdb.json"
_PDB_CONFIG_SCHEMA_VERSION = 2
_CACHE_FORMAT_VERSION = CACHE_FORMAT_VERSION
_EXTRACTOR_BUILD_VERSION = EXTRACTOR_BUILD_VERSION
_AUTO_EXTRACT_TIMEOUT_SECONDS = 20.0
_MANUAL_EXTRACT_TIMEOUT_SECONDS = 60.0
SymbolResolverErrorCode = WebSessionErrorCode
SYMBOL_RESOLVER_ERROR_CODES = frozenset(
    code
    for code in WebSessionErrorCode
    if code.value.startswith("symbol_") or code is WebSessionErrorCode.SYMBOLS_NOT_APPLICABLE
)
SYMBOL_CONFIG_MISSING_RESOLVER_CODES = frozenset(
    (
        WebSessionErrorCode.SYMBOL_BLENDER_EXE_NOT_FOUND,
        WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING,
        WebSessionErrorCode.SYMBOL_PDB_MISSING,
        WebSessionErrorCode.SYMBOL_EXTRACTOR_MISSING,
        WebSessionErrorCode.SYMBOL_RESOLUTION_IN_PROGRESS,
    )
)
SYMBOL_PDB_CANDIDATE_RETRYABLE_CODES = frozenset(
    (
        WebSessionErrorCode.SYMBOL_PDB_MISSING,
        WebSessionErrorCode.SYMBOL_PDB_MISMATCH,
        WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_FUNCTION_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_TYPE_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_PARAM_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_ENUM_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_MEMBER_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_CONSTANT_AMBIGUOUS,
        WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_AMBIGUOUS,
        WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_MISSING,
        WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_AMBIGUOUS,
    )
)


def coerce_symbol_resolver_error_code(code: SymbolResolverErrorCode | str) -> SymbolResolverErrorCode:
    if isinstance(code, WebSessionErrorCode):
        resolved = code
    else:
        resolved = WebSessionErrorCode(code)
    if resolved not in SYMBOL_RESOLVER_ERROR_CODES:
        raise ValueError(f"Unsupported symbol resolver error code: {resolved.value}")
    return resolved


class BlenderSymbolResolverError(RuntimeError):
    """Raised when Windows Blender symbols cannot be resolved safely."""

    def __init__(self, code: SymbolResolverErrorCode | str, message: str, path: Path | None = None) -> None:
        self.code = coerce_symbol_resolver_error_code(code)
        self.path = path
        super().__init__(f"{self.code}: {message}")


class SymbolResolutionStatus(StrEnum):
    """Machine-readable state for current Blender symbol preparation."""

    READY = "ready"
    IN_PROGRESS = "in_progress"
    FAILED = "failed"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class SymbolResolutionDiagnostic:
    code: SymbolResolverErrorCode
    message: str
    severity: str


@dataclass(frozen=True, slots=True)
class SymbolResolutionResult:
    status: SymbolResolutionStatus
    source: str
    message: str
    pdb_guid: str | None = None
    pdb_age: int | None = None
    pdb_path: str | None = None
    blender_exe_path: str | None = None
    searched_pdb_dirs: tuple[str, ...] = ()
    error_code: SymbolResolverErrorCode | None = None
    cache_path: Path | None = None
    warnings: tuple[SymbolResolutionDiagnostic, ...] = ()
    elapsed_ms: int | None = None
    retryable: bool = False
    config: BlenderSymbolsConfig | None = None


@dataclass(frozen=True, slots=True)
class BlenderSymbolEntry:
    id: int
    rva: int


@dataclass(frozen=True, slots=True)
class BlenderOffsetEntry:
    id: int
    offset: int


@dataclass(frozen=True, slots=True)
class BlenderConstantEntry:
    id: int
    value: int


@dataclass(frozen=True, slots=True)
class BlenderSymbolsConfig:
    source: str
    pdb_guid: str
    pdb_age: int
    pdb_path: str
    symbol_entries: tuple[BlenderSymbolEntry, ...]
    offset_entries: tuple[BlenderOffsetEntry, ...]
    constant_entries: tuple[BlenderConstantEntry, ...]

    @property
    def schema_version(self) -> int:
        return SCHEMA_VERSION

    @property
    def target_set_id(self) -> int:
        return TARGET_SET_ID

    @property
    def target_set(self) -> str:
        return TARGET_SET

    @property
    def required_set_hash(self) -> int:
        return REQUIRED_SET_HASH


@dataclass(frozen=True, slots=True)
class _CachedIdentity:
    exe_path: Path
    size: int
    mtime_ns: int
    identity: PeRsdsIdentity


@dataclass(frozen=True, slots=True)
class _ResolverInput:
    web_root: Path
    exe_path: Path
    identity: PeRsdsIdentity
    pdb_dir: Path | None
    searched_pdb_dirs: tuple[Path, ...]
    tool_path: Path
    failure_key: str
    timeout_seconds: float
    force: bool
    task_key: str = ""
    request_serial: int = 0


@dataclass(frozen=True, slots=True)
class _PdbCandidateFailure:
    pdb_dir: Path
    code: SymbolResolverErrorCode
    message: str
