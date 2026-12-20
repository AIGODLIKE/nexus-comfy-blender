"""Blender image adapter for Web resource publication."""

from __future__ import annotations

import shutil
from pathlib import Path

from ...runtime.webui.resource.image_adapter import (
    WebResourceImageAdapter,
    set_resource_image_adapter,
)
from ...runtime.webui.resource.image_adapter import (
    image_filepath as _image_filepath,
)
from ..environment import load_bpy_module


def install_resource_image_adapter() -> None:
    set_resource_image_adapter(
        WebResourceImageAdapter(
            resolve_path=resolve_blender_image_path,
            export_png=export_blender_image_png,
        )
    )


def resolve_blender_image_path(image: object) -> Path | None:
    filepath = _image_filepath(image)
    if filepath is None:
        return None
    resolved = _blender_abspath(filepath, image=image)
    try:
        path = Path(resolved).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    return path if path.is_file() else None


def export_blender_image_png(image: object, destination: Path) -> None:
    save_render = getattr(image, "save_render", None)
    if not callable(save_render):
        raise TypeError("Web resource image cannot be exported.")
    export_path = destination.with_name(f"{destination.name}.png")
    try:
        scene = _current_scene()
        render = getattr(scene, "render", None)
        settings = getattr(render, "image_settings", None)
        original_format = getattr(settings, "file_format", None)
        original_mode = getattr(settings, "color_mode", None)
        original_depth = getattr(settings, "color_depth", None)
        try:
            if settings is not None:
                settings.file_format = "PNG"
            try:
                if scene is None:
                    save_render(str(export_path))
                else:
                    save_render(str(export_path), scene=scene)
            except TypeError:
                save_render(str(export_path))
        finally:
            if settings is not None:
                # Format changes can clamp depth/mode; restore those after the format.
                settings.file_format = original_format
                settings.color_mode = original_mode
                settings.color_depth = original_depth
        shutil.copyfile(export_path, destination)
    finally:
        try:
            export_path.unlink()
        except FileNotFoundError:
            pass


def _blender_abspath(filepath: str, *, image: object) -> str:
    bpy = load_bpy_module()
    path_api = getattr(bpy, "path", None) if bpy is not None else None
    abspath = getattr(path_api, "abspath", None)
    if callable(abspath):
        return str(abspath(filepath, library=getattr(image, "library", None)))
    return filepath


def _current_scene() -> object | None:
    bpy = load_bpy_module()
    context = getattr(bpy, "context", None) if bpy is not None else None
    return getattr(context, "scene", None)


__all__ = ["install_resource_image_adapter"]
