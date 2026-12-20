"""Minimal PE import table parsing for build-time dependency checks."""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_DOS_HEADER_SIZE: Final[int] = 0x40
_DOS_PE_POINTER_OFFSET: Final[int] = 0x3C
_PE32_MAGIC: Final[int] = 0x10B
_PE32_PLUS_MAGIC: Final[int] = 0x20B
_PE_SIGNATURE: Final[bytes] = b"PE\0\0"
_PE_SIGNATURE_SIZE: Final[int] = 4
_PE_FILE_HEADER_SIZE: Final[int] = 20
_PE_HEADER_SIZE: Final[int] = _PE_SIGNATURE_SIZE + _PE_FILE_HEADER_SIZE
_PE32_DATA_DIRECTORY_OFFSET: Final[int] = 96
_PE32_PLUS_DATA_DIRECTORY_OFFSET: Final[int] = 112
_DATA_DIRECTORY_ENTRY_SIZE: Final[int] = 8
_IMPORT_DIRECTORY_INDEX: Final[int] = 1
_MIN_IMPORT_DIRECTORY_COUNT: Final[int] = _IMPORT_DIRECTORY_INDEX + 1
_SECTION_HEADER_SIZE: Final[int] = 40
_IMPORT_DESCRIPTOR_SIZE: Final[int] = 20
_EMPTY_IMPORT_DESCRIPTOR: Final[bytes] = b"\0" * _IMPORT_DESCRIPTOR_SIZE


class PeImportError(RuntimeError):
    """Raised when PE import table data cannot be read safely."""


@dataclass(frozen=True, slots=True)
class _PeSection:
    virtual_address: int
    raw_size: int
    raw_pointer: int


def read_imported_dlls(path: Path) -> tuple[str, ...]:
    """Return the direct DLL names listed in a PE import table."""

    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PeImportError(f"could not read PE file: {path}") from exc
    return _read_imported_dlls_from_bytes(data, source=str(path))


def _read_imported_dlls_from_bytes(data: bytes, *, source: str) -> tuple[str, ...]:
    if len(data) < _DOS_HEADER_SIZE or data[:2] != b"MZ":
        raise PeImportError(f"not a valid PE file: {source}")
    pe_offset = _read_u32(data, _DOS_PE_POINTER_OFFSET, label="PE header")
    _require_available(data, pe_offset, _PE_HEADER_SIZE, label="PE header")
    if data[pe_offset : pe_offset + _PE_SIGNATURE_SIZE] != _PE_SIGNATURE:
        raise PeImportError(f"invalid PE signature: {source}")

    file_header_offset = pe_offset + _PE_SIGNATURE_SIZE
    section_count = _read_u16(data, file_header_offset + 2, label="PE file header")
    optional_header_size = _read_u16(data, file_header_offset + 16, label="PE file header")
    optional_offset = pe_offset + _PE_HEADER_SIZE
    _require_available(data, optional_offset, optional_header_size, label="PE optional header")

    magic = _read_u16(data, optional_offset, label="PE optional header")
    data_directory_offset = _data_directory_offset(magic)
    _require_available_in_optional_header(
        optional_header_size,
        data_directory_offset - 4,
        4,
        label="PE data directory count",
    )
    directory_count = _read_u32(data, optional_offset + data_directory_offset - 4, label="PE data directory count")
    if directory_count < _MIN_IMPORT_DIRECTORY_COUNT:
        return ()
    import_directory_offset = (
        optional_offset + data_directory_offset + _IMPORT_DIRECTORY_INDEX * _DATA_DIRECTORY_ENTRY_SIZE
    )
    _require_available_in_optional_header(
        optional_header_size,
        data_directory_offset + _IMPORT_DIRECTORY_INDEX * _DATA_DIRECTORY_ENTRY_SIZE,
        _DATA_DIRECTORY_ENTRY_SIZE,
        label="PE import directory",
    )
    import_rva = _read_u32(data, import_directory_offset, label="PE import directory")
    if import_rva == 0:
        return ()

    section_offset = optional_offset + optional_header_size
    sections = _read_sections(data, section_offset=section_offset, section_count=section_count)
    descriptor_offset = _rva_to_offset(import_rva, sections)
    imports: list[str] = []
    while True:
        _require_available(data, descriptor_offset, _IMPORT_DESCRIPTOR_SIZE, label="PE import descriptor")
        descriptor = data[descriptor_offset : descriptor_offset + _IMPORT_DESCRIPTOR_SIZE]
        if descriptor == _EMPTY_IMPORT_DESCRIPTOR:
            break
        name_rva = _read_u32(data, descriptor_offset + 12, label="PE import descriptor")
        imports.append(_read_c_string(data, _rva_to_offset(name_rva, sections)))
        descriptor_offset += _IMPORT_DESCRIPTOR_SIZE
    return tuple(sorted(imports, key=str.lower))


def _data_directory_offset(optional_header_magic: int) -> int:
    if optional_header_magic == _PE32_PLUS_MAGIC:
        return _PE32_PLUS_DATA_DIRECTORY_OFFSET
    if optional_header_magic == _PE32_MAGIC:
        return _PE32_DATA_DIRECTORY_OFFSET
    raise PeImportError(f"unsupported PE optional header magic: {optional_header_magic}")


def _read_sections(data: bytes, *, section_offset: int, section_count: int) -> list[_PeSection]:
    sections: list[_PeSection] = []
    for index in range(section_count):
        header_offset = section_offset + index * _SECTION_HEADER_SIZE
        _require_available(data, header_offset, _SECTION_HEADER_SIZE, label="PE section header")
        sections.append(
            _PeSection(
                virtual_address=_read_u32(data, header_offset + 12, label="PE section header"),
                raw_size=_read_u32(data, header_offset + 16, label="PE section header"),
                raw_pointer=_read_u32(data, header_offset + 20, label="PE section header"),
            )
        )
    return sections


def _rva_to_offset(rva: int, sections: Sequence[_PeSection]) -> int:
    for section in sections:
        span = section.raw_size
        if span and section.virtual_address <= rva < section.virtual_address + span:
            return section.raw_pointer + (rva - section.virtual_address)
    raise PeImportError(f"PE import table points outside section raw data: RVA {rva}")


def _read_c_string(data: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(data):
        raise PeImportError("PE import name offset is outside the file.")
    end = data.find(b"\0", offset)
    if end == -1:
        raise PeImportError("PE import name is not null-terminated.")
    raw = data[offset:end]
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise PeImportError("PE import name is not ASCII.") from exc


def _read_u16(data: bytes, offset: int, *, label: str) -> int:
    _require_available(data, offset, 2, label=label)
    return int(struct.unpack_from("<H", data, offset)[0])


def _read_u32(data: bytes, offset: int, *, label: str) -> int:
    _require_available(data, offset, 4, label=label)
    return int(struct.unpack_from("<I", data, offset)[0])


def _require_available(data: bytes, offset: int, size: int, *, label: str) -> None:
    if offset < 0 or offset + size > len(data):
        raise PeImportError(f"{label} is truncated.")


def _require_available_in_optional_header(optional_header_size: int, offset: int, size: int, *, label: str) -> None:
    if offset < 0 or offset + size > optional_header_size:
        raise PeImportError(f"{label} is outside the PE optional header.")


__all__ = [
    "PeImportError",
    "read_imported_dlls",
]
