"""Blender-backed host loop backend implementation."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from ...contracts.session import WebFrameDrawResult
from ..window.area_lifecycle import (
    WebHostAreaLifecycleSnapshot,
    WebHostWindowLifecycleSnapshot,
)
from ..window.registry import WebHostAreaKey
from .scheduler import TimerCallback

_DrawCallback = Callable[[], object]
_DrawVisibleSessionsCallback = Callable[[], tuple[tuple[str, WebFrameDrawResult], ...]]


class BlenderWebHostLoopBackend:
    """Default backend port backed by ``nexus_web.backend``."""

    def add_bindable_draw_handlers(
        self,
        callback: _DrawCallback,
        args: Sequence[object] = (),
        *,
        region_type: str = "WINDOW",
        draw_type: str = "POST_PIXEL",
    ) -> dict[str, object]:
        from ...backend import add_bindable_draw_handlers

        return add_bindable_draw_handlers(
            callback,
            args,
            region_type=region_type,
            draw_type=draw_type,
        )

    def raise_bindable_draw_handlers(
        self,
        callback: _DrawCallback,
        previous_handles: dict[str, object],
        args: Sequence[object] = (),
        *,
        region_type: str = "WINDOW",
        draw_type: str = "POST_PIXEL",
    ) -> dict[str, object]:
        from ...backend import raise_bindable_draw_handlers

        return raise_bindable_draw_handlers(
            callback,
            previous_handles,
            args,
            region_type=region_type,
            draw_type=draw_type,
        )

    def remove_bindable_draw_handlers(self, handles: dict[str, object], *, region_type: str = "WINDOW") -> None:
        from ...backend import remove_bindable_draw_handlers

        remove_bindable_draw_handlers(handles, region_type=region_type)

    def register_timer(
        self,
        callback: TimerCallback,
        *,
        first_interval: float = 0.0,
        persistent: bool = False,
    ) -> object:
        from ...backend import register_timer

        return register_timer(callback, first_interval=first_interval, persistent=persistent)

    def unregister_timer(self, callback: TimerCallback) -> None:
        from ...backend import unregister_timer

        unregister_timer(callback)

    def is_timer_registered(self, callback: TimerCallback) -> bool:
        from ...backend import is_timer_registered

        return is_timer_registered(callback)

    def tag_bindable_redraw(self, area_keys: tuple[WebHostAreaKey, ...] | None = None, *, force: bool = False) -> bool:
        from ...backend import tag_bindable_redraw

        if area_keys is None:
            return tag_bindable_redraw()
        return tag_bindable_redraw(
            area_keys=tuple((key.window_pointer, key.area_pointer) for key in area_keys), force=force
        )

    def run_with_alpha_blend(
        self,
        callback: _DrawVisibleSessionsCallback,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]:
        from ...backend import run_with_alpha_blend

        return run_with_alpha_blend(callback)

    def current_context_area_key(self) -> WebHostAreaKey | None:
        from ...backend import current_context_area_key

        snapshot = current_context_area_key()
        if snapshot is None:
            return None
        return WebHostAreaKey(window_pointer=snapshot.window_pointer, area_pointer=snapshot.area_pointer)

    def current_context_area_space_pointers(self) -> tuple[int, ...]:
        from ...backend import current_context_area_space_pointers

        return current_context_area_space_pointers()

    def list_bindable_area_keys(self) -> tuple[WebHostAreaKey, ...]:
        from ...backend import list_bindable_area_keys

        snapshots = list_bindable_area_keys()
        return tuple(WebHostAreaKey(item.window_pointer, item.area_pointer) for item in snapshots)

    def list_window_area_lifecycle_snapshots(self) -> tuple[WebHostWindowLifecycleSnapshot, ...]:
        from ...backend import list_window_area_lifecycle_snapshots

        snapshots = list_window_area_lifecycle_snapshots()
        return tuple(
            WebHostWindowLifecycleSnapshot(
                window_pointer=window.window_pointer,
                fullscreen=window.fullscreen,
                areas=tuple(
                    WebHostAreaLifecycleSnapshot(
                        area_key=WebHostAreaKey(window.window_pointer, area.area_pointer),
                        space_pointers=area.space_pointers,
                    )
                    for area in window.areas
                ),
            )
            for window in snapshots
        )

    def current_display_refresh_hz(self, *, area_key: WebHostAreaKey | None = None) -> float | None:
        from ...backend import current_display_refresh_hz

        return current_display_refresh_hz(window_pointer=None if area_key is None else area_key.window_pointer)

    def append_app_handler(
        self,
        handler_name: str,
        callback: Callable[..., None],
        *,
        persistent: bool = False,
    ) -> Callable[..., None] | None:
        from ...backend import append_app_handler

        return append_app_handler(handler_name, callback, persistent=persistent)

    def remove_app_handler(self, handler_name: str, callback: Callable[..., None]) -> None:
        from ...backend import remove_app_handler

        remove_app_handler(handler_name, callback)


__all__ = ["BlenderWebHostLoopBackend"]
