"""Strict PE and import audit for the official Zig resolver artifact."""

from __future__ import annotations

import struct
from pathlib import Path

from nexus_web.build_scripts.windows.pe_imports import PeImportError, read_imported_dlls
from nexus_web.build_scripts.windows.zig_resolver_errors import ResolverBuildError
from nexus_web.native.symbols.contract import EXTRACTOR_BUILD_VERSION

_REPO_ROOT = Path(__file__).resolve().parents[3]

EXPECTED_IMPORT_DLLS = frozenset(
    name.lower()
    for name in (
        "KERNEL32.dll",
        "ntdll.dll",
        "api-ms-win-crt-environment-l1-1-0.dll",
        "api-ms-win-crt-heap-l1-1-0.dll",
        "api-ms-win-crt-math-l1-1-0.dll",
        "api-ms-win-crt-private-l1-1-0.dll",
        "api-ms-win-crt-runtime-l1-1-0.dll",
        "api-ms-win-crt-stdio-l1-1-0.dll",
    )
)
_FORBIDDEN_ARTIFACT_STRINGS = (
    b"msdia",
    b"DIA SDK",
    b"diaguids",
    b"Zydis\\source",
    b"zig-x86_64-windows",
    b"\\Users\\",
    b"AppData",
    b".zig-cache",
)
_IMAGE_FILE_MACHINE_AMD64 = 0x8664
_IMAGE_SUBSYSTEM_WINDOWS_CUI = 3


def pe_section_layout(exe: Path, data: bytes) -> tuple[int, int]:
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ResolverBuildError(f"artifact is not a PE file: {exe}")
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset > len(data) - 24:
        raise ResolverBuildError(f"artifact PE header is truncated: {exe}")
    if data[pe_offset : pe_offset + 4] != b"PE\0\0":
        raise ResolverBuildError(f"artifact has no PE signature: {exe}")
    machine = struct.unpack_from("<H", data, pe_offset + 4)[0]
    if machine != _IMAGE_FILE_MACHINE_AMD64:
        raise ResolverBuildError(f"artifact machine {machine:#x} is not AMD64")
    optional_offset = pe_offset + 24
    optional_size = struct.unpack_from("<H", data, pe_offset + 20)[0]
    if optional_size < 112 or optional_offset > len(data) - optional_size:
        raise ResolverBuildError(f"artifact optional header is truncated: {exe}")
    _validate_optional_header(exe, data, optional_offset, optional_size)
    section_count = struct.unpack_from("<H", data, pe_offset + 6)[0]
    section_table = optional_offset + optional_size
    if section_count == 0 or section_table > len(data) or section_count > (len(data) - section_table) // 40:
        raise ResolverBuildError("artifact section table is truncated")
    return section_count, section_table


def _validate_optional_header(exe: Path, data: bytes, offset: int, size: int) -> None:
    magic = struct.unpack_from("<H", data, offset)[0]
    if magic != 0x20B:
        raise ResolverBuildError(f"artifact is not PE32+ (magic {magic:#x})")
    subsystem = struct.unpack_from("<H", data, offset + 68)[0]
    if subsystem != _IMAGE_SUBSYSTEM_WINDOWS_CUI:
        raise ResolverBuildError(f"artifact subsystem {subsystem} is not console")
    directory_count = struct.unpack_from("<I", data, offset + 108)[0]
    if directory_count < 5 or directory_count > (size - 112) // 8:
        raise ResolverBuildError("artifact data-directory table is malformed")
    cert_rva, cert_size = struct.unpack_from("<II", data, offset + 112 + 4 * 8)
    if cert_rva != 0 or cert_size != 0:
        raise ResolverBuildError("artifact has a non-empty certificate table (must stay unsigned)")


def _audit_pe_structure(exe: Path, data: bytes) -> None:
    section_count, section_table = pe_section_layout(exe, data)
    section_names: set[bytes] = set()
    raw_end = 0
    for index in range(section_count):
        offset = section_table + index * 40
        section_names.add(bytes(data[offset : offset + 8]).rstrip(b"\0"))
        size, raw_offset = struct.unpack_from("<II", data, offset + 16)
        section_end = raw_offset + size
        if section_end > len(data):
            raise ResolverBuildError("artifact section raw span exceeds the file")
        raw_end = max(raw_end, section_end)
    if b".rsrc" not in section_names:
        raise ResolverBuildError("artifact has no .rsrc section (icon/version resource missing)")
    if raw_end != len(data):
        raise ResolverBuildError(
            f"artifact has an unexpected overlay or trailing payload ({len(data) - raw_end} bytes)"
        )


def _audit_imports(exe: Path) -> tuple[str, ...]:
    try:
        imported = read_imported_dlls(exe)
    except PeImportError as exc:
        raise ResolverBuildError(f"cannot read artifact imports: {exc}") from exc
    actual = frozenset(name.lower() for name in imported)
    if actual != EXPECTED_IMPORT_DLLS:
        raise ResolverBuildError(
            "artifact import set drifted "
            f"(missing {sorted(EXPECTED_IMPORT_DLLS - actual)}, unexpected {sorted(actual - EXPECTED_IMPORT_DLLS)})"
        )
    return tuple(imported)


def audit_artifact(exe: Path) -> tuple[str, ...]:
    data = exe.read_bytes()
    _audit_pe_structure(exe, data)
    imported = _audit_imports(exe)
    _audit_embedded_icon(data)
    for required in (
        EXTRACTOR_BUILD_VERSION.encode("ascii"),
        "Blender Symbol Extractor".encode("utf-16le"),
        "1.0.0.0".encode("utf-16le"),
    ):
        if required not in data:
            raise ResolverBuildError(f"artifact is missing required identity/resource bytes: {required!r}")
    lowered = data.lower()
    for needle in _FORBIDDEN_ARTIFACT_STRINGS:
        if needle.lower() in lowered:
            raise ResolverBuildError(f"artifact leaks forbidden string: {needle!r}")
    return imported


def _audit_embedded_icon(data: bytes) -> None:
    icon_path = _REPO_ROOT / "assets" / "brand" / "nexus-web-icon.ico"
    try:
        icon = icon_path.read_bytes()
    except OSError as exc:
        raise ResolverBuildError(f"cannot read pinned icon: {icon_path}: {exc}") from exc
    if len(icon) < 6:
        raise ResolverBuildError(f"pinned icon is truncated: {icon_path}")
    reserved, image_type, count = struct.unpack_from("<HHH", icon, 0)
    if reserved != 0 or image_type != 1 or count == 0 or count > (len(icon) - 6) // 16:
        raise ResolverBuildError(f"pinned icon directory is malformed: {icon_path}")
    for index in range(count):
        entry = 6 + index * 16
        image_size, image_offset = struct.unpack_from("<II", icon, entry + 8)
        if image_size == 0 or image_offset > len(icon) or image_size > len(icon) - image_offset:
            raise ResolverBuildError(f"pinned icon image {index} is malformed: {icon_path}")
        if icon[image_offset : image_offset + image_size] not in data:
            raise ResolverBuildError(f"artifact does not embed pinned icon image {index}")


__all__ = ["EXPECTED_IMPORT_DLLS", "audit_artifact", "pe_section_layout"]
