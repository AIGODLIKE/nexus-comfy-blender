"""Optional host adapter for image-like Web resource sources."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class WebResourceImageAdapter:
    resolve_path: Callable[[object], Path | None]
    export_png: Callable[[object, Path], None]


_adapter: WebResourceImageAdapter | None = None


def set_resource_image_adapter(adapter: WebResourceImageAdapter | None) -> None:
    global _adapter
    _adapter = adapter


def resource_image_adapter() -> WebResourceImageAdapter | None:
    return _adapter


def image_filepath(image: object) -> str | None:
    """Return the first non-empty Blender-style image filepath."""

    for attribute in ("filepath", "filepath_raw"):
        raw = getattr(image, attribute, None)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


__all__ = [
    "WebResourceImageAdapter",
    "image_filepath",
    "resource_image_adapter",
    "set_resource_image_adapter",
]
