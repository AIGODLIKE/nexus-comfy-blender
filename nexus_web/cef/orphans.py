"""Stale helper-process and runtime-data cleanup orchestration."""

from __future__ import annotations

import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..identity.paths import (
    HELPER_CEF_ROOT_DIR_NAME,
    HELPER_CONTROL_DIR_NAME,
    HELPER_CRASH_DUMPS_DIR_NAME,
    HELPER_LOGS_DIR_NAME,
    HELPER_STATE_DIR_NAME,
    WebHelperDataPaths,
    runtime_cache_root,
    runtime_data_root,
)
from . import helper_state, process_control

_RUNTIME_DIR_PREFIX = "web_runtime_"
_PROCESS_DIR_RE = re.compile(r"^process_[0-9]+_[0-9a-fA-F]{32}$")
_DEFAULT_RUNTIME_DATA_MIN_AGE_SECONDS = 24.0 * 60.0 * 60.0


# INTENTIONAL_KEEP: Cleanup is destructive and low-frequency; the report is
# retained as diagnostic evidence even when the startup caller ignores it.
@dataclass(frozen=True, slots=True)
class RuntimeDataCleanupReport:
    """Summary of one conservative Web runtime-data cleanup pass."""

    runtime_dirs_scanned: int
    runtime_dirs_removed: int
    helper_state_files_removed: int
    stale_helpers_stopped: int
    duplicate_helpers_stopped: int
    active_runtime_dirs_skipped: int
    recent_runtime_dirs_skipped: int
    failed_paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _RuntimeCleanupPolicy:
    current_runtime_id: str | None
    current_host_pid: int | None
    protected_process_token: str | None
    protected_helper_pid: int | None
    minimum_age_seconds: float
    dry_run: bool


def _empty_failed_paths() -> list[str]:
    return []


@dataclass(slots=True)
class _RuntimeCleanupStats:
    runtime_dirs_scanned: int = 0
    runtime_dirs_removed: int = 0
    helper_state_files_removed: int = 0
    stale_helpers_stopped: int = 0
    duplicate_helpers_stopped: int = 0
    active_runtime_dirs_skipped: int = 0
    recent_runtime_dirs_skipped: int = 0
    failed_paths: list[str] = field(default_factory=_empty_failed_paths)


@dataclass(slots=True)
class _RuntimeDirCleanupState:
    active: bool = False
    recent_or_blocked: bool = False


def cleanup_stale_helper_state(helper_paths: WebHelperDataPaths) -> None:
    """Stop a previously recorded helper when its host process is gone."""

    state = helper_state.read_helper_state(helper_paths)
    if state is None:
        return
    if not process_control.pid_is_alive(state.helper_pid):
        helper_state.clear_helper_state(helper_paths)
        return
    if process_control.pid_is_alive(state.host_pid):
        return

    if process_control.stop_state_process(helper_paths, state, dry_run=False):
        helper_state.clear_helper_state(helper_paths)


def cleanup_runtime_data(
    *,
    current_runtime_id: str | None = None,
    current_host_pid: int | None = None,
    protected_process_token: str | None = None,
    protected_helper_pid: int | None = None,
    minimum_age_seconds: float = _DEFAULT_RUNTIME_DATA_MIN_AGE_SECONDS,
    dry_run: bool = False,
) -> RuntimeDataCleanupReport:
    """Clean stale Web runtime data without touching the active runtime."""

    runtimes_root = runtime_data_root() / "runtimes"
    processes_root = runtime_data_root() / "processes"
    policy = _RuntimeCleanupPolicy(
        current_runtime_id=current_runtime_id,
        current_host_pid=current_host_pid,
        protected_process_token=protected_process_token,
        protected_helper_pid=protected_helper_pid,
        minimum_age_seconds=minimum_age_seconds,
        dry_run=dry_run,
    )
    stats = _RuntimeCleanupStats()
    runtime_dirs = _iter_runtime_dirs(runtimes_root) if runtimes_root.exists() else ()
    process_dirs = _iter_process_dirs(processes_root) if processes_root.exists() else ()
    for runtime_dir in (*runtime_dirs, *process_dirs):
        _cleanup_one_runtime_dir(runtime_dir, policy=policy, stats=stats)
    return _runtime_cleanup_report(stats)


def _runtime_cleanup_report(stats: _RuntimeCleanupStats) -> RuntimeDataCleanupReport:
    return RuntimeDataCleanupReport(
        runtime_dirs_scanned=stats.runtime_dirs_scanned,
        runtime_dirs_removed=stats.runtime_dirs_removed,
        helper_state_files_removed=stats.helper_state_files_removed,
        stale_helpers_stopped=stats.stale_helpers_stopped,
        duplicate_helpers_stopped=stats.duplicate_helpers_stopped,
        active_runtime_dirs_skipped=stats.active_runtime_dirs_skipped,
        recent_runtime_dirs_skipped=stats.recent_runtime_dirs_skipped,
        failed_paths=tuple(stats.failed_paths),
    )


def _cleanup_one_runtime_dir(runtime_dir: Path, *, policy: _RuntimeCleanupPolicy, stats: _RuntimeCleanupStats) -> None:
    stats.runtime_dirs_scanned += 1
    dir_state = _RuntimeDirCleanupState()
    for state_path in _iter_helper_state_paths(runtime_dir):
        _cleanup_helper_state_path(state_path, policy=policy, stats=stats, dir_state=dir_state)
    if dir_state.active:
        stats.active_runtime_dirs_skipped += 1
        return
    if dir_state.recent_or_blocked or _path_age_seconds(runtime_dir) < policy.minimum_age_seconds:
        stats.recent_runtime_dirs_skipped += 1
        return
    if _remove_runtime_dir(runtime_dir, dry_run=policy.dry_run, failed_paths=stats.failed_paths):
        stats.runtime_dirs_removed += 1


def _cleanup_helper_state_path(
    state_path: Path,
    *,
    policy: _RuntimeCleanupPolicy,
    stats: _RuntimeCleanupStats,
    dir_state: _RuntimeDirCleanupState,
) -> None:
    helper_paths = _helper_paths_from_state_path(state_path)
    if helper_paths is None:
        return
    state = helper_state.read_helper_state(helper_paths)
    if state is None:
        _cleanup_unreadable_helper_state(state_path, policy=policy, stats=stats, dir_state=dir_state)
        return
    _cleanup_readable_helper_state(state_path, helper_paths, state, policy=policy, stats=stats, dir_state=dir_state)


def _cleanup_unreadable_helper_state(
    state_path: Path,
    *,
    policy: _RuntimeCleanupPolicy,
    stats: _RuntimeCleanupStats,
    dir_state: _RuntimeDirCleanupState,
) -> None:
    if _path_age_seconds(state_path) < policy.minimum_age_seconds:
        dir_state.recent_or_blocked = True
        return
    if _remove_file(state_path, dry_run=policy.dry_run, failed_paths=stats.failed_paths):
        stats.helper_state_files_removed += 1
        return
    dir_state.recent_or_blocked = True


def _cleanup_readable_helper_state(
    state_path: Path,
    helper_paths: WebHelperDataPaths,
    state: helper_state.PersistedHelperIdentity,
    *,
    policy: _RuntimeCleanupPolicy,
    stats: _RuntimeCleanupStats,
    dir_state: _RuntimeDirCleanupState,
) -> None:
    helper_alive = process_control.pid_is_alive(state.helper_pid)
    host_alive = process_control.pid_is_alive(state.host_pid)
    protected_current_helper = process_control.state_is_protected(
        state,
        protected_process_token=policy.protected_process_token,
        protected_helper_pid=policy.protected_helper_pid,
    )
    duplicate_for_current_host = _state_is_duplicate_for_current_host(
        state,
        policy=policy,
        protected_current_helper=protected_current_helper,
    )
    if _live_state_keeps_runtime_active(
        helper_alive=helper_alive,
        host_alive=host_alive,
        duplicate_for_current_host=duplicate_for_current_host,
    ):
        dir_state.active = True
        return
    if helper_alive:
        if not process_control.stop_state_process(helper_paths, state, dry_run=policy.dry_run):
            dir_state.active = True
            return
        if duplicate_for_current_host:
            stats.duplicate_helpers_stopped += 1
        else:
            stats.stale_helpers_stopped += 1
    if _remove_file(state_path, dry_run=policy.dry_run, failed_paths=stats.failed_paths):
        stats.helper_state_files_removed += 1
        return
    dir_state.recent_or_blocked = True


def _state_is_duplicate_for_current_host(
    state: helper_state.PersistedHelperIdentity,
    *,
    policy: _RuntimeCleanupPolicy,
    protected_current_helper: bool,
) -> bool:
    return (
        policy.current_runtime_id is not None
        and policy.current_host_pid is not None
        and state.host_pid == policy.current_host_pid
        and state.runtime_id != policy.current_runtime_id
        and not protected_current_helper
    )


def _live_state_keeps_runtime_active(
    *,
    helper_alive: bool,
    host_alive: bool,
    duplicate_for_current_host: bool,
) -> bool:
    return helper_alive and host_alive and not duplicate_for_current_host


def _iter_runtime_dirs(runtimes_root: Path) -> tuple[Path, ...]:
    try:
        children = tuple(runtimes_root.iterdir())
    except OSError:
        return ()
    return tuple(child for child in children if child.is_dir() and child.name.startswith(_RUNTIME_DIR_PREFIX))


def _iter_process_dirs(processes_root: Path) -> tuple[Path, ...]:
    try:
        children = tuple(processes_root.iterdir())
    except OSError:
        return ()
    return tuple(child for child in children if child.is_dir() and _PROCESS_DIR_RE.fullmatch(child.name))


def _iter_helper_state_paths(runtime_dir: Path) -> tuple[Path, ...]:
    try:
        return tuple(runtime_dir.glob(f"helpers/*/{HELPER_STATE_DIR_NAME}/{helper_state.HELPER_STATE_FILE}"))
    except OSError:
        return ()


def _helper_paths_from_state_path(state_path: Path) -> WebHelperDataPaths | None:
    if state_path.name != helper_state.HELPER_STATE_FILE or state_path.parent.name != HELPER_STATE_DIR_NAME:
        return None
    helper_root = state_path.parent.parent
    if helper_root.parent.name != "helpers":
        return None
    process_root = helper_root.parent.parent
    data_root = runtime_data_root()
    cache_root = runtime_cache_root()
    try:
        if process_root.parent.name == "processes":
            cef_root_dir = cache_root / process_root.relative_to(data_root) / HELPER_CEF_ROOT_DIR_NAME
        else:
            cef_root_dir = cache_root / helper_root.relative_to(data_root) / HELPER_CEF_ROOT_DIR_NAME
    except ValueError:
        cef_root_dir = helper_root / HELPER_CEF_ROOT_DIR_NAME
    return WebHelperDataPaths(
        root=helper_root,
        control_dir=helper_root / HELPER_CONTROL_DIR_NAME,
        state_dir=helper_root / HELPER_STATE_DIR_NAME,
        logs_dir=helper_root / HELPER_LOGS_DIR_NAME,
        crash_dumps_dir=helper_root / HELPER_CRASH_DUMPS_DIR_NAME,
        cef_root_dir=cef_root_dir,
    )


def _path_age_seconds(path: Path) -> float:
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return 0.0


def _remove_file(path: Path, *, dry_run: bool, failed_paths: list[str]) -> bool:
    if dry_run:
        return True
    try:
        path.unlink(missing_ok=True)
    except OSError:
        failed_paths.append(str(path))
        return False
    return True


def _remove_runtime_dir(path: Path, *, dry_run: bool, failed_paths: list[str]) -> bool:
    if dry_run:
        return True
    try:
        shutil.rmtree(path)
    except OSError:
        failed_paths.append(str(path))
        return False
    return True


__all__ = [
    "RuntimeDataCleanupReport",
    "cleanup_stale_helper_state",
    "cleanup_runtime_data",
]
