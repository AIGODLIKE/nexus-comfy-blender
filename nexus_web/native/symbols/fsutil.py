"""Filesystem utilities for Windows Blender symbol resolution."""

from __future__ import annotations

import os
import shutil
import stat as stat_module
import tempfile
from pathlib import Path
from typing import BinaryIO

from ...contracts.errors import WebSessionErrorCode
from ...contracts.platform import is_windows
from ...identity.runtime import USER_DIRECTORY_NAME
from .models import (
    _CACHE_ROOT_ENV,
    _EXTRACTOR_NAME,
    _STAGED_TOOL_DIR_NAME,
    BlenderSymbolResolverError,
    SymbolResolverErrorCode,
    _ResolverInput,
)

__all__ = [
    "_absolute_path",
    "_cache_dir",
    "_file_signature",
    "_open_binary",
    "_path_is_file",
    "_stage_tool_file",
    "_staged_resolver_input",
    "_tool_root",
    "_windows_extended_path",
]


def _cache_dir() -> Path:
    configured = os.environ.get(_CACHE_ROOT_ENV)
    if configured:
        return Path(configured)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / USER_DIRECTORY_NAME / "blender_symbol_cache"
    return Path.home() / ".cache" / USER_DIRECTORY_NAME / "blender_symbol_cache"


def _tool_stage_dir() -> Path:
    primary = _cache_dir() / _STAGED_TOOL_DIR_NAME
    # MAX_PATH on Windows is 260; the extractor itself adds ~60 chars of filename.
    # fall back to %TEMP% when the cache path is already too long to safely append.
    if len(str(primary)) < 180:
        return primary
    return Path(tempfile.gettempdir()) / USER_DIRECTORY_NAME / "blender_pdb_resolver_tool"


def _absolute_path(path: Path) -> Path:
    if not is_windows():
        return path.resolve(strict=False)
    return Path(os.path.abspath(os.fspath(path)))


def _windows_extended_path(path: Path) -> str:
    # prefix with \\?\ to lift the MAX_PATH (260 char) limit for all file ops.
    # UNC paths (\\server\share\...) need the \\?\UNC\ form instead.
    if not is_windows():
        return str(_absolute_path(path))
    raw_path = os.fspath(path)
    if raw_path.startswith("\\\\?\\"):
        return raw_path
    text = str(_absolute_path(path))
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def _stat_path(path: Path) -> os.stat_result:
    return os.stat(_windows_extended_path(path))


def _path_is_file(path: Path) -> bool:
    try:
        return stat_module.S_ISREG(_stat_path(path).st_mode)
    except OSError:
        return False


def _open_binary(path: Path) -> BinaryIO:
    return open(_windows_extended_path(path), "rb")


def _stage_tool_file(source: Path, destination: Path, *, missing_code: SymbolResolverErrorCode) -> None:
    try:
        source_stat = _stat_path(source)
    except OSError as exc:
        raise BlenderSymbolResolverError(missing_code, str(source), source) from exc
    try:
        destination_stat = _stat_path(destination)
    except OSError:
        destination_stat = None
    if (
        destination_stat is not None
        and destination_stat.st_size == source_stat.st_size
        and destination_stat.st_mtime_ns == source_stat.st_mtime_ns
    ):
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(_windows_extended_path(source), _windows_extended_path(destination))
    except OSError as exc:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_EXTRACTOR_STAGE_FAILED, str(exc), destination
        ) from exc


def _staged_resolver_input(input_data: _ResolverInput) -> _ResolverInput:
    if not is_windows():
        return input_data
    stage_dir = _tool_stage_dir()
    tool_path = stage_dir / _EXTRACTOR_NAME
    _stage_tool_file(input_data.tool_path, tool_path, missing_code=WebSessionErrorCode.SYMBOL_EXTRACTOR_MISSING)
    return _ResolverInput(
        web_root=input_data.web_root,
        exe_path=input_data.exe_path,
        identity=input_data.identity,
        pdb_dir=input_data.pdb_dir,
        searched_pdb_dirs=input_data.searched_pdb_dirs,
        tool_path=tool_path,
        failure_key=input_data.failure_key,
        timeout_seconds=input_data.timeout_seconds,
        force=input_data.force,
    )


def _file_signature(path: Path) -> str:
    try:
        stat = _stat_path(path)
    except OSError:
        return f"{path}:missing"
    return f"{path}:{stat.st_size}:{stat.st_mtime_ns}"


def _tool_root(web_root: Path) -> Path:
    return web_root / "native" / "symbols" / "blender_pdb_resolver"
