"""Blender backend environment helpers."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import cast

from ..contracts.errors import ignore_exception

BACKEND_UNAVAILABLE_MESSAGE = "Nexus Web Blender backend is unavailable."


def load_bpy_module() -> ModuleType | None:
    """Return Blender's ``bpy`` module when running inside Blender."""

    try:
        return import_module("bpy")
    except ModuleNotFoundError as exc:
        if exc.name == "bpy":
            return None
        raise


def load_gpu_module() -> ModuleType | None:
    """Return Blender's ``gpu`` module when running inside Blender."""

    try:
        return import_module("gpu")
    except ModuleNotFoundError as exc:
        if exc.name == "gpu":
            return None
        raise


def load_mathutils_module() -> ModuleType | None:
    """Return Blender's ``mathutils`` module when running inside Blender."""

    try:
        return import_module("mathutils")
    except ModuleNotFoundError as exc:
        if exc.name == "mathutils":
            return None
        raise


def require_bpy_module() -> ModuleType:
    """Return ``bpy`` or fail with the Web backend boundary error."""

    module = load_bpy_module()
    if module is None:
        raise RuntimeError(BACKEND_UNAVAILABLE_MESSAGE)
    return module


def current_blender_binary_path() -> Path | None:
    """Return Blender's executable path without exposing ``bpy`` to callers."""

    module = load_bpy_module()
    if module is None:
        return None
    app = getattr(module, "app", None)
    binary_path = getattr(app, "binary_path", None)
    if not isinstance(binary_path, str) or not binary_path:
        return None
    return Path(binary_path).expanduser()


def current_blender_version() -> tuple[int, int, int] | None:
    """Return Blender version without exposing ``bpy`` to callers."""

    module = load_bpy_module()
    if module is None:
        return None
    app = getattr(module, "app", None)
    return _version_triplet(getattr(app, "version", None))


def current_gpu_backend_type() -> str | None:
    """Return Blender GPU backend type without exposing ``gpu`` to callers."""

    module = load_gpu_module()
    if module is None:
        return None
    platform_api = getattr(module, "platform", None)
    backend_type_get = getattr(platform_api, "backend_type_get", None)
    if not callable(backend_type_get):
        return None
    try:
        backend = backend_type_get()
    except RuntimeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query gpu backend type",
            throttle_key="NexusWebBackend:gpu_backend_type",
        )
        return None
    except TypeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to query gpu backend type",
            throttle_key="NexusWebBackend:gpu_backend_type",
        )
        return None
    if backend is None:
        return None
    return str(backend).upper()


def _version_triplet(value: object) -> tuple[int, int, int] | None:
    if not isinstance(value, tuple):
        return None
    version = cast(tuple[object, ...], value)
    if len(version) < 3:
        return None
    major = _int_version_part(version[0])
    minor = _int_version_part(version[1])
    patch = _int_version_part(version[2])
    if major is None or minor is None or patch is None:
        return None
    return (major, minor, patch)


def _int_version_part(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None
