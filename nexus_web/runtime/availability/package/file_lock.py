"""Cross-platform system file lock primitive for install, job, artifact, and usage locks."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import TracebackType
from typing import Protocol, TextIO, cast

from ....contracts.json import JSONScalarObject


class _WindowsFileLockModule(Protocol):
    LK_LOCK: int
    LK_NBLCK: int
    LK_UNLCK: int

    def locking(self, fd: int, mode: int, nbytes: int, /) -> None:
        """Lock or unlock a byte range on Windows."""


class _PosixFileLockModule(Protocol):
    LOCK_EX: int
    LOCK_NB: int
    LOCK_UN: int

    def flock(self, fd: int, operation: int, /) -> None:
        """Lock or unlock a file descriptor on POSIX."""


class SystemFileLock:
    """OS-level advisory file lock with blocking and non-blocking acquire modes.

    One lock file is guarded by one byte range (Windows) or one flock (POSIX).
    ``acquire(blocking=False)`` returns ``False`` instead of waiting when another
    process holds the lock; the blocking mode waits on POSIX and uses the
    msvcrt retry loop (about ten seconds) on Windows before raising ``OSError``.
    A successful owning acquire rewrites the lock file with small JSON diagnostics.
    Read-only liveness probes can disable that write to avoid unnecessary fsyncs.
    """

    def __init__(
        self,
        path: Path,
        *,
        diagnostics: JSONScalarObject | None = None,
        write_diagnostics: bool = True,
    ) -> None:
        self._path = path
        self._diagnostics = diagnostics
        self._write_diagnostics_on_acquire = write_diagnostics
        self._handle: TextIO | None = None

    def __enter__(self) -> SystemFileLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()

    @property
    def path(self) -> Path:
        """Return the guarded lock file path."""

        return self._path

    @property
    def held(self) -> bool:
        """Return whether this instance currently holds the lock."""

        return self._handle is not None

    def acquire(self, *, blocking: bool = True, existing_only: bool = False) -> bool:
        """Acquire the lock, optionally requiring an existing lock file for a liveness probe."""

        if self._handle is not None:
            return True
        if not existing_only:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        handle = self._path.open("r+" if existing_only else "a+", encoding="utf-8")
        try:
            if not self._lock_handle(handle, blocking=blocking):
                handle.close()
                return False
            if self._write_diagnostics_on_acquire:
                self._write_lock_diagnostics(handle)
        except OSError:
            handle.close()
            raise
        self._handle = handle
        return True

    def release(self) -> None:
        """Release the OS-level lock if held."""

        handle = self._handle
        if handle is None:
            return
        try:
            self._unlock_handle(handle)
        finally:
            handle.close()
            self._handle = None

    def _lock_handle(self, handle: TextIO, *, blocking: bool) -> bool:
        if os.name == "nt":
            return self._lock_windows(handle, blocking=blocking)
        return self._lock_posix(handle, blocking=blocking)

    def _unlock_handle(self, handle: TextIO) -> None:
        if os.name == "nt":
            self._unlock_windows(handle)
        else:
            self._unlock_posix(handle)

    @staticmethod
    def _lock_posix(handle: TextIO, *, blocking: bool) -> bool:
        fcntl = _posix_file_lock_module()
        operation = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(handle.fileno(), operation)
        except BlockingIOError:
            return False
        return True

    @staticmethod
    def _unlock_posix(handle: TextIO) -> None:
        fcntl = _posix_file_lock_module()
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _lock_windows(handle: TextIO, *, blocking: bool) -> bool:
        handle.seek(0)
        msvcrt = _windows_file_lock_module()
        if blocking:
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            return True
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    @staticmethod
    def _unlock_windows(handle: TextIO) -> None:
        handle.seek(0)
        msvcrt = _windows_file_lock_module()
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def _write_lock_diagnostics(self, handle: TextIO) -> None:
        payload: JSONScalarObject = (
            self._diagnostics if self._diagnostics is not None else {"pid": os.getpid(), "schema_version": 1}
        )
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _windows_file_lock_module() -> _WindowsFileLockModule:
    return cast(_WindowsFileLockModule, __import__("msvcrt"))


def _posix_file_lock_module() -> _PosixFileLockModule:
    return cast(_PosixFileLockModule, __import__("fcntl"))


__all__ = [
    "SystemFileLock",
]
