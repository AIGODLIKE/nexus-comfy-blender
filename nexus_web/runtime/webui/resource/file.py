"""Generic file validation helpers for Web resource publication."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ...web_limits import WEBUI_MIME_MAX_LENGTH
from .image_file import HDR_MIME, canonical_mime

WebResourceFileKindValue = Literal["binary", "text"]

_MIME_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")
_HEADER_READ_BYTES = 64
_SUPPORTED_IMAGE_FILE_SUFFIXES = frozenset((".gif", ".hdr", ".jpeg", ".jpg", ".png", ".webp"))
_SUPPORTED_IMAGE_MIMES = frozenset(
    (
        "image/gif",
        HDR_MIME,
        "image/jpeg",
        "image/png",
        "image/webp",
    )
)


@dataclass(frozen=True, slots=True)
class FileResourceDescriptor:
    path: Path
    byte_length: int
    header: bytes


def describe_resource_file(*, path: Path | str) -> FileResourceDescriptor:
    resource_path = _normalize_resource_path(path)
    try:
        byte_length = resource_path.stat().st_size
    except OSError as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
            "Web resource file path is not readable.",
        ) from exc
    if byte_length <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource file is empty.")
    return FileResourceDescriptor(path=resource_path, byte_length=byte_length, header=_read_file_header(resource_path))


def normalize_file_resource_kind(value: object) -> WebResourceFileKindValue:
    if value == "binary" or value == "text":
        return cast(WebResourceFileKindValue, value)
    raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource kind must be binary or text.")


def normalize_file_resource_mime(value: object) -> str:
    if not isinstance(value, str):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource MIME is required.")
    normalized = value.strip().lower()
    if (
        not normalized
        or len(normalized) > WEBUI_MIME_MAX_LENGTH
        or "\0" in normalized
        or "\r" in normalized
        or "\n" in normalized
        or not _MIME_RE.fullmatch(normalized)
    ):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource MIME is invalid.")
    return normalized


def require_non_image_resource(*, path: Path | None, mime: str, header: bytes = b"") -> None:
    if (
        canonical_mime(mime) in _SUPPORTED_IMAGE_MIMES
        or (path is not None and path.suffix.lower() in _SUPPORTED_IMAGE_FILE_SUFFIXES)
        or _looks_like_supported_image_header(header)
    ):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Supported Web image resources must be published with bridge.resource.image().",
        )


def resource_payload_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, memoryview):
        return value.tobytes()
    raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource bytes data is invalid.")


def copy_validated_resource_file_writer(
    descriptor: FileResourceDescriptor, *, allow_image_bytes: bool = False
) -> Callable[[Path], None]:
    def write(destination: Path) -> None:
        shutil.copyfile(descriptor.path, destination)
        try:
            copied_size = destination.stat().st_size
        except OSError as exc:
            raise WebSessionError(
                WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
                "Web resource file snapshot is not readable.",
            ) from exc
        if copied_size != descriptor.byte_length:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "Web resource file changed while being published.",
            )
        if not allow_image_bytes and _looks_like_supported_image_header(_read_file_header(destination)):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "Web resource file changed while being published.",
            )

    return write


def _normalize_resource_path(value: object) -> Path:
    if not isinstance(value, str | Path):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource file path is invalid.")
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
            "Web resource file path is not readable.",
        ) from exc
    if not path.is_file():
        raise WebSessionError(WebSessionErrorCode.LOCAL_RESOURCE_NOT_FILE, "Web resource file path is not a file.")
    return path


def _read_file_header(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(_HEADER_READ_BYTES)
    except OSError as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING, "Web resource file path is not readable."
        ) from exc


def _looks_like_supported_image_header(header: bytes) -> bool:
    if header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8", b"GIF87a", b"GIF89a", b"#?RADIANCE")):
        return True
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return True
    return False


__all__ = [
    "FileResourceDescriptor",
    "WebResourceFileKindValue",
    "copy_validated_resource_file_writer",
    "describe_resource_file",
    "normalize_file_resource_kind",
    "normalize_file_resource_mime",
    "require_non_image_resource",
    "resource_payload_bytes",
]
