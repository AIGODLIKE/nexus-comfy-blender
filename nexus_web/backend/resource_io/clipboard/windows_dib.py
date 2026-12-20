"""Pure CF_DIB parsing and BMP wrapping."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class DibInfoHeader:
    """Parsed BITMAPINFOHEADER-compatible prefix of a CF_DIB payload."""

    header_size: int
    width: int
    height: int
    planes: int
    bit_count: int
    compression: int
    size_image: int
    clr_used: int
    clr_important: int


_BI_BITFIELDS: Final = 3
_BI_ALPHABITFIELDS: Final = 6
_BITMAPINFOHEADER_STRUCT: Final = struct.Struct("<IiiHHIIiiII")
_BITMAPFILEHEADER_STRUCT: Final = struct.Struct("<2sIHHI")


def parse_dib_info_header(data: bytes) -> DibInfoHeader | None:
    """Parse the BITMAPINFOHEADER-compatible prefix of one CF_DIB payload."""

    if len(data) < _BITMAPINFOHEADER_STRUCT.size:
        return None
    (
        header_size,
        width,
        height,
        planes,
        bit_count,
        compression,
        size_image,
        _x_pels_per_meter,
        _y_pels_per_meter,
        clr_used,
        clr_important,
    ) = _BITMAPINFOHEADER_STRUCT.unpack_from(data, 0)
    if header_size < _BITMAPINFOHEADER_STRUCT.size or width <= 0 or height == 0 or planes != 1:
        return None
    if bit_count not in (1, 4, 8, 16, 24, 32):
        return None
    if len(data) < header_size:
        return None
    return DibInfoHeader(
        header_size=header_size,
        width=width,
        height=height,
        planes=planes,
        bit_count=bit_count,
        compression=compression,
        size_image=size_image,
        clr_used=clr_used,
        clr_important=clr_important,
    )


def _dib_pixel_array_offset(header: DibInfoHeader) -> int:
    offset = header.header_size
    if (
        header.compression in (_BI_BITFIELDS, _BI_ALPHABITFIELDS)
        and header.header_size == _BITMAPINFOHEADER_STRUCT.size
    ):
        offset += 4 * (4 if header.compression == _BI_ALPHABITFIELDS else 3)
    if header.bit_count <= 8:
        colors = header.clr_used if header.clr_used > 0 else (1 << header.bit_count)
        offset += colors * 4
    return offset


def build_bmp_file_bytes(dib_bytes: bytes, *, header: DibInfoHeader | None = None) -> bytes | None:
    """Prepend a BITMAPFILEHEADER to raw CF_DIB clipboard memory."""

    resolved_header = parse_dib_info_header(dib_bytes) if header is None else header
    if resolved_header is None:
        return None
    pixel_offset = _dib_pixel_array_offset(resolved_header)
    if pixel_offset >= len(dib_bytes):
        return None
    file_header_size = _BITMAPFILEHEADER_STRUCT.size
    file_size = file_header_size + len(dib_bytes)
    pixel_data_offset = file_header_size + pixel_offset
    file_header = _BITMAPFILEHEADER_STRUCT.pack(b"BM", file_size, 0, 0, pixel_data_offset)
    return file_header + dib_bytes


__all__ = ["DibInfoHeader", "build_bmp_file_bytes", "parse_dib_info_header"]
