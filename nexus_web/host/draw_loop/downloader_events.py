"""Downloader-card event routing owned by the host draw loop."""

from __future__ import annotations

from ...contracts.errors import ignore_exception
from ...runtime_downloader.panel import panel_event_kind
from ..input.pointer.blender_events import WebHostEventAreaPoint
from .state import get_web_host_draw_loop_state


def dispatch_downloader_panel_event(
    *,
    area_point: WebHostEventAreaPoint | None,
    event_type: str,
    event_value: str,
) -> set[str] | None:
    if area_point is None or area_point.area_key is None:
        return None
    kind = panel_event_kind(event_type, event_value)
    if kind is None:
        return None
    downloader = get_web_host_draw_loop_state().downloader
    if downloader is None:
        return None
    try:
        result = downloader.panel_event(
            window_pointer=area_point.area_key.window_pointer,
            area_pointer=area_point.area_key.area_pointer,
            x=area_point.x,
            y=area_point.y,
            kind=kind,
        )
    except RuntimeError as exc:
        ignore_exception(
            "WebHostEvents",
            exc,
            "failed to dispatch a mouse event to the runtime downloader panel",
            throttle_key="WebHostEvents:downloader_panel_event",
        )
        return {"RUNNING_MODAL"}
    if not result.consumed:
        return None
    if result.open_location is not None or result.copy_error is not None:
        from ...backend.runtime_downloader.blender import show_install_failure

        show_install_failure(location=result.open_location, detail=result.copy_error)
    if result.open_zip_picker:
        from ...backend.runtime_downloader import open_downloader_zip_picker
        from ...runtime_downloader.controller import DownloaderController

        if isinstance(downloader, DownloaderController):
            open_downloader_zip_picker(downloader)
    return {"RUNNING_MODAL"}


__all__ = ["dispatch_downloader_panel_event"]
