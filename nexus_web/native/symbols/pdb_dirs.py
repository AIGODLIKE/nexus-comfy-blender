"""Manual and automatic PDB directory selection."""

from __future__ import annotations

import json
import os
import time
from json import JSONDecodeError
from pathlib import Path
from typing import cast

from ...contracts.errors import WebSessionErrorCode
from ...contracts.json import stable_json_file_text
from ...identity.paths import runtime_config_dir
from . import identity
from .fsutil import _absolute_path, _path_is_file, _windows_extended_path
from .models import _PDB_CONFIG_NAME, _PDB_CONFIG_SCHEMA_VERSION, _PDB_DIR_ENV, BlenderSymbolResolverError
from .payload import JsonObject, PeRsdsIdentity

__all__ = [
    "_configured_pdb_dirs",
    "_early_failure_pdb_dirs",
    "_existing_pdb_dirs",
    "_select_pdb_dir",
    "clear_selected_pdb_dir",
    "remember_selected_pdb_dir",
    "selected_pdb_dir",
]


def _pdb_config_path() -> Path:
    return runtime_config_dir() / _PDB_CONFIG_NAME


def _read_pdb_config() -> JsonObject:
    config_path = _pdb_config_path()
    if not _path_is_file(config_path):
        return {}
    try:
        with open(_windows_extended_path(config_path), encoding="utf-8") as handle:
            raw_json = json.load(handle)
    except (OSError, JSONDecodeError):
        return {}
    if not isinstance(raw_json, dict):
        return {}
    raw_config = cast(JsonObject, raw_json)
    if raw_config.get("schema_version") != _PDB_CONFIG_SCHEMA_VERSION:
        return {}
    return raw_config


def _identity_config_key(identity: PeRsdsIdentity) -> str:
    return identity.key.upper()


def _selection_entries(config: JsonObject) -> JsonObject:
    if config.get("schema_version") != _PDB_CONFIG_SCHEMA_VERSION:
        return {}
    selections = config.get("selections")
    if not isinstance(selections, dict):
        return {}
    entries: JsonObject = {}
    for raw_key, raw_entry in selections.items():
        if not raw_key or not isinstance(raw_entry, dict):
            continue
        raw_path = raw_entry.get("pdb_dir")
        if not isinstance(raw_path, str) or not raw_path:
            continue
        entry: JsonObject = {"pdb_dir": raw_path}
        raw_source = raw_entry.get("source")
        if isinstance(raw_source, str) and raw_source:
            entry["source"] = raw_source
        raw_written_at = raw_entry.get("written_at_unix_ms")
        if isinstance(raw_written_at, int) and not isinstance(raw_written_at, bool):
            entry["written_at_unix_ms"] = raw_written_at
        entries[raw_key.upper()] = entry
    return entries


def _selected_pdb_dir_for_identity(identity: PeRsdsIdentity, config: JsonObject | None = None) -> Path | None:
    raw_config = config if config is not None else _read_pdb_config()
    raw_entry = _selection_entries(raw_config).get(_identity_config_key(identity))
    if not isinstance(raw_entry, dict):
        return None
    raw_path = raw_entry.get("pdb_dir")
    if isinstance(raw_path, str) and raw_path:
        return _absolute_path(Path(raw_path).expanduser())
    return None


def selected_pdb_dir(identity: PeRsdsIdentity | None = None) -> Path | None:
    """Return the persisted manual Blender PDB directory when present."""

    config = _read_pdb_config()
    if identity is not None:
        return _selected_pdb_dir_for_identity(identity, config)
    return None


def remember_selected_pdb_dir(path: str | Path) -> Path:
    """Persist a user-selected Blender PDB directory for Windows symbol resolution."""

    selected_dir = _absolute_path(Path(path).expanduser())
    written_at = int(time.time() * 1000.0)
    current_identity = identity._identity_for_current_blender()
    if current_identity is None:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING,
            "无法读取当前 Blender/PDB identity，因此不能安全绑定 PDB 目录。",
            selected_dir,
        )
    selections = _selection_entries(_read_pdb_config())
    selections[_identity_config_key(current_identity)] = {
        "pdb_dir": str(selected_dir),
        "source": "manual",
        "written_at_unix_ms": written_at,
    }
    payload: JsonObject = {
        "schema_version": _PDB_CONFIG_SCHEMA_VERSION,
        "selections": selections,
    }
    config_path = _pdb_config_path()
    encoded = stable_json_file_text(payload)
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(_windows_extended_path(config_path), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
    except OSError as exc:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_CACHE_WRITE_FAILED,
            f"could not write Blender PDB directory config: {exc}",
            config_path,
        ) from exc
    return selected_dir


def clear_selected_pdb_dir() -> bool:
    """Remove any persisted manual Blender PDB directory; return True when one existed."""

    config_path = _pdb_config_path()
    current_identity = identity._identity_for_current_blender()
    if current_identity is None:
        return False

    config = _read_pdb_config()
    next_selections = _selection_entries(config)
    had_selection = next_selections.pop(_identity_config_key(current_identity), None) is not None
    if not had_selection:
        return False
    if next_selections:
        payload: JsonObject = {
            "schema_version": _PDB_CONFIG_SCHEMA_VERSION,
            "selections": next_selections,
        }
        encoded = stable_json_file_text(payload)
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with open(_windows_extended_path(config_path), "w", encoding="utf-8", newline="\n") as handle:
                handle.write(encoded)
        except OSError:
            return False
        return had_selection
    try:
        config_path.unlink(missing_ok=True)
    except OSError:
        return False
    return had_selection


def _dedupe_pdb_dirs(dirs: list[Path]) -> tuple[Path, ...]:
    unique: list[Path] = []
    seen: set[str] = set()
    for raw_dir in dirs:
        directory = _absolute_path(raw_dir)
        key = os.path.normcase(str(directory))
        if key in seen:
            continue
        seen.add(key)
        unique.append(directory)
    return tuple(unique)


def _identity_independent_pdb_dirs(exe_path: Path | None) -> list[Path]:
    # PDB search roots that do not require the executable's embedded PDB path,
    # so early failures (no exe identity yet) can still report where we looked.
    dirs: list[Path] = []
    if exe_path is not None:
        dirs.append(exe_path.parent)
    configured = os.environ.get(_PDB_DIR_ENV)
    if configured:
        dirs.append(Path(configured))
    return dirs


def _configured_pdb_dirs(identity: PeRsdsIdentity, exe_path: Path) -> tuple[Path, ...]:
    dirs: list[Path] = [exe_path.parent]
    selected_dir = _selected_pdb_dir_for_identity(identity)
    if selected_dir is not None:
        dirs.append(selected_dir)
    configured = os.environ.get(_PDB_DIR_ENV)
    if configured:
        dirs.append(Path(configured))
    embedded = Path(identity.pdb_path)
    if embedded.is_absolute():
        dirs.append(embedded.parent)
    return _dedupe_pdb_dirs(dirs)


def _early_failure_pdb_dirs(exe_path: Path | None) -> tuple[Path, ...]:
    return _dedupe_pdb_dirs(_identity_independent_pdb_dirs(exe_path))


def _select_pdb_dir(candidates: tuple[Path, ...]) -> Path | None:
    for directory in candidates:
        if _path_is_file(directory / "blender.pdb"):
            return directory
    return None


def _existing_pdb_dirs(candidates: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(directory for directory in candidates if _path_is_file(directory / "blender.pdb"))
