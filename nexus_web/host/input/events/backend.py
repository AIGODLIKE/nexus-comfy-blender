"""Backend adapter for Blender events consumed by the formal Web host."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from ...window.registry import WebHostAreaKey
from ..pointer.blender_events import WebHostEventAreaPoint, numeric_event_attr, pointer_kind
from ..pointer.types import WebHostPointerEventKind

WebHostEventCallback = Callable[[object, object], set[str]]


class WebHostEventBackend(Protocol):
    """Backend operations needed by the formal Web host event bridge."""

    def install_event_operator(self, callback: WebHostEventCallback) -> bool: ...

    def ensure_event_operator(self, window_pointer: int) -> bool: ...

    def uninstall_event_operator(self) -> None: ...

    def install_external_file_drop_handler(self) -> bool: ...

    def uninstall_external_file_drop_handler(self) -> None: ...

    def area_point_from_event(self, context: object, event: object) -> WebHostEventAreaPoint | None: ...

    def current_cursor_area_point(self, context: object) -> WebHostEventAreaPoint | None: ...

    def current_pressed_pointer_buttons(self, context: object) -> int | None: ...

    def clear_pointer_window_context(self, context: object) -> None: ...

    def area_local_point(
        self,
        context: object,
        *,
        area_key: WebHostAreaKey,
        window_x: float,
        window_y: float,
    ) -> tuple[float, float] | None: ...

    def request_area_redraw(self, area_key: WebHostAreaKey) -> bool | None: ...


class BlenderWebHostEventBackend:
    """Default event backend backed by ``nexus_web.backend``."""

    def install_event_operator(self, callback: WebHostEventCallback) -> bool:
        from ....backend import install_web_host_event_operator
        from .pointer_adapter import is_web_host_pointer_sampling_active

        return install_web_host_event_operator(callback, should_run_timer=is_web_host_pointer_sampling_active)

    def ensure_event_operator(self, window_pointer: int) -> bool:
        from ....backend import ensure_web_host_event_operator, web_host_event_operator_window_pointers
        from ...window.layer_coordination import restore_declared_layer_after_web_registration

        was_running = window_pointer in web_host_event_operator_window_pointers()
        ready = ensure_web_host_event_operator(window_pointer)
        if ready and not was_running:
            restore_declared_layer_after_web_registration()
        return ready

    def uninstall_event_operator(self) -> None:
        from ....backend import uninstall_web_host_event_operator
        from ....backend.input.pointer import clear_all_native_window_contexts

        uninstall_web_host_event_operator()
        clear_all_native_window_contexts()

    def install_external_file_drop_handler(self) -> bool:
        from ....backend import install_external_file_drop_handler
        from ..external_file_drop import new_blender_external_file_drop_port

        return install_external_file_drop_handler(new_blender_external_file_drop_port())

    def uninstall_external_file_drop_handler(self) -> None:
        from ....backend import uninstall_external_file_drop_handler

        uninstall_external_file_drop_handler()

    def area_point_from_event(self, context: object, event: object) -> WebHostEventAreaPoint | None:
        from ....backend import area_at_window_point, current_context_area_key
        from ....backend.input.pointer import prepare_native_window_context

        window_x = numeric_event_attr(event, "mouse_x")
        window_y = numeric_event_attr(event, "mouse_y")
        previous_area_key: WebHostAreaKey | None = None
        previous_over_blocking_panel = False
        previous_window_x = numeric_event_attr(event, "mouse_prev_x")
        previous_window_y = numeric_event_attr(event, "mouse_prev_y")
        event_kind = pointer_kind(str(getattr(event, "type", "")), str(getattr(event, "value", "")))
        if event_kind is not None:
            prepare_native_window_context(context)
        if (
            event_kind == WebHostPointerEventKind.MOVE
            and previous_window_x is not None
            and previous_window_y is not None
        ):
            previous_point = area_at_window_point(
                context,
                window_x=previous_window_x,
                window_y=previous_window_y,
            )
            if previous_point is not None:
                previous_area_key = WebHostAreaKey(
                    window_pointer=previous_point.window_pointer,
                    area_pointer=previous_point.area_pointer,
                )
                previous_over_blocking_panel = previous_point.over_blocking_panel
        if window_x is not None and window_y is not None:
            point = area_at_window_point(context, window_x=window_x, window_y=window_y)
            if point is not None:
                return WebHostEventAreaPoint(
                    area_key=WebHostAreaKey(window_pointer=point.window_pointer, area_pointer=point.area_pointer),
                    x=point.region_x,
                    y=point.region_y,
                    over_blocking_panel=point.over_blocking_panel,
                    region_pointer=point.region_pointer,
                    previous_area_key=previous_area_key,
                    previous_over_blocking_panel=previous_over_blocking_panel,
                    window_x=window_x,
                    window_y=window_y,
                )

        snapshot = current_context_area_key(context)
        if snapshot is None:
            return None
        region_x = numeric_event_attr(event, "mouse_region_x")
        region_y = numeric_event_attr(event, "mouse_region_y")
        if region_x is None or region_y is None:
            return None
        from ....backend.viewport.drag_preview import current_region_pointer

        return WebHostEventAreaPoint(
            area_key=WebHostAreaKey(window_pointer=snapshot.window_pointer, area_pointer=snapshot.area_pointer),
            x=region_x,
            y=region_y,
            region_pointer=current_region_pointer(context),
            previous_area_key=previous_area_key,
            previous_over_blocking_panel=previous_over_blocking_panel,
            window_x=window_x,
            window_y=window_y,
        )

    def current_cursor_area_point(self, context: object) -> WebHostEventAreaPoint | None:
        from ....backend import area_at_window_point, current_window_cursor_point

        cursor = current_window_cursor_point(context)
        if cursor is None:
            return None
        point = area_at_window_point(context, window_x=cursor[0], window_y=cursor[1])
        if point is None:
            return None
        return WebHostEventAreaPoint(
            area_key=WebHostAreaKey(window_pointer=point.window_pointer, area_pointer=point.area_pointer),
            x=point.region_x,
            y=point.region_y,
            over_blocking_panel=point.over_blocking_panel,
            region_pointer=point.region_pointer,
            window_x=float(cursor[0]),
            window_y=float(cursor[1]),
        )

    def current_pressed_pointer_buttons(self, context: object) -> int | None:
        from ....backend import current_pressed_pointer_buttons

        return current_pressed_pointer_buttons(context)

    def clear_pointer_window_context(self, context: object) -> None:
        from ....backend.input.pointer import clear_native_window_context

        clear_native_window_context(context)

    def area_local_point(
        self,
        context: object,
        *,
        area_key: WebHostAreaKey,
        window_x: float,
        window_y: float,
    ) -> tuple[float, float] | None:
        from ....backend import current_window_region_rect_for_area

        region = current_window_region_rect_for_area(
            window_pointer=area_key.window_pointer,
            area_pointer=area_key.area_pointer,
            context=context,
        )
        if region is None:
            return None
        return (float(window_x) - float(region.x), float(window_y) - float(region.y))

    def request_area_redraw(self, area_key: WebHostAreaKey) -> bool:
        from ....backend import tag_bindable_redraw

        return tag_bindable_redraw(area_keys=((area_key.window_pointer, area_key.area_pointer),))


__all__ = ["BlenderWebHostEventBackend", "WebHostEventBackend", "WebHostEventCallback"]
