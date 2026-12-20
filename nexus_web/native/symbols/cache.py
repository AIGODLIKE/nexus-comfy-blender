"""Cache handling for Windows Blender symbol resolution."""

from __future__ import annotations

from pathlib import Path

from ...contracts.errors import WebSessionErrorCode
from . import payload as _payload
from .atomic_json import atomic_write_json
from .contract import SCHEMA_VERSION, TARGET_SET, cache_filename
from .fsutil import _cache_dir, _file_signature, _path_is_file
from .models import (
    _CACHE_FORMAT_VERSION,
    _EXTRACTOR_BUILD_VERSION,
    BlenderSymbolResolverError,
    BlenderSymbolsConfig,
    SymbolResolutionDiagnostic,
    SymbolResolverErrorCode,
)
from .payload import JsonObject, PeRsdsIdentity, SymbolPayloadError
from .payload_config import _config_from_entry, _read_json

__all__ = [
    "_cache_config",
    "_cache_path",
    "_failure_key",
    "_ready_key",
    "_write_cache_atomic",
]


def _cache_path(identity: PeRsdsIdentity) -> Path:
    return _cache_dir() / cache_filename(pdb_guid=identity.pdb_guid, pdb_age=identity.pdb_age)


def _warning(code: SymbolResolverErrorCode, message: str) -> SymbolResolutionDiagnostic:
    return SymbolResolutionDiagnostic(code=code, message=message, severity="warning")


def _cache_invalid(message: str) -> tuple[None, tuple[SymbolResolutionDiagnostic, ...]]:
    return None, (_warning(WebSessionErrorCode.SYMBOL_CACHE_INVALID, message),)


def _cache_config(
    identity: PeRsdsIdentity,
) -> tuple[BlenderSymbolsConfig | None, tuple[SymbolResolutionDiagnostic, ...]]:
    path = _cache_path(identity)
    if not _path_is_file(path):
        return None, ()
    try:
        cached = _read_json(path)
    except BlenderSymbolResolverError:
        return _cache_invalid("Cached Blender symbols were invalid and ignored.")
    try:
        _payload.validate_cache_metadata(
            cached,
            cache_format_version=_CACHE_FORMAT_VERSION,
            extractor_build_version=_EXTRACTOR_BUILD_VERSION,
        )
    except SymbolPayloadError as exc:
        if exc.code is WebSessionErrorCode.SYMBOL_CACHE_INVALID:
            return _cache_invalid(exc.message)
        return _cache_invalid("Cached Blender symbols were invalid and ignored.")
    try:
        return _config_from_entry("cache", identity, cached), ()
    except BlenderSymbolResolverError:
        return _cache_invalid("Cached Blender symbols were invalid and ignored.")


def _ready_key(identity: PeRsdsIdentity) -> str:
    return f"{identity.key.upper()}|{TARGET_SET}|{SCHEMA_VERSION}|{_CACHE_FORMAT_VERSION}|{_EXTRACTOR_BUILD_VERSION}"


def _failure_key(
    *,
    identity: PeRsdsIdentity,
    exe_path: Path,
    searched_pdb_dirs: tuple[Path, ...],
    tool_path: Path,
    timeout_seconds: float,
) -> str:
    pdb_context = ";".join(f"{path}|{_file_signature(path / 'blender.pdb')}" for path in searched_pdb_dirs)
    return "|".join(
        (
            str(exe_path),
            pdb_context,
            identity.key.upper(),
            TARGET_SET,
            str(SCHEMA_VERSION),
            str(_CACHE_FORMAT_VERSION),
            _EXTRACTOR_BUILD_VERSION,
            str(int(round(timeout_seconds))),
            _file_signature(tool_path),
        )
    )


def _write_cache_atomic(path: Path, payload: JsonObject) -> None:
    try:
        atomic_write_json(path, payload)
    except OSError as exc:
        raise BlenderSymbolResolverError(WebSessionErrorCode.SYMBOL_CACHE_WRITE_FAILED, str(exc), path) from exc
