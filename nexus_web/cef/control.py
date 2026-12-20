"""Control channel for the local CEF helper."""

from __future__ import annotations

import errno
import os
import select
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from ..contracts.platform import is_macos, is_windows
from ..identity.paths import WebHelperDataPaths
from .windows_lifecycle import (
    cancel_synchronous_io_for_thread,
    close_windows_handle,
    signal_control_wakeup_event,
    write_windows_pipe,
)

_CONTROL_WRITE_TIMEOUT_SECONDS = 2.0
_WINDOWS_CONTROL_QUEUE_MAX_ITEMS = 4096
_WINDOWS_CONTROL_QUEUE_MAX_BYTES = 1024 * 1024
_WINDOWS_CONTROL_THREAD_JOIN_TIMEOUT_SECONDS = 1.0
_WINDOWS_CONTROL_CANCEL_INTERVAL_SECONDS = 0.05

_Fpathconf = Callable[[int, int | str], int]
_Mkfifo = Callable[[Path, int], None]
_CONTROL_TRANSPORT_LOCK = threading.RLock()
_CONTROL_WRITERS: dict[Path, ControlPipeWriter] = {}
_STOPPING_WINDOWS_WRITERS_LOCK = threading.Lock()
_STOPPING_WINDOWS_WRITERS: dict[threading.Thread, ControlPipeWriter] = {}


def _empty_payload_queue() -> deque[tuple[bytes, bool, int | None]]:
    return deque()


@dataclass(frozen=True, slots=True)
class MacOSControlTransportSnapshot:
    """Low-cost host-side diagnostics for one macOS control FIFO."""

    generation: int
    attempted_writes: int
    successful_writes: int
    failed_writes: int
    reliable_failures: int
    dropped_coalescible_writes: int
    last_attempted_sequence: int | None
    last_attempted_kind: str | None
    last_successful_sequence: int | None
    last_error_errno: int | None
    last_error: str | None


@dataclass(slots=True)
class _MacOSControlTransportState:
    generation: int = 0
    attempted_writes: int = 0
    successful_writes: int = 0
    failed_writes: int = 0
    reliable_failures: int = 0
    dropped_coalescible_writes: int = 0
    last_attempted_sequence: int | None = None
    last_attempted_kind: str | None = None
    last_successful_sequence: int | None = None
    last_error_errno: int | None = None
    last_error: str | None = None

    def snapshot(self) -> MacOSControlTransportSnapshot:
        return MacOSControlTransportSnapshot(
            generation=self.generation,
            attempted_writes=self.attempted_writes,
            successful_writes=self.successful_writes,
            failed_writes=self.failed_writes,
            reliable_failures=self.reliable_failures,
            dropped_coalescible_writes=self.dropped_coalescible_writes,
            last_attempted_sequence=self.last_attempted_sequence,
            last_attempted_kind=self.last_attempted_kind,
            last_successful_sequence=self.last_successful_sequence,
            last_error_errno=self.last_error_errno,
            last_error=self.last_error,
        )


_MACOS_CONTROL_TRANSPORT_STATES: dict[Path, _MacOSControlTransportState] = {}


def helper_control_fifo(helper_paths: WebHelperDataPaths) -> Path:
    """Return the helper control path used for local lifecycle commands."""

    if is_macos():
        return helper_paths.control_dir / "helper-control.fifo"
    if is_windows():
        return helper_paths.control_dir / "helper-control.txt"
    raise OSError(errno.ENOSYS, "Nexus UI Web supports helper control only on macOS and Windows")


def reset_helper_control_fifo(helper_paths: WebHelperDataPaths) -> Path:
    """Create a fresh control endpoint for the next helper process."""

    path = helper_control_fifo(helper_paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_macos():
        close_helper_control_writer(helper_paths)
        with _CONTROL_TRANSPORT_LOCK:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            _macos_mkfifo(path, 0o600)
            previous = _MACOS_CONTROL_TRANSPORT_STATES.get(path)
            generation = 1 if previous is None else previous.generation + 1
            _MACOS_CONTROL_TRANSPORT_STATES[path] = _MacOSControlTransportState(generation=generation)
        return path
    close_helper_control_writer(helper_paths)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    return path


def open_helper_control_anchor(helper_paths: WebHelperDataPaths) -> int | None:
    """Keep the control endpoint live until the helper owns its read side.

    Opening a FIFO with O_RDWR holds both ends open so subsequent O_WRONLY
    opens (from the writer) don't get ENXIO before the helper has attached its
    read end. the fd is closed once the helper is confirmed alive.
    """

    if not is_macos():
        return None
    return os.open(
        helper_control_fifo(helper_paths),
        os.O_RDWR | _macos_o_nonblock() | _macos_o_cloexec(),
    )


def close_helper_control_anchor(fd: int | None) -> None:
    """Close a previously opened FIFO anchor."""

    if fd is None:
        return
    os.close(fd)


def _write_macos_control_payload(fd: int, path: Path, payload: bytes, *, coalescible: bool) -> None:
    pipe_buf = _macos_pipe_buf(fd)
    if coalescible and len(payload) > pipe_buf:
        raise OSError(errno.EOVERFLOW, f"pointer command exceeds PIPE_BUF for {path}")
    deadline = time.monotonic() + _CONTROL_WRITE_TIMEOUT_SECONDS
    offset = 0
    while offset < len(payload):
        if time.monotonic() >= deadline:
            raise OSError(errno.ETIMEDOUT, f"incomplete helper control write to {path}")
        try:
            written = os.write(fd, memoryview(payload)[offset:])
        except BlockingIOError as exc:
            if coalescible:
                raise OSError(errno.EAGAIN, f"helper control FIFO is busy for {path}") from exc
            _wait_until_macos_fifo_writable(fd, path, deadline)
            continue
        except InterruptedError:
            continue
        if written <= 0:
            if coalescible:
                raise OSError(errno.EAGAIN, f"helper control FIFO is busy for {path}")
            _wait_until_macos_fifo_writable(fd, path, deadline)
            continue
        offset += written


def _macos_pipe_buf(fd: int) -> int:
    try:
        value = _macos_fpathconf(fd, "PC_PIPE_BUF")
    except (OSError, ValueError):
        return 512
    return max(512, int(value))


def _wait_until_macos_fifo_writable(fd: int, path: Path, deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        raise OSError(errno.EAGAIN, f"incomplete helper control write to {path}")
    try:
        _, writable, _ = select.select((), (fd,), (), remaining)
    except InterruptedError:
        return
    if not writable and time.monotonic() >= deadline:
        raise OSError(errno.EAGAIN, f"incomplete helper control write to {path}")


@dataclass(slots=True)
class ControlPipeWriter:
    """Bounded serialized writer for one process-owned control pipe or FIFO."""

    path: Path
    handle: int = 0
    _fifo_fd: int | None = field(default=None, init=False, repr=False)
    _macos_state: _MacOSControlTransportState | None = field(default=None, init=False, repr=False)
    _queue: deque[tuple[bytes, bool, int | None]] = field(default_factory=_empty_payload_queue, init=False, repr=False)
    _queued_bytes: int = field(default=0, init=False, repr=False)
    _inflight: bytes = field(default=b"", init=False, repr=False)
    _progress_at: float = field(default=0.0, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)
    _write_error: OSError | None = field(default=None, init=False, repr=False)
    _condition: threading.Condition = field(default_factory=threading.Condition, init=False, repr=False)
    _thread: threading.Thread = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.handle <= 0 and not is_macos():
            raise OSError(errno.ENOTCONN, f"invalid Windows helper control pipe for {self.path}")
        if is_macos():
            self._macos_state = _macos_control_transport_state(self.path)
            self._fifo_fd = os.open(self.path, os.O_WRONLY | _macos_o_nonblock() | _macos_o_cloexec())
        self._thread = threading.Thread(
            target=self._write_loop,
            name="NexusWebControlWriter",
            daemon=True,
        )
        try:
            self._thread.start()
        except RuntimeError:
            if self._fifo_fd is not None:
                os.close(self._fifo_fd)
                self._fifo_fd = None
            raise

    def write_line(
        self,
        line: str,
        *,
        coalescible: bool | None = None,
        wakeup_event_handle: int | None = None,
    ) -> None:
        payload = line.encode("utf-8")
        if not payload:
            raise OSError(errno.EINVAL, "Empty helper control write")
        # Transient backpressure does not make a lifecycle acknowledgement
        # replaceable. Only pointer moves may replace another queued move.
        allow_coalescing = _is_pointer_move_payload(payload) and coalescible is not False
        with self._condition:
            if self._write_error is not None:
                raise self._write_error
            if self._closed:
                raise OSError(errno.EPIPE, f"Helper control pipe is closed for {self.path}")
            if not self._enqueue_payload(
                payload,
                coalescible=allow_coalescing,
                wakeup_event_handle=wakeup_event_handle,
            ):
                raise OSError(errno.EAGAIN, f"Helper control pipe queue is full for {self.path}")
            self._condition.notify()

    def close(self) -> None:
        with self._condition:
            self._stop_locked()
            if self.handle <= 0:
                return
            with _STOPPING_WINDOWS_WRITERS_LOCK:
                _STOPPING_WINDOWS_WRITERS[self._thread] = self
        deadline = time.monotonic() + _WINDOWS_CONTROL_THREAD_JOIN_TIMEOUT_SECONDS
        while self._thread.is_alive():
            self.cancel_stopping_write()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._thread.join(timeout=min(remaining, _WINDOWS_CONTROL_CANCEL_INTERVAL_SECONDS))

    def _stop_locked(self) -> None:
        self._closed = True
        self._queue.clear()
        self._queued_bytes = 0
        self._condition.notify_all()

    def cancel_stopping_write(self) -> None:
        with self._condition:
            if self._closed and self._inflight and self.handle > 0:
                # Keep the worker from exiting and releasing its thread ID
                # until the cancellation request has targeted it.
                cancel_synchronous_io_for_thread(self._thread.native_id)

    def failure_message(self) -> str | None:
        timed_out = False
        with self._condition:
            if self._inflight and self._write_error is None and time.monotonic() - self._progress_at >= 5:
                self._write_error = OSError(
                    errno.ETIMEDOUT, "Helper control pipe made no write progress for five seconds"
                )
                self._stop_locked()
                timed_out = True
            message = None if self._write_error is None else str(self._write_error)
        if timed_out:
            self.cancel_stopping_write()
        return message

    def _enqueue_payload(
        self,
        payload: bytes,
        *,
        coalescible: bool,
        wakeup_event_handle: int | None = None,
    ) -> bool:
        if coalescible and self._replace_tail_pointer_move(payload, wakeup_event_handle=wakeup_event_handle):
            return True
        if self._has_capacity_for(payload):
            self._queue.append((payload, coalescible, wakeup_event_handle))
            self._queued_bytes += len(payload)
            return True
        return False

    def _replace_tail_pointer_move(
        self,
        payload: bytes,
        *,
        wakeup_event_handle: int | None = None,
    ) -> bool:
        if not self._queue or not self._queue[-1][1]:
            return False
        old_payload = self._queue[-1][0]
        if old_payload.split(None, 4)[2] != payload.split(None, 4)[2]:
            return False
        if not self._has_capacity_for(payload, replacing=old_payload):
            return False
        effective_handle = self._queue[-1][2] if wakeup_event_handle is None else wakeup_event_handle
        self._queue[-1] = (payload, True, effective_handle)
        self._queued_bytes += len(payload) - len(old_payload)
        return True

    def _has_capacity_for(self, payload: bytes, *, replacing: bytes | None = None) -> bool:
        queued = [item[0] for item in self._queue]
        if replacing is not None:
            queued.pop()
        if self._inflight:
            queued.append(self._inflight)
        total = (
            self._queued_bytes + len(self._inflight) + len(payload) - (len(replacing) if replacing is not None else 0)
        )
        if len(queued) >= _WINDOWS_CONTROL_QUEUE_MAX_ITEMS or total > _WINDOWS_CONTROL_QUEUE_MAX_BYTES:
            return False
        if _recovery_payload(payload):
            return True
        if len(queued) >= _WINDOWS_CONTROL_QUEUE_MAX_ITEMS - 64:
            return False
        if _bootstrap_payload(payload) or any(_bootstrap_payload(item) for item in queued):
            return _bootstrap_capacity(payload, queued, total)
        return _ordinary_capacity((*queued, payload))

    def _record_write_progress(self) -> None:
        with self._condition:
            if self._write_error is not None:
                raise self._write_error
            if self._closed:
                raise OSError(errno.ECANCELED, "Helper control pipe write was stopped")
            self._progress_at = time.monotonic()

    def _write_loop(self) -> None:
        try:
            self._drain_queue()
        finally:
            with self._condition:
                if self._fifo_fd is not None:
                    os.close(self._fifo_fd)
                    self._fifo_fd = None
                if self.handle > 0:
                    close_windows_handle(self.handle)
                    self.handle = 0
                    with _STOPPING_WINDOWS_WRITERS_LOCK:
                        _STOPPING_WINDOWS_WRITERS.pop(self._thread, None)

    def _drain_queue(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()
                if self._closed:
                    return
                payload, coalescible, wakeup_event_handle = self._queue.popleft()
                self._queued_bytes -= len(payload)
                self._inflight, self._progress_at = payload, time.monotonic()
            try:
                if self._fifo_fd is not None and self._macos_state is not None:
                    _write_macos_recorded(
                        self.path, payload, coalescible=coalescible, fd=self._fifo_fd, state=self._macos_state
                    )
                else:
                    write_windows_pipe(self.handle, payload, progress=self._record_write_progress)
                    with self._condition:
                        closed = self._closed
                    if not closed:
                        signal_control_wakeup_event(wakeup_event_handle)
            except OSError as exc:
                if coalescible and exc.errno in {errno.EAGAIN, errno.EWOULDBLOCK}:
                    continue
                with self._condition:
                    if not self._closed:
                        self._write_error = exc
                        self._stop_locked()
                return
            finally:
                with self._condition:
                    self._inflight = b""


def _ordinary_capacity(payloads: tuple[bytes, ...]) -> bool:
    targets: dict[bytes, int] = {}
    for item in payloads:
        if _recovery_payload(item):
            continue
        parts = item.split(None, 4)
        target = parts[2] if len(parts) >= 4 else b"-"
        targets[target] = targets.get(target, 0) + len(item)
    return (
        len(targets) <= 13
        and max(targets.values(), default=0) <= 128 * 1024
        and 13 * 64 * 1024 + sum(max(0, size - 64 * 1024) for size in targets.values()) <= 960 * 1024
    )


def _bootstrap_payload(payload: bytes) -> bool:
    parts = payload.split(None, 4)
    return len(parts) >= 4 and parts[2:4] == [b"-", b"prepare_preload"]


def _bootstrap_capacity(payload: bytes, queued: list[bytes], total: int) -> bool:
    # Preparation precedes page admission and has its own existing 768 KiB
    # wire limit. Keep one preparation, still charged to the process pool.
    return (
        _bootstrap_payload(payload)
        and len(payload) <= 768 * 1024
        and total <= 960 * 1024
        and all(_recovery_payload(item) for item in queued)
    )


def _recovery_payload(payload: bytes) -> bool:
    parts = payload.split(None, 4)
    return len(parts) >= 4 and parts[3] in {
        b"upstream_consumed",
        b"ack_page_fault",
        b"close_surface",
        b"quit",
        b"reset_surfaces",
    }


def register_windows_control_pipe_writer(helper_paths: WebHelperDataPaths, write_handle: int) -> None:
    """Take ownership of the Windows pipe write handle, including on startup failure."""

    try:
        if not is_windows():
            return
        path = helper_control_fifo(helper_paths)
        with _CONTROL_TRANSPORT_LOCK:
            writer = _CONTROL_WRITERS.pop(path, None)
            if writer is not None:
                writer.close()
            _remove_stale_windows_control_file(path)
            new_writer = ControlPipeWriter(path=path, handle=write_handle)
            write_handle = 0
            _CONTROL_WRITERS[path] = new_writer
    finally:
        if write_handle > 0:
            close_windows_handle(write_handle)


def write_helper_control_line(
    helper_paths: WebHelperDataPaths,
    line: str,
    *,
    coalescible: bool | None = None,
    wakeup_event_handle: int | None = None,
) -> None:
    """Write one complete newline-terminated command to the helper control channel."""

    path = helper_control_fifo(helper_paths)
    if not (is_macos() or is_windows()):
        raise OSError(errno.ENOSYS, "Nexus UI Web supports helper control only on macOS and Windows")
    with _CONTROL_TRANSPORT_LOCK:
        writer = _CONTROL_WRITERS.get(path)
        if writer is None and is_macos():
            writer = ControlPipeWriter(path=path)
            _CONTROL_WRITERS[path] = writer
    if writer is None:
        raise OSError(errno.ENOTCONN, f"Helper control pipe is not registered for {path}")
    writer.write_line(line, coalescible=coalescible, wakeup_event_handle=wakeup_event_handle)


def _write_macos_recorded(
    path: Path, payload: bytes, *, coalescible: bool, fd: int, state: _MacOSControlTransportState
) -> None:
    sequence, kind = _control_line_identity(payload.decode("utf-8"))
    with _CONTROL_TRANSPORT_LOCK:
        state.attempted_writes += 1
        state.last_attempted_sequence = sequence
        state.last_attempted_kind = kind
    try:
        _write_macos_control_payload(fd, path, payload, coalescible=coalescible)
    except OSError as exc:
        with _CONTROL_TRANSPORT_LOCK:
            _record_macos_control_failure(state, exc, coalescible=coalescible)
        raise
    with _CONTROL_TRANSPORT_LOCK:
        state.successful_writes += 1
        state.last_successful_sequence = sequence


def macos_control_transport_snapshot(helper_paths: WebHelperDataPaths) -> MacOSControlTransportSnapshot:
    """Return the current in-memory macOS FIFO transport diagnostics."""

    if not is_macos():
        raise OSError(errno.ENOSYS, "macOS control transport diagnostics are unavailable on this platform")
    path = helper_control_fifo(helper_paths)
    with _CONTROL_TRANSPORT_LOCK:
        return _macos_control_transport_state(path).snapshot()


def _macos_control_transport_state(path: Path) -> _MacOSControlTransportState:
    state = _MACOS_CONTROL_TRANSPORT_STATES.get(path)
    if state is None:
        state = _MacOSControlTransportState()
        _MACOS_CONTROL_TRANSPORT_STATES[path] = state
    return state


def _record_macos_control_failure(
    state: _MacOSControlTransportState,
    error: OSError,
    *,
    coalescible: bool,
) -> None:
    state.failed_writes += 1
    state.last_error_errno = error.errno
    state.last_error = str(error)
    if coalescible:
        if error.errno in {errno.EAGAIN, errno.EWOULDBLOCK}:
            state.dropped_coalescible_writes += 1
        return
    state.reliable_failures += 1


def _control_line_identity(line: str) -> tuple[int | None, str | None]:
    parts = line.split(" ", 4)
    if len(parts) < 4 or parts[0] != "v2":
        return None, None
    try:
        sequence = int(parts[1])
    except ValueError:
        sequence = None
    return sequence, parts[3] or None


def helper_control_write_error(helper_paths: WebHelperDataPaths) -> str | None:
    """Read a background failure even when no later command is submitted."""
    path = helper_control_fifo(helper_paths)
    _cancel_stopping_windows_writers(path)
    with _CONTROL_TRANSPORT_LOCK:
        writer = _CONTROL_WRITERS.get(path)
        return None if writer is None else writer.failure_message()


def close_helper_control_writer(helper_paths: WebHelperDataPaths) -> None:
    """Close the process-owned control writer, if present."""

    if not (is_macos() or is_windows()):
        raise OSError(errno.ENOSYS, "Nexus UI Web supports helper control only on macOS and Windows")
    path = helper_control_fifo(helper_paths)
    _cancel_stopping_windows_writers(path)
    with _CONTROL_TRANSPORT_LOCK:
        writer = _CONTROL_WRITERS.pop(path, None)
        if writer is not None:
            writer.close()


def _cancel_stopping_windows_writers(path: Path) -> None:
    if not is_windows():
        return
    # A replaced writer stays here until its worker releases the old pipe.
    with _STOPPING_WINDOWS_WRITERS_LOCK:
        writers = tuple(writer for writer in _STOPPING_WINDOWS_WRITERS.values() if writer.path == path)
    for writer in writers:
        writer.cancel_stopping_write()


def _macos_mkfifo(path: Path, mode: int) -> None:
    mkfifo = getattr(os, "mkfifo", None)
    if not callable(mkfifo):
        raise OSError(errno.ENOSYS, "macOS FIFO is unavailable on this platform")
    cast(_Mkfifo, mkfifo)(path, mode)


def _macos_fpathconf(fd: int, name: int | str) -> int:
    fpathconf = getattr(os, "fpathconf", None)
    if not callable(fpathconf):
        raise OSError(errno.ENOSYS, "macOS FIFO path configuration is unavailable on this platform")
    return cast(_Fpathconf, fpathconf)(fd, name)


def _macos_o_nonblock() -> int:
    flag = getattr(os, "O_NONBLOCK", None)
    if not isinstance(flag, int):
        raise OSError(errno.ENOSYS, "macOS non-blocking open flag is unavailable on this platform")
    return flag


def _macos_o_cloexec() -> int:
    flag = getattr(os, "O_CLOEXEC", None)
    if not isinstance(flag, int):
        raise OSError(errno.ENOSYS, "macOS close-on-exec open flag is unavailable on this platform")
    return flag


def _remove_stale_windows_control_file(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _is_pointer_move_payload(payload: bytes) -> bool:
    try:
        parts = payload.decode("utf-8").strip().split()
    except UnicodeDecodeError:
        return False
    return len(parts) >= 4 and parts[0] == "v2" and parts[3] == "move"


__all__ = [
    "MacOSControlTransportSnapshot",
    "ControlPipeWriter",
    "close_helper_control_anchor",
    "close_helper_control_writer",
    "helper_control_fifo",
    "helper_control_write_error",
    "macos_control_transport_snapshot",
    "open_helper_control_anchor",
    "register_windows_control_pipe_writer",
    "reset_helper_control_fifo",
    "write_helper_control_line",
]
