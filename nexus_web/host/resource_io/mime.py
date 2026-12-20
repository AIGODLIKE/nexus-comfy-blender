"""MIME, extension, and file-name helpers shared by Resource IO imports.

Extracted from the original ``host/input/external_files.py`` so that drag, paste,
file pick, and directory import all resolve MIME and sanitize names through one
place. The tables intentionally stay conservative: only formats the Web
resource layer can actually validate are mapped here.
"""

from __future__ import annotations

from pathlib import Path

# Guard against decompression-bomb style images before publishing them as
# document resources; mirrors the original external-file import limit.
MAX_IMAGE_PIXELS = 100_000_000

SVG_MIME = "image/svg+xml"

# Fallback mime for any file whose extension the import tables do not recognize:
# it publishes as raw bytes (publish_local_file's binary branch), so that
# zero-declaration import accepts arbitrary files instead of rejecting them.
DEFAULT_BYTES_MIME = "application/octet-stream"

IMAGE_MIME_BY_SUFFIX = {
    ".gif": "image/gif",
    ".hdr": "image/vnd.radiance",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

TEXT_MIME_BY_SUFFIX = {
    ".excalidraw": "application/vnd.excalidraw+json",
    ".css": "text/plain",
    ".csv": "text/plain",
    ".json": "application/json",
    ".md": "text/plain",
    ".txt": "text/plain",
}


def mime_for_path(path: Path) -> str:
    """Return the import MIME for one path.

    Zero-limit: every file imports. Extensions the image / text tables know get
    a specific mime (so images can display and text is tagged); anything else
    falls back to ``DEFAULT_BYTES_MIME`` and imports as raw bytes.
    """

    suffix = path.suffix.lower()
    if suffix == ".svg":
        return SVG_MIME
    image_mime = IMAGE_MIME_BY_SUFFIX.get(suffix)
    if image_mime is not None:
        return image_mime
    return TEXT_MIME_BY_SUFFIX.get(suffix, DEFAULT_BYTES_MIME)


def clean_file_name(value: str) -> str:
    """Sanitize a display file name: strip separators, controls, and padding."""

    cleaned = "".join("_" if ord(char) < 32 or char in {"/", "\\", ":"} else char for char in value.strip())
    cleaned = cleaned[:128].strip(" .")
    return cleaned or "file"


__all__ = [
    "DEFAULT_BYTES_MIME",
    "IMAGE_MIME_BY_SUFFIX",
    "MAX_IMAGE_PIXELS",
    "SVG_MIME",
    "TEXT_MIME_BY_SUFFIX",
    "clean_file_name",
    "mime_for_path",
]
