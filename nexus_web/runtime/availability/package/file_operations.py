"""Shared file integrity and durability operations for runtime packages."""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final, NoReturn

_HASH_CHUNK_BYTES: Final = 1024 * 1024
_WINDOWS_REPLACE_RETRY_DELAYS: Final = (0.005, 0.01, 0.02, 0.04, 0.08, 0.16)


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
    for delay in (*_WINDOWS_REPLACE_RETRY_DELAYS, None):
        try:
            os.replace(temp_path, path)
            return
        except PermissionError:
            if os.name != "nt" or delay is None:
                raise
            time.sleep(delay)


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


def fsync_tree(root: Path) -> None:
    """Flush a completed installation candidate without following links."""
    for directory, _dirs, files in walk_package_tree(root, topdown=False):
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                with path.open("r+b" if os.name == "nt" else "rb") as handle:
                    os.fsync(handle.fileno())
        fsync_directory(Path(directory))


def walk_package_tree(root: Path, *, topdown: bool = True) -> Iterator[tuple[str, list[str], list[str]]]:
    """Never treat an unreadable package subtree as an empty directory."""

    def failed(error: OSError) -> NoReturn:
        raise error

    return os.walk(root, topdown=topdown, followlinks=False, onerror=failed)


def publish_directory(source: Path, destination: Path) -> None:
    """Persist both directory entries after publishing a completed candidate."""
    source.rename(destination)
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


__all__ = ["fsync_directory", "nearest_existing_parent", "sha256_file"]
