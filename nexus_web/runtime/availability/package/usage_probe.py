"""Runtime occupancy probes, embedded verbatim in the standalone macOS installer.

Keep dependencies in the Python standard library so the offline kit runs on its own.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from pathlib import Path

LEASE_LOCK_SUFFIX = ".lock"


def _is_link_entry(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _directory_exists(path: Path) -> bool:
    # A missing child is normal on first install. A broken link higher up is
    # indistinguishable from an empty layout unless we check the nearest entry.
    candidate = path
    while True:
        try:
            candidate.lstat()
        except FileNotFoundError:
            if candidate == candidate.parent:
                raise
            candidate = candidate.parent
            continue
        if not stat.S_ISDIR(candidate.stat().st_mode):
            raise NotADirectoryError(str(candidate))
        return candidate == path


def _is_plain_file(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and not _is_link_entry(info)


def _directory_key(directory: Path) -> tuple[int, int] | str:
    info = directory.stat()
    return (info.st_dev, info.st_ino) if info.st_ino else os.path.realpath(directory)


def _legacy_roots(data_root: Path) -> Iterator[Path]:
    for layout in ("runtimes", "processes"):
        base = data_root / layout
        if _directory_exists(base):
            yield base


def _legacy_record_paths(data_root: Path, record_name: str) -> Iterator[Path]:
    # Both the runtime ID and helper key can contain multiple path segments.
    # Track ancestors per branch so relocated directories and sibling aliases work.
    pending: list[tuple[Path, bool, frozenset[tuple[int, int] | str]]] = [
        (base, False, frozenset()) for base in _legacy_roots(data_root)
    ]
    seen: set[tuple[tuple[int, int] | str, bool, bool]] = set()
    while pending:
        directory, under_helpers, ancestors = pending.pop()
        key = _directory_key(directory)
        if key in ancestors:
            raise OSError(f"Cycle in legacy helper directories: {directory}")
        in_state = under_helpers and directory.name.casefold() == "state"
        visit = (key, under_helpers, in_state)
        if visit in seen:
            continue
        seen.add(visit)
        lineage = ancestors | {key}
        for entry in directory.iterdir():
            info = entry.lstat()
            if in_state and entry.name.casefold() == record_name:
                if not _is_plain_file(info):
                    raise OSError(f"Invalid legacy helper record: {entry}")
                yield entry
                continue
            if _is_link_entry(info):
                info = entry.stat()
            if stat.S_ISDIR(info.st_mode):
                pending.append((entry, under_helpers or entry.name.casefold() == "helpers", lineage))
            elif under_helpers and entry.name.casefold() == "state":
                raise OSError(f"Invalid legacy helper state directory: {entry}")


def legacy_records_in_use(data_root: Path, record_name: str, record_in_use: Callable[[Path], bool]) -> bool:
    """Allow installation only when both legacy layouts can be inspected safely."""
    try:
        return any(record_in_use(record) for record in _legacy_record_paths(data_root, record_name))
    except OSError:
        return True


def held_usage_lease(usage_root: Path, metadata_names: frozenset[str], probe: Callable[[Path], bool]) -> bool:
    try:
        try:
            root_info = usage_root.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(root_info.st_mode) or _is_link_entry(root_info):
            return True
        for package_dir in usage_root.iterdir():
            info = package_dir.lstat()
            if _is_link_entry(info):
                return True
            if package_dir.name in metadata_names and stat.S_ISREG(info.st_mode):
                continue
            if not stat.S_ISDIR(info.st_mode):
                return True
            for entry in package_dir.iterdir():
                if entry.suffix.lower() == LEASE_LOCK_SUFFIX and (not _is_plain_file(entry.lstat()) or probe(entry)):
                    return True
    except OSError:
        return True
    return False
