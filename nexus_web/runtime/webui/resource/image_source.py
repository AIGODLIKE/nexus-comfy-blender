"""Blender image source helpers for Web resource publication."""

from __future__ import annotations

import os
from pathlib import Path

from ....contracts.errors import WebSessionError
from ....contracts.json import JSONValue
from ....public import WebResourceImageSource
from .image_adapter import image_filepath as _image_filepath
from .image_adapter import resource_image_adapter
from .image_file import ImageFileDescriptor, image_ref_extra


def image_source_ref_extra(
    *,
    descriptor: ImageFileDescriptor,
    image: WebResourceImageSource | None = None,
    publish_source: str | None = None,
    original_error: WebSessionError | None = None,
) -> dict[str, JSONValue]:
    extra = image_ref_extra(
        descriptor=descriptor,
        color_space=image_color_space(image) if image is not None else None,
    )
    if publish_source is not None:
        extra["publishSource"] = publish_source
    if original_error is not None:
        extra["originalSourceError"] = str(original_error.code)
    return extra


def image_color_space(image: WebResourceImageSource) -> str | None:
    settings = getattr(image, "colorspace_settings", None)
    name = getattr(settings, "name", None)
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def blender_image_original_path(image: WebResourceImageSource) -> Path | None:
    adapter = resource_image_adapter()
    if adapter is not None:
        path = adapter.resolve_path(image)
        if path is not None:
            return path
    filepath = _image_filepath(image)
    if filepath is None or filepath.startswith("//"):
        return None
    raw_path = Path(filepath).expanduser()
    if not raw_path.is_absolute():
        raw_path = Path(os.path.abspath(filepath))
    try:
        path = raw_path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    return path if path.is_file() else None


def export_blender_image_png(image: WebResourceImageSource, path: Path) -> None:
    adapter = resource_image_adapter()
    if adapter is not None:
        adapter.export_png(image, path)
        return
    save_render = getattr(image, "save_render", None)
    if not callable(save_render):
        raise TypeError("Web resource image cannot be exported.")
    save_render(str(path))


__all__ = [
    "blender_image_original_path",
    "export_blender_image_png",
    "image_color_space",
    "image_source_ref_extra",
]
