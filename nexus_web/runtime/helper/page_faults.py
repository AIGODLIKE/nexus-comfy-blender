"""Bounded terminal page records, independent of the upstream event queue."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Final

PAGE_FAULT_COUNT: Final = 64
PAGE_FAULT_SIZE: Final = 512
PAGE_FAULT_AREA_SIZE: Final = PAGE_FAULT_COUNT * PAGE_FAULT_SIZE
_HEADER: Final = struct.Struct("<8xQQIII4x")
_GENERATIONS: Final = struct.Struct("<QQ")


@dataclass(frozen=True, slots=True)
class PageFault:
    epoch: int
    sequence: int
    surface_id: str
    document_id: str
    reason: str
    surface_sequence: int
    page_generation: int


def decode_page_fault(data: bytes, *, epoch: int) -> PageFault:
    if len(data) != PAGE_FAULT_SIZE:
        raise ValueError("Invalid page fault record size.")
    record_epoch, sequence, surface_size, document_size, reason_size = _HEADER.unpack_from(data)
    surface_sequence, page_generation = _GENERATIONS.unpack_from(data, 488)
    if (
        record_epoch != epoch
        or sequence == 0
        or not 0 < surface_size <= 64
        or not 0 < document_size <= 128
        or not 0 < reason_size <= 256
        or surface_sequence == 0
        or page_generation == 0
    ):
        raise ValueError("Invalid page fault record identity or bounds.")
    return PageFault(
        epoch=record_epoch,
        sequence=sequence,
        surface_id=data[40 : 40 + surface_size].decode("utf-8"),
        document_id=data[104 : 104 + document_size].decode("utf-8"),
        reason=data[232 : 232 + reason_size].decode("utf-8"),
        surface_sequence=surface_sequence,
        page_generation=page_generation,
    )
