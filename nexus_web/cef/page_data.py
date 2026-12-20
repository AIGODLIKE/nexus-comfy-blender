"""Bounded, context-bound host delivery on the existing control channel."""

from __future__ import annotations

import base64
import ctypes
import re
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from typing import Literal, cast

PAGE_DATA_MAX_ITEMS = 16
PAGE_DATA_MAX_BYTES = 64 * 1024
PAGE_DATA_MAX_ITEM_BYTES = 43692
PAGE_DATA_MAX_COMMAND_BYTES = PAGE_DATA_MAX_BYTES + 1024
PageDataRoute = Literal["response", "host"]
PageDataWrite = Literal["accepted", "would_block", "write_failed", "stale"]
PageDataStatus = Literal["pending", "dispatched", "failed", "stale"]
_BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}\Z")


@cache
def _macos_transport_clock() -> Callable[[int], int]:
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    clock = library.clock_gettime_nsec_np
    clock.argtypes = [ctypes.c_int]
    clock.restype = ctypes.c_uint64
    return cast(Callable[[int], int], clock)


def page_transport_now() -> float:
    """Use the native transport's system epoch, including macOS system sleep."""
    if sys.platform != "darwin":
        return time.perf_counter()
    # Darwin CLOCK_MONOTONIC_RAW is 4. Blender's Python may omit clock_gettime;
    # libc++ steady_clock uses this same system clock, not mach_absolute_time.
    nanoseconds = _macos_transport_clock()(4)
    if not nanoseconds:
        raise OSError(ctypes.get_errno(), "Cannot read the macOS transport clock.")
    return nanoseconds / 1_000_000_000


@dataclass(frozen=True, slots=True)
class PageDataTarget:
    document_id: str
    context_token: str
    helper_epoch: int
    page_generation: int


@dataclass(frozen=True, slots=True)
class PageDataMessage:
    route: PageDataRoute
    payload: str
    coalesce_key: str = ""

    def __post_init__(self) -> None:
        if self.route not in ("response", "host"):
            raise ValueError("Unknown page data route.")
        if (
            "\0" in self.coalesce_key
            or len(self.coalesce_key.encode("utf-8")) > 128
            or self.coalesce_key
            and self.route != "host"
        ):
            raise ValueError("Invalid page data coalescing scope.")
        if (
            not self.payload
            or len(self.payload) > PAGE_DATA_MAX_ITEM_BYTES
            or len(self.payload) % 4
            or not _BASE64.fullmatch(self.payload)
        ):
            raise ValueError("Invalid page data encoding or size.")


def page_data_batches(messages: Iterable[PageDataMessage]) -> Iterator[tuple[PageDataMessage, ...]]:
    batch: list[PageDataMessage] = []
    size = 0
    for message in messages:
        if batch and (len(batch) == PAGE_DATA_MAX_ITEMS or size + len(message.payload) > PAGE_DATA_MAX_BYTES):
            yield tuple(batch)
            batch, size = [], 0
        batch.append(message)
        size += len(message.payload)
    if batch:
        yield tuple(batch)


def _encoded_identity(value: str) -> str:
    raw = value.encode("utf-8")
    if not raw or len(raw) > 128 or b"\0" in raw:
        raise ValueError("Invalid page delivery document or context.")
    return base64.b64encode(raw).decode("ascii")


def format_page_data_command(
    *,
    sequence: int,
    surface_id: str,
    target: PageDataTarget,
    creation_sequence: int,
    messages: tuple[PageDataMessage, ...],
    delivery_end: int,
    deadline_ms: int,
) -> str:
    from .protocol import validate_control_token

    if type(sequence) is not int or not 0 < sequence < 1 << 32:
        raise ValueError("Control sequence must be a positive uint32.")
    for value in (creation_sequence, target.helper_epoch, target.page_generation, delivery_end, deadline_ms):
        if type(value) is not int or not 0 < value < 1 << 64:
            raise ValueError("Page delivery identity must be a positive uint64.")
    if deadline_ms > 0x7FFFFFFFFFFFFFFF or delivery_end < len(messages):
        raise ValueError("Invalid page delivery prefix or deadline.")
    if (
        not 1 <= len(messages) <= PAGE_DATA_MAX_ITEMS
        or sum(len(item.payload) for item in messages) > PAGE_DATA_MAX_BYTES
    ):
        raise ValueError("Page data batch exceeds its bounds.")
    identities = (_encoded_identity(target.document_id), _encoded_identity(target.context_token))
    surface = validate_control_token(surface_id, label="surface_id")
    if surface == "-" or len(surface.encode("utf-8")) > 64:
        raise ValueError("Page delivery surface is too long.")
    params = [
        str(target.helper_epoch),
        str(creation_sequence),
        str(target.page_generation),
        *identities,
        str(delivery_end),
        str(deadline_ms),
        str(len(messages)),
    ]
    for item in messages:
        params.extend((item.route, item.payload))
    command = f"v2 {sequence} {surface} page_data {' '.join(params)}\n"
    if len(command.encode("utf-8")) > PAGE_DATA_MAX_COMMAND_BYTES:
        raise ValueError("Page data command exceeds its bound.")
    return command


__all__ = [
    "PAGE_DATA_MAX_ITEMS",
    "PAGE_DATA_MAX_BYTES",
    "PAGE_DATA_MAX_ITEM_BYTES",
    "PAGE_DATA_MAX_COMMAND_BYTES",
    "PageDataTarget",
    "PageDataMessage",
    "PageDataRoute",
    "PageDataWrite",
    "page_data_batches",
    "format_page_data_command",
]
