"""Atomic JSON writes shared by the symbol cache and the standalone resolver."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .fsutil import _path_is_file, _windows_extended_path
from .payload import JsonObject

__all__ = ["atomic_write_json"]


def atomic_write_json(path: Path, payload: JsonObject) -> None:
    """Write ``payload`` to ``path`` atomically.

    The parent directory is created if needed, the JSON is fully flushed and
    fsynced to a uniquely named temporary file, then ``os.replace`` swaps it into
    place. The temp name carries the pid and thread id so concurrent writers for
    the same path never clobber each other's in-flight files, and all file ops go
    through the Windows extended-length path form to tolerate paths beyond 260
    characters. On failure the temp file is cleaned up; if cleanup itself fails the
    raised ``OSError`` carries both messages. Callers translate ``OSError`` into
    their own domain exception type.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with open(_windows_extended_path(temp_path), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(_windows_extended_path(temp_path), _windows_extended_path(path))
    except OSError as exc:
        try:
            if _path_is_file(temp_path):
                os.unlink(_windows_extended_path(temp_path))
        except OSError as cleanup_exc:
            raise OSError(f"{exc}; temporary cache cleanup failed: {cleanup_exc}") from exc
        raise
