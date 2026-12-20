"""Binary CEF cursor state carried from the helper to the Blender host."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Final

_CURSOR_HEADER: Final = struct.Struct("<4sHHiIiifHHII")
CURSOR_EVENT_HEADER_BYTES: Final = _CURSOR_HEADER.size
CURSOR_EVENT_MAX_DIMENSION: Final = 128
_CURSOR_MAGIC: Final = b"NXCU"
_CURSOR_VERSION: Final = 1
_CURSOR_FLAG_CUSTOM_BITMAP: Final = 1


class WebCursorType(IntEnum):
    POINTER = 0
    CROSS = 1
    HAND = 2
    IBEAM = 3
    WAIT = 4
    HELP = 5
    EASTRESIZE = 6
    NORTHRESIZE = 7
    NORTHEASTRESIZE = 8
    NORTHWESTRESIZE = 9
    SOUTHRESIZE = 10
    SOUTHEASTRESIZE = 11
    SOUTHWESTRESIZE = 12
    WESTRESIZE = 13
    NORTHSOUTHRESIZE = 14
    EASTWESTRESIZE = 15
    NORTHEASTSOUTHWESTRESIZE = 16
    NORTHWESTSOUTHEASTRESIZE = 17
    COLUMNRESIZE = 18
    ROWRESIZE = 19
    MIDDLEPANNING = 20
    EASTPANNING = 21
    NORTHPANNING = 22
    NORTHEASTPANNING = 23
    NORTHWESTPANNING = 24
    SOUTHPANNING = 25
    SOUTHEASTPANNING = 26
    SOUTHWESTPANNING = 27
    WESTPANNING = 28
    MOVE = 29
    VERTICALTEXT = 30
    CELL = 31
    CONTEXTMENU = 32
    ALIAS = 33
    PROGRESS = 34
    NODROP = 35
    COPY = 36
    NONE = 37
    NOTALLOWED = 38
    ZOOMIN = 39
    ZOOMOUT = 40
    GRAB = 41
    GRABBING = 42
    MIDDLE_PANNING_VERTICAL = 43
    MIDDLE_PANNING_HORIZONTAL = 44
    CUSTOM = 45
    DND_NONE = 46
    DND_MOVE = 47
    DND_COPY = 48
    DND_LINK = 49


@dataclass(frozen=True, slots=True)
class WebCursorIntent:
    sequence: int
    surface_id: str
    cursor_type: WebCursorType
    hotspot_x: int = 0
    hotspot_y: int = 0
    image_scale_factor: float = 1.0
    width: int = 0
    height: int = 0
    bgra: bytes = b""
    valid: bool = True


@dataclass(frozen=True, slots=True)
class _CursorHeader:
    cursor_type: WebCursorType
    flags: int
    hotspot_x: int
    hotspot_y: int
    image_scale_factor: float
    width: int
    height: int
    payload_bytes: int


def _safe_default_cursor_intent(
    *,
    sequence: int,
    surface_id: str,
    valid: bool,
) -> WebCursorIntent:
    return WebCursorIntent(
        sequence=sequence,
        surface_id=surface_id,
        cursor_type=WebCursorType.POINTER,
        valid=valid,
    )


def parse_cursor_event_payload(
    payload: bytes,
    *,
    sequence: int,
    surface_id: str,
) -> WebCursorIntent:
    fallback = _safe_default_cursor_intent(
        sequence=sequence,
        surface_id=surface_id,
        valid=False,
    )
    header = _parse_header(payload)
    if header is None:
        return fallback
    if header.cursor_type == WebCursorType.CUSTOM:
        return _parse_custom_cursor(
            payload,
            header=header,
            sequence=sequence,
            surface_id=surface_id,
            fallback=fallback,
        )
    if not _valid_standard_header(header):
        return fallback
    return WebCursorIntent(
        sequence=sequence,
        surface_id=surface_id,
        cursor_type=header.cursor_type,
        image_scale_factor=header.image_scale_factor,
    )


def _parse_header(payload: bytes) -> _CursorHeader | None:
    if len(payload) < CURSOR_EVENT_HEADER_BYTES:
        return None
    try:
        unpacked = _CURSOR_HEADER.unpack_from(payload)
        cursor_type = WebCursorType(unpacked[3])
    except (struct.error, ValueError):
        return None
    magic, version, header_bytes = unpacked[:3]
    flags = unpacked[4]
    payload_bytes = unpacked[10]
    reserved = unpacked[11]
    if (
        magic != _CURSOR_MAGIC
        or version != _CURSOR_VERSION
        or header_bytes != CURSOR_EVENT_HEADER_BYTES
        or reserved != 0
        or flags & ~_CURSOR_FLAG_CUSTOM_BITMAP
        or len(payload) != header_bytes + payload_bytes
    ):
        return None
    return _CursorHeader(
        cursor_type=cursor_type,
        flags=flags,
        hotspot_x=unpacked[5],
        hotspot_y=unpacked[6],
        image_scale_factor=unpacked[7],
        width=unpacked[8],
        height=unpacked[9],
        payload_bytes=payload_bytes,
    )


def _valid_standard_header(header: _CursorHeader) -> bool:
    return (
        header.flags == 0
        and header.hotspot_x == 0
        and header.hotspot_y == 0
        and header.width == 0
        and header.height == 0
        and header.payload_bytes == 0
        and math.isfinite(header.image_scale_factor)
        and header.image_scale_factor > 0.0
    )


def _parse_custom_cursor(
    payload: bytes,
    *,
    header: _CursorHeader,
    sequence: int,
    surface_id: str,
    fallback: WebCursorIntent,
) -> WebCursorIntent:
    expected_bytes = header.width * header.height * 4
    if not _valid_custom_header(header, expected_bytes=expected_bytes):
        return fallback
    return WebCursorIntent(
        sequence=sequence,
        surface_id=surface_id,
        cursor_type=header.cursor_type,
        hotspot_x=header.hotspot_x,
        hotspot_y=header.hotspot_y,
        image_scale_factor=header.image_scale_factor,
        width=header.width,
        height=header.height,
        bgra=payload[CURSOR_EVENT_HEADER_BYTES:],
    )


def _valid_custom_header(
    header: _CursorHeader,
    *,
    expected_bytes: int,
) -> bool:
    return (
        header.flags == _CURSOR_FLAG_CUSTOM_BITMAP
        and 0 < header.width <= CURSOR_EVENT_MAX_DIMENSION
        and 0 < header.height <= CURSOR_EVENT_MAX_DIMENSION
        and header.payload_bytes == expected_bytes
        and 0 <= header.hotspot_x < header.width
        and 0 <= header.hotspot_y < header.height
        and math.isfinite(header.image_scale_factor)
        and header.image_scale_factor > 0.0
    )


__all__ = [
    "CURSOR_EVENT_HEADER_BYTES",
    "CURSOR_EVENT_MAX_DIMENSION",
    "WebCursorIntent",
    "WebCursorType",
    "parse_cursor_event_payload",
]
