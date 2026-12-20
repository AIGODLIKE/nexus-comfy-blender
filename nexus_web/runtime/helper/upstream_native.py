"""Native acquire reader for the helper upstream ring."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, cast

from ...contracts.dynlib import load_cdll_path
from ...native.loader import resolve_native_bridge_candidate
from ...native.platforms import bridge_bundle_root, current_native_bridge_platform
from .page_faults import PAGE_FAULT_AREA_SIZE, PAGE_FAULT_COUNT, PAGE_FAULT_SIZE

UPSTREAM_MAX_SURFACE_ID_BYTES: Final = 64
UPSTREAM_MAX_KIND_BYTES: Final = 32


class UpstreamMemoryView(Protocol):
    def base_address(self) -> int: ...


@dataclass(frozen=True, slots=True)
class NativeCopiedUpstreamEvent:
    logical_channel: int
    surface_id: bytes
    kind: bytes
    payload: bytes


class NativeCopyReadySymbol(Protocol):
    restype: object
    argtypes: object

    def __call__(self, *args: object) -> int: ...


class ConsumedCorruptUpstreamSlot(RuntimeError):
    pass


class NativeUpstreamReader:
    __slots__ = (
        "_copy_ready",
        "_copy_fault",
        "_fault_buffer",
        "_kind_buffer",
        "_kind_len",
        "_library",
        "_logical_channel",
        "_payload_buffer",
        "_payload_capacity",
        "_payload_len",
        "_surface_buffer",
        "_surface_len",
    )

    def __init__(
        self,
        *,
        library: ctypes.CDLL,
        copy_ready: NativeCopyReadySymbol,
        copy_fault: NativeCopyReadySymbol,
        payload_capacity: int,
    ) -> None:
        self._library = library
        self._copy_ready = copy_ready
        self._copy_fault = copy_fault
        self._fault_buffer = ctypes.create_string_buffer(PAGE_FAULT_AREA_SIZE)
        self._payload_capacity = payload_capacity
        self._logical_channel = ctypes.c_uint8(0)
        self._surface_len = ctypes.c_uint32(0)
        self._kind_len = ctypes.c_uint32(0)
        self._payload_len = ctypes.c_uint32(0)
        self._surface_buffer = ctypes.create_string_buffer(UPSTREAM_MAX_SURFACE_ID_BYTES)
        self._kind_buffer = ctypes.create_string_buffer(UPSTREAM_MAX_KIND_BYTES)
        self._payload_buffer = ctypes.create_string_buffer(payload_capacity)

    @classmethod
    def load(cls, *, payload_capacity: int) -> NativeUpstreamReader:
        layout = current_native_bridge_platform()
        if layout is None:
            raise OSError("native upstream reader is unsupported on this platform")
        web_root = Path(__file__).resolve().parents[2]
        try:
            candidate = resolve_native_bridge_candidate(bridge_bundle_root(web_root, layout))
            library = load_cdll_path(candidate.bridge_path, required=True, tag="nexus_web.upstream_reader")
        except RuntimeError as exc:
            raise OSError(f"native upstream reader library could not be loaded: {exc}") from exc
        if library is None:
            raise OSError("native upstream reader library could not be loaded")
        symbol = getattr(library, "nexus_web_bridge_upstream_copy_ready_and_consume", None)
        if not callable(symbol) or not hasattr(symbol, "argtypes") or not hasattr(symbol, "restype"):
            raise OSError("native upstream reader symbol is missing")
        copy_ready = cast(NativeCopyReadySymbol, symbol)
        copy_ready.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint64,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        copy_ready.restype = ctypes.c_int
        fault_symbol = getattr(library, "nexus_web_bridge_upstream_copy_faults", None)
        if not callable(fault_symbol) or not hasattr(fault_symbol, "argtypes") or not hasattr(fault_symbol, "restype"):
            raise OSError("native page fault reader symbol is missing")
        copy_fault = cast(NativeCopyReadySymbol, fault_symbol)
        copy_fault.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        copy_fault.restype = ctypes.c_int
        return cls(library=library, copy_ready=copy_ready, copy_fault=copy_fault, payload_capacity=payload_capacity)

    def copy_page_faults(self, *, memory: UpstreamMemoryView, table_offset: int) -> tuple[bytes, ...]:
        result = self._copy_fault(
            ctypes.c_void_p(memory.base_address() + table_offset), self._fault_buffer, PAGE_FAULT_AREA_SIZE
        )
        if not 0 <= result <= PAGE_FAULT_COUNT:
            raise ValueError("Native page fault copy returned an invalid count.")
        return tuple(
            cast(bytes, self._fault_buffer[index * PAGE_FAULT_SIZE : (index + 1) * PAGE_FAULT_SIZE])
            for index in range(result)
        )

    def copy_ready_event(
        self,
        *,
        memory: UpstreamMemoryView,
        slot_offset: int,
        expected_sequence: int,
    ) -> NativeCopiedUpstreamEvent | None:
        self._logical_channel.value = 0
        self._surface_len.value = 0
        self._kind_len.value = 0
        self._payload_len.value = 0
        result = self._copy_ready(
            ctypes.c_void_p(memory.base_address() + slot_offset),
            expected_sequence,
            self._payload_capacity,
            ctypes.byref(self._logical_channel),
            ctypes.cast(self._surface_buffer, ctypes.c_void_p),
            UPSTREAM_MAX_SURFACE_ID_BYTES,
            ctypes.byref(self._surface_len),
            ctypes.cast(self._kind_buffer, ctypes.c_void_p),
            UPSTREAM_MAX_KIND_BYTES,
            ctypes.byref(self._kind_len),
            ctypes.cast(self._payload_buffer, ctypes.c_void_p),
            self._payload_capacity,
            ctypes.byref(self._payload_len),
        )
        if result == 0:
            return None
        if result < 0:
            raise ConsumedCorruptUpstreamSlot
        surface_len = int(self._surface_len.value)
        kind_len = int(self._kind_len.value)
        payload_len = int(self._payload_len.value)
        return NativeCopiedUpstreamEvent(
            logical_channel=int(self._logical_channel.value),
            surface_id=bytes(self._surface_buffer.raw[:surface_len]),
            kind=bytes(self._kind_buffer.raw[:kind_len]),
            payload=bytes(self._payload_buffer.raw[:payload_len]),
        )


__all__ = [
    "ConsumedCorruptUpstreamSlot",
    "NativeCopiedUpstreamEvent",
    "NativeUpstreamReader",
    "UpstreamMemoryView",
]
