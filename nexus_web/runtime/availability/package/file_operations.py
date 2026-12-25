"""Shared file integrity and durability operations for runtime packages."""

from __future__ import annotations

import functools
import hashlib
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final, NoReturn, TypeVar

_T = TypeVar("_T")
_HASH_CHUNK_BYTES: Final = 1024 * 1024
_WINDOWS_REPLACE_RETRY_DELAYS: Final = (0.005, 0.01, 0.02, 0.04, 0.08, 0.16)
_WINDOWS_IO_RETRY_DELAYS: Final = (0.05, 0.1, 0.2, 0.4, 0.8, 1.0, 1.5, 2.0)
_WINDOWS_CONTROL_SLEEP_SLICE_SECONDS: Final = 0.1
_WINDOWS_TRANSIENT_WINERRORS: Final[frozenset[int]] = frozenset({5, 32, 33})
_WINDOWS_DIR_REMOVE_WINERRORS: Final[frozenset[int]] = frozenset({5, 32, 33, 145})


def _is_windows_os() -> bool:
    return os.name == "nt"


def _is_windows_transient_io_error(error: OSError, *, allow_dir_not_empty: bool = False) -> bool:
    """Return whether an OSError matches a transient Windows scanner/sharing lock."""
    if not _is_windows_os():
        return False
    winerror = getattr(error, "winerror", None)
    if isinstance(winerror, int):
        codes = _WINDOWS_DIR_REMOVE_WINERRORS if allow_dir_not_empty else _WINDOWS_TRANSIENT_WINERRORS
        return winerror in codes
    return isinstance(error, PermissionError)


def _sleep_with_control(delay: float, check_control: Callable[[], None] | None) -> None:
    if check_control is None or delay <= _WINDOWS_CONTROL_SLEEP_SLICE_SECONDS:
        time.sleep(delay)
        if check_control is not None:
            check_control()
        return
    remaining = delay
    while remaining > 0.0:
        step = min(remaining, _WINDOWS_CONTROL_SLEEP_SLICE_SECONDS)
        time.sleep(step)
        check_control()
        remaining -= step


def _retry_windows_io(
    operation: Callable[[], _T],
    *,
    delays: tuple[float, ...] = _WINDOWS_IO_RETRY_DELAYS,
    allow_dir_not_empty: bool = False,
    check_control: Callable[[], None] | None = None,
) -> _T:
    """Retry transient Windows sharing/access locks with bounded backoff."""
    for delay in (*delays, None):
        if check_control is not None:
            check_control()
        try:
            return operation()
        except OSError as exc:
            if delay is None or not _is_windows_transient_io_error(exc, allow_dir_not_empty=allow_dir_not_empty):
                raise
            _sleep_with_control(delay, check_control)
    raise AssertionError("unreachable")


def filesystem_path(path: Path) -> Path:
    """Use the same Windows file namespace in Blender and worker processes.

    Blender does not necessarily opt into Win32 long paths. Normalize at
    filesystem ingress so descendants retain extended-length addressing,
    without resolving links or requiring a machine-wide policy change.
    """
    if os.name != "nt":
        return path
    text = os.fspath(path)
    if text.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    text = os.path.abspath(text)
    return Path("\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text)


def replace_json_file(temp_path: Path, path: Path) -> None:
    """Retry only short Windows reader-sharing conflicts, with a fixed bound."""
    _retry_windows_io(lambda: os.replace(temp_path, path), delays=_WINDOWS_REPLACE_RETRY_DELAYS)


def replace_file(
    source: Path,
    destination: Path,
    *,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Replace one file, retrying transient Windows scanner/sharing locks."""
    _retry_windows_io(lambda: os.replace(source, destination), check_control=check_control)


def rename_path(
    source: Path,
    destination: Path,
    *,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Rename one file or directory, retrying transient Windows scanner/sharing locks."""
    _retry_windows_io(lambda: source.rename(destination), check_control=check_control)


def remove_tree(
    path: Path,
    *,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Remove a directory tree, retrying transient Windows scanner/sharing locks."""

    def _remove() -> None:
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            if path.exists() or path.is_symlink():
                raise

    _retry_windows_io(_remove, allow_dir_not_empty=True, check_control=check_control)


def remove_empty_dir(
    path: Path,
    *,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Remove an empty directory, retrying transient Windows scanner/sharing locks."""

    def _rmdir() -> None:
        try:
            path.rmdir()
        except FileNotFoundError:
            return

    _retry_windows_io(_rmdir, allow_dir_not_empty=True, check_control=check_control)


def write_bytes_atomic(path: Path, data: bytes, *, durable: bool) -> None:
    """Atomically replace a record, preserving its exact bytes across platforms."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.parent / f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}"
    try:
        with temp_path.open("wb") as handle:
            handle.write(data)
            handle.flush()
            if durable:
                os.fsync(handle.fileno())
        replace_json_file(temp_path, path)
        if durable:
            fsync_directory(path.parent)
    except OSError:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def _fsync_file(path: Path) -> None:
    with path.open("r+b" if os.name == "nt" else "rb") as handle:
        os.fsync(handle.fileno())


def fsync_tree(root: Path, *, check_control: Callable[[], None] | None = None) -> None:
    """Flush a completed installation candidate without following links."""
    for directory, _dirs, files in walk_package_tree(root, topdown=False):
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                _retry_windows_io(functools.partial(_fsync_file, path), check_control=check_control)
        fsync_directory(Path(directory))


def walk_package_tree(root: Path, *, topdown: bool = True) -> Iterator[tuple[str, list[str], list[str]]]:
    """Never treat an unreadable package subtree as an empty directory."""

    def failed(error: OSError) -> NoReturn:
        raise error

    return os.walk(root, topdown=topdown, followlinks=False, onerror=failed)


def publish_directory(
    source: Path,
    destination: Path,
    *,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Persist both directory entries after publishing a completed candidate."""
    rename_path(source, destination, check_control=check_control)
    fsync_directory(destination.parent)
    fsync_directory(source.parent)


def sha256_file(path: Path, *, check_control: Callable[[], None] | None = None) -> str:
    """Return a file's SHA-256 digest as lowercase hex."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            if check_control is not None:
                check_control()
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def fsync_directory(path: Path) -> None:
    """Persist one directory entry update where the platform supports it."""

    if os.name == "nt":
        return
    directory_fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def nearest_existing_parent(path: Path) -> Path:
    """Return ``path`` or its nearest ancestor that currently exists."""

    current = path
    while not current.exists() and current.parent != current:
        current = current.parent
    return current


__all__ = [
    "filesystem_path",
    "fsync_directory",
    "fsync_tree",
    "nearest_existing_parent",
    "publish_directory",
    "remove_empty_dir",
    "remove_tree",
    "rename_path",
    "replace_file",
    "replace_json_file",
    "sha256_file",
    "walk_package_tree",
    "write_bytes_atomic",
]
