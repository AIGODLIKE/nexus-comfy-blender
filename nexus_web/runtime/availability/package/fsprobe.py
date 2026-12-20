"""Lightweight filesystem probes shared across runtime package checks."""

from __future__ import annotations

from pathlib import Path


def ensure_file_readable(path: Path) -> None:
    """Open ``path`` and read one byte to confirm it is actually readable.

    A bare ``exists()`` check passes for files that later fail to open (broken
    permissions, dangling links), so package verification reads a byte to surface
    that failure as the caller's ``OSError`` instead of a later runtime crash.
    """

    with path.open("rb") as handle:
        handle.read(1)


__all__ = ["ensure_file_readable"]
