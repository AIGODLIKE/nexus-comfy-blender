"""Serialized background file deletion for discarded Web resource caches."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from ....contracts.errors import ignore_exception
from .manifest import unlink_if_present

_RETRY_DELAYS_SECONDS: tuple[float, ...] = (0.05, 0.15, 0.4, 1.0)
_UnlinkFn = Callable[[Path], None]
_SleepFn = Callable[[float], None]


class AsyncResourceFileCleaner:
    """Delete discarded manifest and data files off the Blender main thread."""

    def __init__(
        self,
        *,
        unlink_fn: _UnlinkFn = unlink_if_present,
        sleep_fn: _SleepFn = time.sleep,
        retry_delays: tuple[float, ...] = _RETRY_DELAYS_SECONDS,
    ) -> None:
        self._unlink_fn = unlink_fn
        self._sleep_fn = sleep_fn
        self._retry_delays = retry_delays
        self._queue: queue.Queue[Path] = queue.Queue()
        self._condition = threading.Condition()
        self._pending_count = 0
        self._worker: threading.Thread | None = None

    def enqueue(self, paths: Iterable[Path]) -> int:
        """Schedule paths for ordered background deletion without blocking."""

        batch = tuple(paths)
        if not batch:
            return 0
        with self._condition:
            self._pending_count += len(batch)
            for path in batch:
                self._queue.put(path)
            self._ensure_worker_locked()
        return len(batch)

    def flush(self, *, timeout_seconds: float = 1.0) -> bool:
        """Wait up to ``timeout_seconds`` for queued deletions to finish."""

        deadline = time.monotonic() + max(0.0, timeout_seconds)
        with self._condition:
            while self._pending_count > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._condition.wait(timeout=remaining)
            return True

    def pending_count(self) -> int:
        with self._condition:
            return self._pending_count

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        worker = threading.Thread(
            target=self._run,
            name="nexus-web-resource-cleanup",
            daemon=True,
        )
        self._worker = worker
        worker.start()

    def _run(self) -> None:
        while True:
            path = self._queue.get()
            try:
                self._unlink_with_retry(path)
            finally:
                self._queue.task_done()
                with self._condition:
                    self._pending_count = max(0, self._pending_count - 1)
                    if self._pending_count == 0:
                        self._condition.notify_all()

    def _unlink_with_retry(self, path: Path) -> None:
        attempts = len(self._retry_delays) + 1
        for attempt in range(attempts):
            try:
                self._unlink_fn(path)
                return
            except OSError as exc:
                if attempt + 1 < attempts:
                    delay = self._retry_delays[attempt]
                    if delay > 0.0:
                        self._sleep_fn(delay)
                    continue
                ignore_exception(
                    "WebResourceAsyncCleanup",
                    exc,
                    "failed to delete discarded Web resource cache file in background",
                    throttle_key=f"WebResourceAsyncCleanup:unlink:{path.suffix}",
                )
                return


_PROCESS_CLEANER = AsyncResourceFileCleaner()


def enqueue_resource_file_deletions(paths: Iterable[Path]) -> int:
    """Queue discarded Web resource cache files for background deletion."""

    return _PROCESS_CLEANER.enqueue(paths)


def flush_async_resource_cleanup(*, timeout_seconds: float = 1.0) -> bool:
    """Wait bounded time for the process-wide background deleter to drain."""

    return _PROCESS_CLEANER.flush(timeout_seconds=timeout_seconds)


__all__ = [
    "AsyncResourceFileCleaner",
    "enqueue_resource_file_deletions",
    "flush_async_resource_cleanup",
]
