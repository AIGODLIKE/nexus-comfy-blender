"""Deterministic identity for the extracted Zig library tree."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


class ZigTreeIdentityError(RuntimeError):
    """Raised when an extracted toolchain tree cannot be identified safely."""


def tree_content_identity(root: Path) -> tuple[int, str]:
    """Hash every relative path and file content without following symlinks."""

    if not root.is_dir() or root.is_symlink():
        raise ZigTreeIdentityError(f"toolchain tree is missing or is a symlink: {root}")
    paths: list[Path] = []
    for directory, directory_names, filenames in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        retained_directories: list[str] = []
        for name in sorted(directory_names):
            child = directory_path / name
            if child.is_symlink():
                raise ZigTreeIdentityError(f"toolchain tree contains a symlink: {child}")
            retained_directories.append(name)
        directory_names[:] = retained_directories
        for name in sorted(filenames):
            child = directory_path / name
            if child.is_symlink():
                raise ZigTreeIdentityError(f"toolchain tree contains a symlink: {child}")
            paths.append(child)
    if not paths:
        raise ZigTreeIdentityError(f"toolchain tree has no files: {root}")
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        file_digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    file_digest.update(chunk)
        except OSError as exc:
            raise ZigTreeIdentityError(f"toolchain file is unreadable: {path}: {exc}") from exc
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_digest.hexdigest().encode("ascii"))
        digest.update(b"\n")
    return len(paths), digest.hexdigest()


__all__ = ["ZigTreeIdentityError", "tree_content_identity"]
