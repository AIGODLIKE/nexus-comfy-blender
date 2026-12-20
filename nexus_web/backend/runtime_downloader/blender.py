"""Blender facts required by the runtime downloader."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ...runtime.availability.package.file_operations import nearest_existing_parent
from ...runtime_downloader.controller import DownloaderOnlineState
from ...runtime_downloader.diagnostics import redact_detail
from ...runtime_downloader.job_runtime import DownloaderTrigger
from .. import environment
from ..viewport.area import find_bindable_area_by_key, find_window_by_pointer


def show_install_failure(*, location: str | None, detail: str | None) -> None:
    bpy = environment.require_bpy_module()
    if detail is not None:
        bpy.context.window_manager.clipboard = redact_detail(detail)
    if location is not None:
        path = nearest_existing_parent(Path(location))
        if path.is_absolute():
            bpy.ops.wm.path_open(filepath=str(path if path.is_dir() else path.parent))


@contextmanager
def probe_area_context(trigger: DownloaderTrigger) -> Iterator[bool]:
    bpy = environment.require_bpy_module()
    window = find_window_by_pointer(trigger.window_pointer)
    area = find_bindable_area_by_key(
        bpy.context, window_pointer=trigger.window_pointer, area_pointer=trigger.area_pointer
    )
    region = next((r for r in getattr(area, "regions", ()) if r.type == "WINDOW"), None)
    if window is None or area is None or region is None:
        yield False
        return
    with bpy.context.temp_override(window=window, area=area, region=region):
        yield True


def blender_online_state() -> DownloaderOnlineState:
    bpy = environment.require_bpy_module()
    allowed = bool(getattr(bpy.app, "online_access", True))
    override_forced = bool(getattr(bpy.app, "online_access_override", False))
    return DownloaderOnlineState(allowed=allowed, override_forced=override_forced)


def blender_python_launch() -> tuple[str, ...]:
    bpy = environment.require_bpy_module()
    python_args = getattr(bpy.app, "python_args", ())
    return (sys.executable, *(str(arg) for arg in python_args))


def blender_locale() -> str:
    bpy = environment.require_bpy_module()
    translations = getattr(bpy.app, "translations", None)
    locale = getattr(translations, "locale", "") if translations is not None else ""
    return locale if isinstance(locale, str) else ""


__all__ = ["blender_locale", "blender_online_state", "blender_python_launch"]
