"""Top-level Blender event dispatch for the formal Web host."""

from __future__ import annotations

from ....contracts.errors import ignore_exception
from ...draw_loop.runtime import dispatch_downloader_panel_event
from ...window.layer_coordination import ensure_web_layer_on_top
from ..keyboard.blender_event import HostKeyboardEvent
from ..keyboard.dispatch import dispatch_web_host_keyboard_event
from . import pointer_adapter as _pointer
from .backend import BlenderWebHostEventBackend, WebHostEventBackend

_PASS_THROUGH_RESULT = {"PASS_THROUGH"}
_CONSUMED_RESULT = {"RUNNING_MODAL"}


def dispatch_web_host_blender_event(
    context: object,
    event: object,
    *,
    backend: WebHostEventBackend | None = None,
) -> set[str]:
    """Dispatch one Blender event to the formal Web host."""

    active_backend = BlenderWebHostEventBackend() if backend is None else backend
    event_type = str(getattr(event, "type", ""))
    event_value = str(getattr(event, "value", ""))
    from ...drag.events import dispatch_drag_event

    drag_result = dispatch_drag_event(context, event, backend=active_backend)
    if drag_result is not None:
        return drag_result
    if event_type == "WINDOW_DEACTIVATE":
        active_backend.clear_pointer_window_context(context)
        _dispatch_window_deactivate(context, backend=active_backend)
        return _PASS_THROUGH_RESULT
    if event_type == "TIMER":
        timer_result = _pointer.dispatch_pointer_timer_sample(context, event, backend=active_backend)
        if timer_result is not None:
            return timer_result
        return _PASS_THROUGH_RESULT
    pointer_state = _pointer.get_web_host_pointer_state()
    move_result = _pointer.dispatch_pointer_move_fast_path(
        context,
        event,
        event_type=event_type,
        event_value=event_value,
        backend=active_backend,
        state=pointer_state,
    )
    if move_result is not None:
        return move_result
    area_point = active_backend.area_point_from_event(context, event)
    panel_result = dispatch_downloader_panel_event(
        area_point=area_point,
        event_type=event_type,
        event_value=event_value,
    )
    if panel_result is not None:
        return panel_result
    event_kind = _pointer.pointer_kind(event_type, event_value)
    if _pointer.event_requires_pointer_move_barrier(
        event_kind,
        event_type=event_type,
        event_value=event_value,
    ):
        _pointer.flush_pending_web_pointer_move(context, backend=active_backend, force=True)
    pointer = _pointer.dispatch_pointer_event(
        context,
        event,
        backend=active_backend,
        area_point=area_point,
        event_type=event_type,
        event_value=event_value,
    )
    if pointer is not None:
        if pointer.web_handled:
            _pointer.pump_pointer_webui_events_after_pointer_dispatch(_pointer.get_web_host_pointer_state())
        _pointer.sync_web_cursor_after_pointer(pointer.pointer_result, _pointer.get_web_host_pointer_state())
        _pointer.request_event_redraw(active_backend, area_point)
        if pointer.should_raise_layer:
            _raise_web_layer_on_top()
        return pointer.operator_result
    if event_value in {"PRESS", "RELEASE"} or event_type == "TEXTINPUT":
        from ..pointer.clicks import clear_click_candidate

        clear_click_candidate(_pointer.get_web_host_pointer_state())
    keyboard_result = _dispatch_keyboard_event(event, event_type=event_type, event_value=event_value)
    if keyboard_result is not None:
        _pointer.request_event_redraw(active_backend, area_point)
        return keyboard_result
    return _PASS_THROUGH_RESULT


def _raise_web_layer_on_top() -> None:
    # Cross-host layer raising is best-effort: a failed re-register or operator
    # restart must never break the click that triggered it, so recoverable
    # failures route to the unified sink instead of escaping the modal callback.
    try:
        result = ensure_web_layer_on_top()
        if not result.success:
            raise RuntimeError("Web viewport layer activation did not converge.")
    except (RuntimeError, TypeError) as exc:
        ignore_exception(
            "WebHostEvents",
            exc,
            "failed to raise Web layer on top during pointer dispatch",
            throttle_key="WebHostEvents:layer_coordination_raise",
        )


def _dispatch_window_deactivate(context: object, *, backend: WebHostEventBackend) -> None:
    from ..cleanup import deactivate_all_web_host_input

    _pointer.deactivate_pointer_window(context, backend=backend)
    try:
        deactivate_all_web_host_input()
    except RuntimeError as exc:
        ignore_exception(
            "WebHostEvents",
            exc,
            "failed to settle input on window deactivate",
            throttle_key="WebHostEvents:window_deactivate_input",
        )


def _dispatch_keyboard_event(event: object, *, event_type: str, event_value: str) -> set[str] | None:
    if event_value not in {"PRESS", "RELEASE"} and event_type != "TEXTINPUT":
        return None
    has_shift = bool(getattr(event, "shift", False))
    has_ctrl = bool(getattr(event, "ctrl", False))
    has_alt = bool(getattr(event, "alt", False))
    has_oskey = bool(getattr(event, "oskey", False))
    host_event = HostKeyboardEvent(
        raw_type=event_type,
        raw_value=event_value,
        key=event_type,
        unicode=str(getattr(event, "unicode", "")),
        modifiers=tuple(
            name
            for name, active in (("SHIFT", has_shift), ("CTRL", has_ctrl), ("ALT", has_alt), ("OSKEY", has_oskey))
            if active
        ),
        is_key_press=event_value == "PRESS",
        has_shift=has_shift,
        has_ctrl=has_ctrl,
        has_alt=has_alt,
        has_primary_shortcut_modifier=has_ctrl or has_oskey,
    )
    result = dispatch_web_host_keyboard_event(host_event)
    if result.passed_through:
        return _PASS_THROUGH_RESULT
    return _CONSUMED_RESULT


__all__ = ["dispatch_web_host_blender_event"]
