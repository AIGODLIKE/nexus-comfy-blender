"""Image file validation helpers for Web resource publication."""

from __future__ import annotations

import shutil
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue

DEFAULT_BYTES_MIME = "application/octet-stream"
HDR_MIME = "image/vnd.radiance"
PNG_MIME = "image/png"
_IMAGE_HEADER_READ_BYTES = 4 * 1024 * 1024
_IMAGE_MIME_BY_SUFFIX = {
    ".gif": "image/gif",
    ".hdr": HDR_MIME,
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": PNG_MIME,
    ".webp": "image/webp",
}
_IMAGE_MIME_ALIASES = {
    "image/hdr": HDR_MIME,
    "image/jpg": "image/jpeg",
    "image/x-radiance": HDR_MIME,
}
_SUPPORTED_IMAGE_MIMES = frozenset(_IMAGE_MIME_BY_SUFFIX.values())


@dataclass(frozen=True, slots=True)
class ImageFileDescriptor:
    path: Path
    mime: str
    byte_length: int
    width: int
    height: int


def describe_image_file(*, path: Path | str, mime: str) -> ImageFileDescriptor:
    image_path = _normalize_image_path(path)
    byte_length = _image_file_byte_length(image_path)
    normalized_mime = image_file_mime(path=image_path, mime=mime)
    header = _read_image_header(image_path)
    width, height = _image_dimensions(header=header, mime=normalized_mime)
    return ImageFileDescriptor(
        path=image_path,
        mime=normalized_mime,
        byte_length=byte_length,
        width=width,
        height=height,
    )


def image_file_mime(*, path: Path, mime: str) -> str:
    requested = normalize_mime(mime)
    if is_default_image_mime(requested):
        inferred = _IMAGE_MIME_BY_SUFFIX.get(path.suffix.lower())
        if inferred is None:
            raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image MIME is required.")
        return inferred
    canonical = canonical_mime(requested)
    if canonical not in _SUPPORTED_IMAGE_MIMES:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image MIME is unsupported.")
    return canonical


def normalize_mime(value: object) -> str:
    if not isinstance(value, str):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource mime is invalid.")
    return value.strip()


def is_default_image_mime(value: str) -> bool:
    normalized = value.strip().lower()
    return not normalized or normalized == DEFAULT_BYTES_MIME


def canonical_mime(value: str) -> str:
    normalized = value.split(";", 1)[0].strip().lower()
    return _IMAGE_MIME_ALIASES.get(normalized, normalized)


def mime_allows_png_export(value: str) -> bool:
    normalized = canonical_mime(normalize_mime(value))
    return is_default_image_mime(normalized) or normalized == PNG_MIME


def validate_image_payload_mime(*, payload: bytes, mime: str) -> str:
    requested = normalize_mime(mime)
    if is_default_image_mime(requested):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image MIME is required.")
    normalized = canonical_mime(requested)
    if normalized not in _SUPPORTED_IMAGE_MIMES:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image MIME is unsupported.")
    _image_dimensions(header=payload[:_IMAGE_HEADER_READ_BYTES], mime=normalized)
    return normalized


def require_radiance_header(payload: bytes) -> None:
    lines = payload.splitlines()
    if not lines or lines[0] != b"#?RADIANCE":
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource HDR header is invalid.")


def copy_validated_image_file_writer(descriptor: ImageFileDescriptor) -> Callable[[Path], None]:
    def write(destination: Path) -> None:
        shutil.copyfile(descriptor.path, destination)
        copied = describe_image_file(path=destination, mime=descriptor.mime)
        if (
            copied.mime != descriptor.mime
            or copied.byte_length != descriptor.byte_length
            or copied.width != descriptor.width
            or copied.height != descriptor.height
        ):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "Web resource image changed while being published.",
            )

    return write


def image_ref_extra(*, descriptor: ImageFileDescriptor, color_space: str | None = None) -> dict[str, JSONValue]:
    extra: dict[str, JSONValue] = {
        "width": descriptor.width,
        "height": descriptor.height,
    }
    if color_space is not None:
        extra["colorSpace"] = color_space
    return extra


def _normalize_image_path(value: object) -> Path:
    if not isinstance(value, str | Path):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image path is invalid.")
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
            "Web resource image path is not readable.",
        ) from exc
    if not path.is_file():
        raise WebSessionError(WebSessionErrorCode.LOCAL_RESOURCE_NOT_FILE, "Web resource image path is not a file.")
    return path


def _image_file_byte_length(path: Path) -> int:
    try:
        byte_length = path.stat().st_size
    except OSError as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING, "Web resource image path is not readable."
        ) from exc
    if byte_length <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image file is empty.")
    return byte_length


def _read_image_header(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(_IMAGE_HEADER_READ_BYTES)
    except OSError as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING, "Web resource image path is not readable."
        ) from exc


def _image_dimensions(*, header: bytes, mime: str) -> tuple[int, int]:
    if mime == PNG_MIME:
        return _png_dimensions(header)
    if mime == "image/jpeg":
        return _jpeg_dimensions(header)
    if mime == "image/webp":
        return _webp_dimensions(header)
    if mime == "image/gif":
        return _gif_dimensions(header)
    if mime == HDR_MIME:
        return _radiance_dimensions(header)
    raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image MIME is unsupported.")


def _png_dimensions(header: bytes) -> tuple[int, int]:
    if len(header) < 24 or not header.startswith(b"\x89PNG\r\n\x1a\n") or header[12:16] != b"IHDR":
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource PNG header is invalid.")
    width, height = struct.unpack(">II", header[16:24])
    return (_positive_int(width, label="width"), _positive_int(height, label="height"))


def _gif_dimensions(header: bytes) -> tuple[int, int]:
    if len(header) < 10 or header[:6] not in (b"GIF87a", b"GIF89a"):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource GIF header is invalid.")
    width, height = struct.unpack("<HH", header[6:10])
    return (_positive_int(width, label="width"), _positive_int(height, label="height"))


def _jpeg_dimensions(header: bytes) -> tuple[int, int]:
    if len(header) < 4 or not header.startswith(b"\xff\xd8"):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource JPEG header is invalid.")
    index = 2
    sof_markers = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
    while index + 4 < len(header):
        while index < len(header) and header[index] == 0xFF:
            index += 1
        if index >= len(header):
            break
        marker = header[index]
        index += 1
        if marker in (0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9):
            continue
        if index + 2 > len(header):
            break
        segment_length = int.from_bytes(header[index : index + 2], "big")
        if segment_length < 2:
            break
        if marker in sof_markers and index + 7 <= len(header):
            height = int.from_bytes(header[index + 3 : index + 5], "big")
            width = int.from_bytes(header[index + 5 : index + 7], "big")
            return (_positive_int(width, label="width"), _positive_int(height, label="height"))
        index += segment_length
    raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource JPEG dimensions are invalid.")


def _webp_dimensions(header: bytes) -> tuple[int, int]:
    if len(header) < 30 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource WebP header is invalid.")
    chunk = header[12:16]
    if chunk == b"VP8X":
        width = int.from_bytes(header[24:27] + b"\x00", "little") + 1
        height = int.from_bytes(header[27:30] + b"\x00", "little") + 1
        return (_positive_int(width, label="width"), _positive_int(height, label="height"))
    if chunk == b"VP8L" and header[20] == 0x2F:
        bits = int.from_bytes(header[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return (_positive_int(width, label="width"), _positive_int(height, label="height"))
    if chunk == b"VP8 " and header[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(header[26:28], "little") & 0x3FFF
        height = int.from_bytes(header[28:30], "little") & 0x3FFF
        return (_positive_int(width, label="width"), _positive_int(height, label="height"))
    raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource WebP dimensions are invalid.")


def _radiance_dimensions(header: bytes) -> tuple[int, int]:
    require_radiance_header(header)
    text = header.decode("ascii", errors="ignore")
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) != 4:
            continue
        dimensions = _radiance_dimensions_from_parts(parts)
        if dimensions is not None:
            return dimensions
    raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource HDR dimensions are invalid.")


def _radiance_dimensions_from_parts(parts: list[str]) -> tuple[int, int] | None:
    if parts[0] in ("-Y", "+Y") and parts[2] in ("+X", "-X"):
        return (_positive_int_from_text(parts[3], label="width"), _positive_int_from_text(parts[1], label="height"))
    if parts[0] in ("+X", "-X") and parts[2] in ("-Y", "+Y"):
        return (_positive_int_from_text(parts[1], label="width"), _positive_int_from_text(parts[3], label="height"))
    return None


def _positive_int_from_text(value: str, *, label: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web resource image {label} is invalid."
        ) from exc
    return _positive_int(parsed, label=label)


def _positive_int(value: int, *, label: str) -> int:
    if isinstance(value, bool) or value <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web resource image {label} is invalid.")
    return value


__all__ = [
    "DEFAULT_BYTES_MIME",
    "HDR_MIME",
    "ImageFileDescriptor",
    "PNG_MIME",
    "canonical_mime",
    "copy_validated_image_file_writer",
    "describe_image_file",
    "image_ref_extra",
    "mime_allows_png_export",
    "normalize_mime",
    "require_radiance_header",
    "validate_image_payload_mime",
]
