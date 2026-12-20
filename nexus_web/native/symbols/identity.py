"""Blender executable identity discovery for Windows symbol resolution."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from ...contracts.errors import WebSessionErrorCode
from . import payload as _payload
from . import state
from .fsutil import _absolute_path, _open_binary, _path_is_file, _stat_path
from .models import _BLENDER_EXE_ENV, BlenderSymbolResolverError, _CachedIdentity
from .payload import PeRsdsIdentity, SymbolPayloadError
from .payload_config import _raise_payload_error

__all__ = [
    "_identity_for_current_blender",
    "_read_identity_for_process",
    "default_blender_exe_path",
    "read_pe_rsds",
]


def read_pe_rsds(exe_path: Path) -> PeRsdsIdentity:
    """Read the PDB GUID/Age embedded in ``blender.exe`` without opening the PDB."""

    try:
        return _payload.read_pe_rsds(exe_path, open_binary=_open_binary)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc, exe_path)


def _backend_blender_binary_path() -> Path | None:
    from ...backend import current_blender_binary_path

    path = current_blender_binary_path()
    if path is None:
        return None
    if path.name.lower() == "blender.exe" and _path_is_file(path):
        return path
    return None


def default_blender_exe_path() -> Path:
    backend_path = _backend_blender_binary_path()
    if backend_path is not None:
        return backend_path
    configured = os.environ.get(_BLENDER_EXE_ENV)
    if configured:
        return Path(configured)
    if sys.argv:
        argv_executable = Path(sys.argv[0])
        if argv_executable.name.lower() == "blender.exe" and _path_is_file(argv_executable):
            return argv_executable
    executable = Path(sys.executable)
    if executable.name.lower() == "blender.exe":
        return executable
    raise BlenderSymbolResolverError(
        WebSessionErrorCode.SYMBOL_BLENDER_EXE_NOT_FOUND,
        f"current process is not blender.exe; set {_BLENDER_EXE_ENV} for diagnostics",
        executable,
    )


def _identity_cache_signature(exe_path: Path) -> tuple[int, int] | None:
    try:
        stat = _stat_path(exe_path)
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _read_identity_for_process(exe_path: Path, *, force: bool) -> PeRsdsIdentity:
    signature = _identity_cache_signature(exe_path)
    if signature is not None and not force:
        with state._state_lock:
            cached = state._identity_cache
            if (
                cached is not None
                and cached.exe_path == exe_path
                and cached.size == signature[0]
                and cached.mtime_ns == signature[1]
            ):
                return cached.identity
    identity = read_pe_rsds(exe_path)
    if signature is not None:
        with state._state_lock:
            state._identity_cache = _CachedIdentity(
                exe_path=exe_path,
                size=signature[0],
                mtime_ns=signature[1],
                identity=identity,
            )
    return identity


def _identity_for_current_blender() -> PeRsdsIdentity | None:
    try:
        exe_path = _absolute_path(default_blender_exe_path())
        return _read_identity_for_process(exe_path, force=False)
    except BlenderSymbolResolverError:
        return None
