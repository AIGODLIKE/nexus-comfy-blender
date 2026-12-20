"""Shared-memory upstream channel between the CEF helper and Python host."""

from __future__ import annotations

import ctypes
import mmap
import os
import secrets
import struct
import time
from dataclasses import dataclass
from typing import Final, Protocol, cast

from ...cef.windows_lifecycle import close_windows_handle
from ...contracts.thread_affinity import assert_main_thread
from ..input.cursor import CURSOR_EVENT_HEADER_BYTES, CURSOR_EVENT_MAX_DIMENSION
from ..webui.helper_event import MAX_WEBUI_EVENT_PAYLOAD_BYTES
from .page_faults import PAGE_FAULT_AREA_SIZE, PageFault, decode_page_fault
from .upstream_native import ConsumedCorruptUpstreamSlot, NativeUpstreamReader
from .upstream_pending import UpstreamChannelError

UPSTREAM_MAGIC: Final = b"NXUP"
UPSTREAM_VERSION: Final = 2
UPSTREAM_DEFAULT_SLOT_COUNT: Final = 128
_CURSOR_EVENT_MAX_PAYLOAD_BYTES: Final = (
    CURSOR_EVENT_HEADER_BYTES + CURSOR_EVENT_MAX_DIMENSION * CURSOR_EVENT_MAX_DIMENSION * 4
)
UPSTREAM_DEFAULT_PAYLOAD_CAPACITY: Final = max(
    MAX_WEBUI_EVENT_PAYLOAD_BYTES,
    _CURSOR_EVENT_MAX_PAYLOAD_BYTES,
)
UPSTREAM_HEADER_SIZE: Final = 128
UPSTREAM_SLOT_HEADER_SIZE: Final = 128
UPSTREAM_MAX_SURFACE_ID_BYTES: Final = 64
UPSTREAM_MAX_KIND_BYTES: Final = 32

# INTENTIONAL_KEEP: These selected offsets mirror the helper's native shared-
# memory layout; some remain documentation-only for cross-language review.
_HEADER_VERSION_OFFSET: Final = 4
_HEADER_SLOT_COUNT_OFFSET: Final = 8
_HEADER_PAYLOAD_CAPACITY_OFFSET: Final = 12
_HEADER_SLOT_STRIDE_OFFSET: Final = 16
_HEADER_EPOCH_OFFSET: Final = 24
_HEADER_HEAD_SEQUENCE_OFFSET: Final = 32
_HEADER_TAIL_SEQUENCE_OFFSET: Final = 40
_HEADER_COALESCED_LOSSY_OFFSET: Final = 80
_HEADER_CORRUPTED_OFFSET: Final = 88

_SLOT_STATE_OFFSET: Final = 0
_SLOT_CHANNEL_OFFSET: Final = 1
_SLOT_KIND_LEN_OFFSET: Final = 2
_SLOT_SURFACE_LEN_OFFSET: Final = 3
_SLOT_SEQUENCE_OFFSET: Final = 8
_SLOT_PAYLOAD_LEN_OFFSET: Final = 16
_SLOT_SURFACE_OFFSET: Final = 24
_SLOT_KIND_OFFSET: Final = 88
_SLOT_PAYLOAD_OFFSET: Final = UPSTREAM_SLOT_HEADER_SIZE

UPSTREAM_STATE_EMPTY: Final = 0
UPSTREAM_STATE_WRITING: Final = 1
UPSTREAM_STATE_READY: Final = 2
UPSTREAM_STATE_CONSUMED: Final = 3

UPSTREAM_CHANNEL_WEBUI: Final = 1
UPSTREAM_CHANNEL_BRIDGE: Final = 2

_HEADER_PREFIX_STRUCT: Final = struct.Struct("<4sHHIIII")
_UINT64: Final = struct.Struct("<Q")
_UINT32: Final = struct.Struct("<I")


class _PosixShmModule(Protocol):
    """Typed view of the stdlib ``_posixshmem`` extension module."""

    def shm_open(self, path: str, flags: int, mode: int) -> int: ...

    def shm_unlink(self, path: str) -> None: ...


class _UpstreamMemory(Protocol):
    @property
    def transfer_fd(self) -> int | None: ...

    @property
    def transfer_handle(self) -> int | None: ...

    def read(self, offset: int, size: int) -> bytes: ...

    def write(self, offset: int, data: bytes) -> None: ...

    def read_u8(self, offset: int) -> int: ...

    def write_u8(self, offset: int, value: int) -> None: ...

    def base_address(self) -> int: ...

    def release_transfer_handle(self) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class UpstreamRawEvent:
    """One event copied out of the helper upstream ring."""

    sequence: int
    logical_channel: int
    surface_id: str
    kind: str
    payload: bytes


class HostUpstreamChannel:
    """Host-owned upstream shared memory mapping and reader cursor."""

    __slots__ = (
        "_closed",
        "_cursor",
        "_memory",
        "_native_reader",
        "_payload_capacity",
        "_slot_count",
        "_slot_stride",
        "epoch",
    )

    def __init__(
        self,
        *,
        memory: _UpstreamMemory,
        slot_count: int,
        payload_capacity: int,
        epoch: int,
    ) -> None:
        if slot_count <= 0:
            raise ValueError("upstream slot_count must be positive")
        if payload_capacity <= 0:
            raise ValueError("upstream payload_capacity must be positive")
        self._memory = memory
        self._slot_count = slot_count
        self._payload_capacity = payload_capacity
        self._slot_stride = UPSTREAM_SLOT_HEADER_SIZE + payload_capacity
        self._native_reader = NativeUpstreamReader.load(payload_capacity=payload_capacity)
        self._cursor = 1
        self._closed = False
        self.epoch = epoch
        self._initialize_header()

    @property
    def transfer_fd(self) -> int | None:
        return self._memory.transfer_fd

    @property
    def transfer_handle(self) -> int | None:
        return self._memory.transfer_handle

    @property
    def slot_count(self) -> int:
        return self._slot_count

    @property
    def payload_capacity(self) -> int:
        return self._payload_capacity

    @property
    def size(self) -> int:
        return ((UPSTREAM_HEADER_SIZE + self._slot_count * self._slot_stride + 7) & ~7) + PAGE_FAULT_AREA_SIZE

    @property
    def published_sequence(self) -> int:
        if self._closed or not self._valid_header():
            raise UpstreamChannelError("Cannot bind an invalid upstream channel.")
        head = self._read_u64(_HEADER_HEAD_SEQUENCE_OFFSET)
        if head > self._cursor + self._slot_count - 1 or head + 1 < self._cursor - 1:
            raise UpstreamChannelError("Invalid upstream publication boundary.")
        return head

    def drain(self, *, max_events: int = UPSTREAM_DEFAULT_SLOT_COUNT) -> tuple[UpstreamRawEvent, ...]:
        """Copy ready events from the ring in sequence order."""
        assert_main_thread("HostUpstreamChannel", "drain")

        if self._closed:
            return ()
        if not self._valid_header():
            raise UpstreamChannelError("Invalid upstream shared-memory header.")
        drained: list[UpstreamRawEvent] = []
        for _ in range(max(0, max_events)):
            slot_offset = self._slot_offset(self._cursor)
            sequence = self._cursor
            try:
                event = self._copy_ready_event(slot_offset, sequence)
            except ConsumedCorruptUpstreamSlot:
                self._increment_corrupted()
                self._write_u64(_HEADER_TAIL_SEQUENCE_OFFSET, sequence)
                self._cursor = sequence + 1
                raise UpstreamChannelError("A corrupt upstream slot was consumed.") from None
            if event is None:
                if (
                    self._read_u64(_HEADER_HEAD_SEQUENCE_OFFSET) >= sequence
                    and self._memory.read_u8(slot_offset) == UPSTREAM_STATE_READY
                    and self._read_u64(slot_offset + _SLOT_SEQUENCE_OFFSET) != sequence
                ):
                    raise UpstreamChannelError("Invalid published upstream sequence.")
                break
            self._write_u64(_HEADER_TAIL_SEQUENCE_OFFSET, sequence)
            self._cursor = sequence + 1
            drained.append(event)
        return tuple(drained)

    def read_page_faults(self) -> tuple[PageFault, ...]:
        """Snapshot retained terminal records without acknowledging consumption."""
        assert_main_thread("HostUpstreamChannel", "read_page_faults")
        if self._closed or not self._valid_header():
            return ()
        records = self._native_reader.copy_page_faults(
            memory=self._memory, table_offset=self.size - PAGE_FAULT_AREA_SIZE
        )
        return tuple(decode_page_fault(data, epoch=self.epoch) for data in records)

    def release_transfer_handle(self) -> None:
        self._memory.release_transfer_handle()

    def close(self) -> None:
        assert_main_thread("HostUpstreamChannel", "close")
        if self._closed:
            return
        self._closed = True
        self._memory.close()

    def _initialize_header(self) -> None:
        self._memory.write(0, b"\x00" * self.size)
        self._memory.write(
            0,
            _HEADER_PREFIX_STRUCT.pack(
                UPSTREAM_MAGIC,
                UPSTREAM_VERSION,
                UPSTREAM_HEADER_SIZE,
                self._slot_count,
                self._payload_capacity,
                self._slot_stride,
                0,
            ),
        )
        self._write_u64(_HEADER_EPOCH_OFFSET, self.epoch)

    def _valid_header(self) -> bool:
        header = self._memory.read(0, _HEADER_PREFIX_STRUCT.size)
        try:
            (
                magic,
                version,
                header_size,
                slot_count,
                payload_capacity,
                slot_stride,
                _flags,
            ) = _HEADER_PREFIX_STRUCT.unpack(header)
        except struct.error:
            return False
        epoch = self._read_u64(_HEADER_EPOCH_OFFSET)
        return (
            magic == UPSTREAM_MAGIC
            and version == UPSTREAM_VERSION
            and header_size == UPSTREAM_HEADER_SIZE
            and slot_count == self._slot_count
            and payload_capacity == self._payload_capacity
            and slot_stride == self._slot_stride
            and epoch == self.epoch
        )

    def _copy_ready_event(self, slot_offset: int, sequence: int) -> UpstreamRawEvent | None:
        copied = self._native_reader.copy_ready_event(
            memory=self._memory,
            slot_offset=slot_offset,
            expected_sequence=sequence,
        )
        if copied is None:
            return None
        try:
            surface_id = copied.surface_id.decode("utf-8")
            kind = copied.kind.decode("utf-8")
        except UnicodeDecodeError:
            raise ConsumedCorruptUpstreamSlot from None
        return UpstreamRawEvent(
            sequence=sequence,
            logical_channel=copied.logical_channel,
            surface_id=surface_id,
            kind=kind,
            payload=copied.payload,
        )

    def _slot_offset(self, sequence: int) -> int:
        return UPSTREAM_HEADER_SIZE + (sequence % self._slot_count) * self._slot_stride

    def _read_u32(self, offset: int) -> int:
        return cast(int, _UINT32.unpack(self._memory.read(offset, _UINT32.size))[0])

    def _read_u64(self, offset: int) -> int:
        return cast(int, _UINT64.unpack(self._memory.read(offset, _UINT64.size))[0])

    def _write_u64(self, offset: int, value: int) -> None:
        self._memory.write(offset, _UINT64.pack(value))

    def _increment_corrupted(self) -> None:
        current = self._read_u64(_HEADER_CORRUPTED_OFFSET)
        self._write_u64(_HEADER_CORRUPTED_OFFSET, current + 1)


def _create_posix_shm_fd(size: int) -> int:
    """Create an anonymous POSIX shared-memory fd for the upstream ring.

    A disk-backed temp-file mapping is not equivalent because dirty pages can
    be written back by the kernel. POSIX shm objects are memory-backed; the
    name is unlinked immediately after open, so only the inherited fd travels
    to the helper.
    """

    import _posixshmem

    shm = cast(_PosixShmModule, _posixshmem)
    name = f"/nxup{secrets.token_hex(12)}"
    fd = shm.shm_open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    try:
        shm.shm_unlink(name)
        os.ftruncate(fd, size)
        os.set_inheritable(fd, True)
    except OSError:
        os.close(fd)
        raise
    return fd


class _PosixUpstreamMemory:
    __slots__ = ("_fd", "_mmap", "_transfer_fd")

    def __init__(self, *, size: int) -> None:
        fd = _create_posix_shm_fd(size)
        self._fd: int | None = fd
        self._transfer_fd: int | None = fd
        try:
            self._mmap = mmap.mmap(fd, size)
        except (OSError, ValueError):
            os.close(fd)
            raise

    @property
    def transfer_fd(self) -> int | None:
        return self._transfer_fd

    @property
    def transfer_handle(self) -> int | None:
        return None

    def read(self, offset: int, size: int) -> bytes:
        self._mmap.seek(offset)
        return self._mmap.read(size)

    def write(self, offset: int, data: bytes) -> None:
        self._mmap.seek(offset)
        self._mmap.write(data)

    def read_u8(self, offset: int) -> int:
        return self._mmap[offset]

    def write_u8(self, offset: int, value: int) -> None:
        self._mmap[offset] = value & 0xFF

    def base_address(self) -> int:
        return ctypes.addressof(ctypes.c_char.from_buffer(self._mmap))

    def release_transfer_handle(self) -> None:
        fd = self._transfer_fd
        self._transfer_fd = None
        if fd is None:
            return
        self._fd = None
        try:
            os.close(fd)
        except OSError:
            return

    def close(self) -> None:
        try:
            self._mmap.close()
        except BufferError:
            pass
        fd = self._fd
        self._fd = None
        self._transfer_fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                return


class _WindowsUpstreamMemory:
    __slots__ = ("_handle", "_view")

    def __init__(self, *, size: int) -> None:
        kernel32 = _kernel32()
        handle = kernel32.CreateFileMappingW(
            ctypes.c_void_p(-1),
            None,
            ctypes.c_ulong(0x04),
            ctypes.c_ulong(0),
            ctypes.c_ulong(size),
            None,
        )
        handle_int = int(handle or 0)
        if handle_int <= 0:
            raise OSError("CreateFileMappingW failed for upstream channel")
        view = kernel32.MapViewOfFile(
            ctypes.c_void_p(handle_int),
            ctypes.c_ulong(0x0002 | 0x0004),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
            ctypes.c_size_t(size),
        )
        view_int = int(view or 0)
        if view_int <= 0:
            close_windows_handle(handle_int)
            raise OSError("MapViewOfFile failed for upstream channel")
        self._handle: int | None = handle_int
        self._view: int | None = view_int

    @property
    def transfer_fd(self) -> int | None:
        return None

    @property
    def transfer_handle(self) -> int | None:
        return self._handle

    def read(self, offset: int, size: int) -> bytes:
        view = self._require_view()
        return ctypes.string_at(view + offset, size)

    def write(self, offset: int, data: bytes) -> None:
        view = self._require_view()
        ctypes.memmove(view + offset, data, len(data))

    def read_u8(self, offset: int) -> int:
        return self.read(offset, 1)[0]

    def write_u8(self, offset: int, value: int) -> None:
        self.write(offset, bytes((value & 0xFF,)))

    def base_address(self) -> int:
        return self._require_view()

    def release_transfer_handle(self) -> None:
        # The host keeps the mapping handle until close; it is also in the
        # child's explicit inherited handle list during launch.
        return

    def close(self) -> None:
        view = self._view
        self._view = None
        if view is not None:
            _kernel32().UnmapViewOfFile(ctypes.c_void_p(view))
        handle = self._handle
        self._handle = None
        close_windows_handle(handle)

    def _require_view(self) -> int:
        view = self._view
        if view is None:
            raise OSError("upstream channel is closed")
        return view


def create_host_upstream_channel(
    *,
    slot_count: int = UPSTREAM_DEFAULT_SLOT_COUNT,
    payload_capacity: int = UPSTREAM_DEFAULT_PAYLOAD_CAPACITY,
) -> HostUpstreamChannel:
    """Create a host-owned upstream channel ready to pass to a helper."""

    slot_stride = UPSTREAM_SLOT_HEADER_SIZE + payload_capacity
    size = ((UPSTREAM_HEADER_SIZE + slot_count * slot_stride + 7) & ~7) + PAGE_FAULT_AREA_SIZE
    epoch = time.monotonic_ns()
    memory: _UpstreamMemory
    if os.name == "nt":
        memory = _WindowsUpstreamMemory(size=size)
    else:
        memory = _PosixUpstreamMemory(size=size)
    channel = None
    try:
        channel = HostUpstreamChannel(
            memory=memory,
            slot_count=slot_count,
            payload_capacity=payload_capacity,
            epoch=epoch,
        )
        return channel
    finally:
        if channel is None:
            memory.close()


def _kernel32() -> ctypes.CDLL:
    win_dll_factory = getattr(ctypes, "WinDLL", None)
    if not callable(win_dll_factory):
        raise OSError("WinDLL is unavailable outside Windows")
    kernel32 = cast(ctypes.CDLL, win_dll_factory("kernel32", use_last_error=True))
    kernel32.CreateFileMappingW.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.UnmapViewOfFile.restype = ctypes.c_int
    return kernel32


__all__ = [
    "HostUpstreamChannel",
    "UPSTREAM_CHANNEL_BRIDGE",
    "UPSTREAM_CHANNEL_WEBUI",
    "UPSTREAM_DEFAULT_PAYLOAD_CAPACITY",
    "UPSTREAM_DEFAULT_SLOT_COUNT",
    "UPSTREAM_HEADER_SIZE",
    "UPSTREAM_MAGIC",
    "UPSTREAM_MAX_KIND_BYTES",
    "UPSTREAM_MAX_SURFACE_ID_BYTES",
    "UPSTREAM_SLOT_HEADER_SIZE",
    "UPSTREAM_STATE_CONSUMED",
    "UPSTREAM_STATE_EMPTY",
    "UPSTREAM_STATE_READY",
    "UPSTREAM_STATE_WRITING",
    "UPSTREAM_VERSION",
    "UpstreamRawEvent",
    "create_host_upstream_channel",
]
