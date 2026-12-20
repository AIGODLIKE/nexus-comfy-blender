"""Time-sliced filesystem snapshots for local-page auto reload."""

from __future__ import annotations

import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ...contracts.errors import ignore_exception

AUTO_RELOAD_SCAN_INTERVAL_SECONDS = 0.5
AUTO_RELOAD_SETTLE_SECONDS = 1.0
AUTO_RELOAD_SCAN_SLICE_SECONDS = 0.004
AUTO_RELOAD_RETRY_DELAYS_SECONDS = (0.5, 1.0, 2.0, 5.0)
AUTO_RELOAD_SLOW_SCAN_SECONDS = 0.25
AUTO_RELOAD_SLOW_SCAN_COUNT = 3


@dataclass(frozen=True, slots=True)
class WebAutoReloadFileStamp:
    """Metadata used to recognize a local resource replacement or write."""

    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int


WebAutoReloadSnapshot = dict[str, WebAutoReloadFileStamp]


def _new_snapshot() -> WebAutoReloadSnapshot:
    return {}


class _ScandirIterator(Protocol):
    def __next__(self) -> os.DirEntry[str]: ...

    def close(self) -> None: ...


@dataclass(slots=True)
class _ScanCursor:
    root: Path
    pending_directories: list[Path]
    snapshot: WebAutoReloadSnapshot = field(default_factory=_new_snapshot)
    iterator: _ScandirIterator | None = None
    started_at_monotonic: float = 0.0

    def close(self) -> None:
        iterator = self.iterator
        self.iterator = None
        if iterator is not None:
            iterator.close()


@dataclass(slots=True)
class WebAutoReloadRootState:
    """One shared resource root's scan, snapshot, and generation state."""

    root: Path
    applied_snapshot: WebAutoReloadSnapshot | None = None
    observed_snapshot: WebAutoReloadSnapshot | None = None
    changed_at_monotonic: float | None = None
    generation: int = 0
    scan: _ScanCursor | None = None
    next_scan_at_monotonic: float = 0.0
    failure_count: int = 0
    error_active: bool = False
    slow_scan_count: int = 0


def scan_web_auto_reload_root_slice(
    root_state: WebAutoReloadRootState,
    *,
    now_monotonic: float,
    budget_seconds: float,
) -> None:
    """Advance one root scan without exceeding the cooperative work budget."""

    if root_state.scan is None:
        root_state.scan = _new_scan_cursor(root_state.root, now_monotonic=now_monotonic)
    cursor = root_state.scan
    deadline = time.perf_counter() + max(0.0, budget_seconds)
    work_units = 0
    try:
        while work_units == 0 or time.perf_counter() < deadline:
            if not _advance_root_scan_step(root_state, cursor, now_monotonic=now_monotonic):
                return
            work_units += 1
    except OSError as exc:
        _fail_root_scan(root_state, exc, now_monotonic=now_monotonic)


def _advance_root_scan_step(
    root_state: WebAutoReloadRootState,
    cursor: _ScanCursor,
    *,
    now_monotonic: float,
) -> bool:
    iterator = cursor.iterator
    if iterator is None:
        if not cursor.pending_directories:
            _finish_root_scan(root_state, cursor, now_monotonic=now_monotonic)
            return False
        cursor.iterator = os.scandir(cursor.pending_directories.pop())
        return True
    try:
        entry = next(iterator)
    except StopIteration:
        cursor.close()
        if not cursor.pending_directories:
            _finish_root_scan(root_state, cursor, now_monotonic=now_monotonic)
            return False
        return True
    _append_scan_entry(cursor, entry)
    return True


def close_web_auto_reload_root_scan(root_state: WebAutoReloadRootState) -> None:
    """Close one in-progress directory scan and discard its partial snapshot."""

    cursor = root_state.scan
    root_state.scan = None
    if cursor is not None:
        cursor.close()


def _new_scan_cursor(root: Path, *, now_monotonic: float) -> _ScanCursor:
    return _ScanCursor(
        root=root,
        pending_directories=[root],
        started_at_monotonic=now_monotonic,
    )


def _append_scan_entry(cursor: _ScanCursor, entry: os.DirEntry[str]) -> None:
    entry_stat = entry.stat(follow_symlinks=False)
    entry_path = Path(entry.path)
    if _needs_windows_inode_fallback(entry_stat):
        entry_stat = entry_path.stat(follow_symlinks=False)
    if stat.S_ISLNK(entry_stat.st_mode) or _is_reparse_point(entry_stat):
        return
    if stat.S_ISDIR(entry_stat.st_mode):
        cursor.pending_directories.append(entry_path)
        return
    if not stat.S_ISREG(entry_stat.st_mode):
        return
    relative_path = entry_path.relative_to(cursor.root).as_posix()
    cursor.snapshot[relative_path] = WebAutoReloadFileStamp(
        device=int(entry_stat.st_dev),
        inode=int(entry_stat.st_ino),
        size=int(entry_stat.st_size),
        modified_ns=int(entry_stat.st_mtime_ns),
        changed_ns=int(entry_stat.st_ctime_ns),
    )


def _needs_windows_inode_fallback(entry_stat: os.stat_result) -> bool:
    return os.name == "nt" and entry_stat.st_ino == 0


def _is_reparse_point(entry_stat: os.stat_result) -> bool:
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attributes = getattr(entry_stat, "st_file_attributes", 0)
    return bool(reparse_flag and attributes & reparse_flag)


def _finish_root_scan(
    root_state: WebAutoReloadRootState,
    cursor: _ScanCursor,
    *,
    now_monotonic: float,
) -> None:
    cursor.close()
    root_state.scan = None
    scan_duration = max(0.0, now_monotonic - cursor.started_at_monotonic)
    snapshot = cursor.snapshot
    _record_scan_duration(root_state, duration=scan_duration, file_count=len(snapshot))
    was_error = root_state.error_active
    root_state.failure_count = 0
    root_state.error_active = False
    root_state.next_scan_at_monotonic = now_monotonic + AUTO_RELOAD_SCAN_INTERVAL_SECONDS
    if was_error:
        ignore_exception(
            "WebHostAutoReload",
            RuntimeError(f"Local page resource root is readable again: {root_state.root}"),
            "local page auto-reload scan recovered",
            throttle_key=f"WebHostAutoReload:scan_recovered:{root_state.root}",
        )
    if root_state.applied_snapshot is None:
        root_state.applied_snapshot = snapshot
        root_state.observed_snapshot = snapshot
        root_state.changed_at_monotonic = None
        return
    if root_state.observed_snapshot != snapshot:
        root_state.observed_snapshot = snapshot
        root_state.changed_at_monotonic = now_monotonic
        return
    changed_at = root_state.changed_at_monotonic
    if changed_at is None or now_monotonic - changed_at < AUTO_RELOAD_SETTLE_SECONDS:
        return
    root_state.changed_at_monotonic = None
    if snapshot == root_state.applied_snapshot:
        return
    root_state.applied_snapshot = snapshot
    root_state.generation += 1


def _record_scan_duration(root_state: WebAutoReloadRootState, *, duration: float, file_count: int) -> None:
    if duration <= AUTO_RELOAD_SLOW_SCAN_SECONDS:
        root_state.slow_scan_count = 0
        return
    root_state.slow_scan_count += 1
    if root_state.slow_scan_count < AUTO_RELOAD_SLOW_SCAN_COUNT:
        return
    ignore_exception(
        "WebHostAutoReload",
        RuntimeError(f"Local page resource scan took {duration:.3f}s for {file_count} files."),
        "local page auto-reload root is slow; use a smaller dedicated page root",
        throttle_key=f"WebHostAutoReload:slow_root:{root_state.root}",
    )


def _fail_root_scan(
    root_state: WebAutoReloadRootState,
    exc: OSError,
    *,
    now_monotonic: float,
) -> None:
    close_web_auto_reload_root_scan(root_state)
    index = min(root_state.failure_count, len(AUTO_RELOAD_RETRY_DELAYS_SECONDS) - 1)
    root_state.failure_count += 1
    root_state.error_active = True
    root_state.next_scan_at_monotonic = now_monotonic + AUTO_RELOAD_RETRY_DELAYS_SECONDS[index]
    ignore_exception(
        "WebHostAutoReload",
        exc,
        "local page auto-reload scan failed; the current page remains open",
        throttle_key=f"WebHostAutoReload:scan:{root_state.root}",
    )


__all__ = [
    "AUTO_RELOAD_RETRY_DELAYS_SECONDS",
    "AUTO_RELOAD_SCAN_INTERVAL_SECONDS",
    "AUTO_RELOAD_SCAN_SLICE_SECONDS",
    "AUTO_RELOAD_SETTLE_SECONDS",
    "WebAutoReloadFileStamp",
    "WebAutoReloadRootState",
    "WebAutoReloadSnapshot",
    "close_web_auto_reload_root_scan",
    "scan_web_auto_reload_root_slice",
]
