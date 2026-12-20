"""Resource cache directory integrity checks."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from ....contracts.errors import WebSessionError, WebSessionErrorCode


def ensure_resource_cache_directory(directory: Path) -> None:
    """Create one cache directory and reject link-like paths."""

    try:
        directory.mkdir(parents=True, exist_ok=True)
        _reject_link_or_reparse_point(directory)
    except OSError as exc:
        raise WebSessionError(
            WebSessionErrorCode.CORRUPT,
            "Web resource cache directory is not a plain directory.",
        ) from exc


def _reject_link_or_reparse_point(directory: Path) -> None:
    info = directory.stat(follow_symlinks=False)
    if stat.S_ISLNK(info.st_mode) or _has_reparse_point(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError("Web resource cache path is not a plain directory.")


def _has_reparse_point(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse_point)


__all__ = ["ensure_resource_cache_directory"]
