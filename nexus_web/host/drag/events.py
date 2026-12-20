"""Image drags participate in the existing host event operator and draw loop."""

from __future__ import annotations

from dataclasses import dataclass, replace
from time import monotonic
from typing import ClassVar

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...runtime.input.blender_window import context_window_pointer
from ...runtime.input.protocol import WEB_POINTER_BUTTON_LEFT
from ..draw_loop import boost_web_host_event_pump
from ..input.events.backend import BlenderWebHostEventBackend, WebHostEventBackend
from ..input.pointer.blender_events import WebHostEventAreaPoint, numeric_event_attr
from ..input.pointer.button_sampling import PointerButtonSample, confirmed_pointer_buttons
from ..input.pointer.state import get_web_host_pointer_state
from ..input.pointer.transactions import begin_pointer_sequence, finish_pointer_press
from ..input.pointer.types import PointerSequenceOwner, PointerSequenceOwnerKind
from ..window.registry import WebHostAreaKey
from .session import DragSession, drag_store, finish_drag, redraw
from .targets import target_at

_DRAG_ERRORS = (*RECOVERABLE_EXCEPTIONS, ArithmeticError, ReferenceError)


@dataclass(frozen=True, slots=True)
class _WindowMove:
    mouse_x: float
    mouse_y: float
    type: ClassVar[str] = "MOUSEMOVE"
    value: ClassVar[str] = "NOTHING"


def dispatch_drag_event(context: object, event: object, *, backend: WebHostEventBackend) -> set[str] | None:
    store = drag_store()
    window_pointer = context_window_pointer(context)
    kind = str(getattr(event, "type", ""))
    value = str(getattr(event, "value", ""))
    if _settle_ending_event(window_pointer, kind, value):
        return {"RUNNING_MODAL"}
    session = store.active
    if session is None or session.record.area_key is None:
        return None
    if window_pointer != session.record.area_key.window_pointer:
        return None
    if kind == "WINDOW_DEACTIVATE":
        finish_drag("cancelled", "window_deactivated")
        return None
    if kind in {"ESC", "RIGHTMOUSE"} and value == "PRESS":
        if session.hide_source:
            store.settling = (window_pointer, kind)
        finish_drag("cancelled", "cancelled_by_user")
        return {"RUNNING_MODAL"}
    if _restore_header_event(session, kind, event):
        return {"PASS_THROUGH"}
    if kind not in {"TIMER", "MOUSEMOVE", "INBETWEEN_MOUSEMOVE", "LEFTMOUSE"}:
        return {"RUNNING_MODAL"}
    return _dispatch_placement(session, context, event, kind, value, window_pointer, backend)


def _dispatch_placement(
    session: DragSession,
    context: object,
    event: object,
    kind: str,
    value: str,
    window_pointer: int,
    backend: WebHostEventBackend,
) -> set[str]:
    store = drag_store()
    try:
        if kind in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"} and _queue_move(session, event, backend):
            return {"RUNNING_MODAL"}
        if kind == "TIMER":
            _dispatch_timer(session, context, window_pointer, backend)
        else:
            session.pending_window_point = None
            if kind == "LEFTMOUSE" and value == "RELEASE":
                finish_pointer_press(get_web_host_pointer_state(), button=WEB_POINTER_BUTTON_LEFT)
            _update_target(session, backend.area_point_from_event(context, event))
            if store.active is session:
                _complete_from_event(session, kind, value)
    except _DRAG_ERRORS as exc:
        _preview_failed(session, exc)
    finally:
        if session.hide_source and kind == "LEFTMOUSE" and value == "PRESS" and store.active is not session:
            store.settling = (window_pointer, kind)
    return {"RUNNING_MODAL"}


def _settle_ending_event(window_pointer: int, kind: str, value: str) -> bool:
    store = drag_store()
    if store.settling is None or store.settling[0] != window_pointer:
        return False
    if kind == "WINDOW_DEACTIVATE":
        store.settling = None
    elif kind == store.settling[1]:
        if value == "RELEASE":
            store.settling = None
            if kind == "LEFTMOUSE":
                finish_pointer_press(get_web_host_pointer_state(), button=WEB_POINTER_BUTTON_LEFT)
        return True
    return False


def _restore_header_event(session: DragSession, kind: str, event: object) -> bool:
    if not session.hide_source or kind != "LEFTMOUSE":
        return False
    from ...backend.viewport.drag_preview import cursor_over_header

    return cursor_over_header(event)


def _dispatch_timer(session: DragSession, context: object, window_pointer: int, backend: WebHostEventBackend) -> None:
    now = monotonic()
    if session.mode == "release" and _sample_release(
        session, window_pointer, backend.current_pressed_pointer_buttons(context), now
    ):
        finish_pointer_press(get_web_host_pointer_state(), button=WEB_POINTER_BUTTON_LEFT)
        _update_target(session, backend.current_cursor_area_point(context))
        finish_drag("dropped")
    else:
        _recover_move(session, context, backend, now)


def _queue_move(session: DragSession, event: object, backend: WebHostEventBackend) -> bool:
    x = numeric_event_attr(event, "mouse_x")
    y = numeric_event_attr(event, "mouse_y")
    if x is None or y is None:
        return False
    pending = session.pending_window_point
    session.pending_window_point = (x, y)
    session.last_move_at = monotonic()
    if pending is None:
        _request_redraw(session, backend)
    return True


def _request_redraw(session: DragSession, backend: WebHostEventBackend) -> None:
    area_key = session.record.area_key
    if area_key is None:
        return
    boost_web_host_event_pump()
    backend.request_area_redraw(area_key)
    target = session.result.target
    if target is not None:
        target_key = WebHostAreaKey(target.window_pointer, target.area_pointer)
        if target_key != area_key:
            backend.request_area_redraw(target_key)


def _recover_move(session: DragSession, context: object, backend: WebHostEventBackend, now: float) -> None:
    if session.pending_window_point is not None or session.redraw_pending:
        _request_redraw(session, backend)
    if session.pending_window_point is not None:
        return
    from ...backend import current_display_refresh_hz

    area_key = session.record.area_key
    refresh = current_display_refresh_hz(window_pointer=None if area_key is None else area_key.window_pointer)
    interval = 1.0 / min(144.0, max(1.0, 60.0 if refresh is None else refresh))
    if now - session.last_move_at < interval:
        return
    session.last_move_at = now
    _update_target(session, backend.current_cursor_area_point(context))


def _update_target(session: DragSession, point: WebHostEventAreaPoint | None) -> None:
    previous = session.result
    previous_preview = session.preview_target
    previous_feedback = session.feedback
    session.result = replace(previous, target=target_at(point, session.record))
    session.preview_target = (
        target_at(replace(point, over_blocking_panel=False), session.record) if point is not None else None
    )
    if session.validate_target is not None:
        validated = False
        try:
            session.feedback = session.validate_target(session.result.target)
            validated = True
        except _DRAG_ERRORS as exc:
            ignore_exception("WebDrag", exc, "failed to validate drag target", throttle_key="WebDrag:validation")
            return
        finally:
            if not validated and drag_store().active is session:
                finish_drag("cancelled", "validation_failed")
        if drag_store().active is not session:
            return
    if (
        session.result != previous
        or session.preview_target != previous_preview
        or session.feedback != previous_feedback
    ):
        old = previous_preview
        new = session.preview_target
        changed_area = (None if old is None else (old.window_pointer, old.area_pointer)) != (
            None if new is None else (new.window_pointer, new.area_pointer)
        )
        if changed_area:
            redraw(replace(previous, target=old))
        redraw(replace(session.result, target=new), force=changed_area)
        session.redraw_pending = new is not None


def _complete_from_event(session: DragSession, kind: str, value: str) -> None:
    if kind == "LEFTMOUSE" and value == "RELEASE" and session.mode == "release":
        finish_drag("dropped")
    elif kind == "LEFTMOUSE" and value == "PRESS" and session.mode == "click":
        begin_pointer_sequence(
            get_web_host_pointer_state(),
            owner=PointerSequenceOwner(kind=PointerSequenceOwnerKind.CONSUMED),
            button=WEB_POINTER_BUTTON_LEFT,
            click_count=1,
            down_x=0.0 if session.result.target is None else session.result.target.x,
            down_y=0.0 if session.result.target is None else session.result.target.y,
            web_down_delivered=False,
        )
        if session.validate_target is None or session.feedback is not None and session.feedback.allowed:
            finish_drag("dropped")


def _sample_release(session: DragSession, window_pointer: int, pressed: int | None, now: float) -> bool:
    sample = PointerButtonSample(window_pointer, now, pressed, True)
    buttons, session.release_confirmation = confirmed_pointer_buttons(
        WEB_POINTER_BUTTON_LEFT,
        sample=sample,
        protected_buttons=0,
        confirmation_buttons=WEB_POINTER_BUTTON_LEFT,
        previous=session.release_confirmation,
    )
    return buttons is not None and not buttons & WEB_POINTER_BUTTON_LEFT


def draw_drag_preview(area_key: WebHostAreaKey) -> None:
    session = drag_store().active
    if session is None:
        return
    owner_area = session.record.area_key
    if owner_area is None or owner_area.window_pointer != area_key.window_pointer:
        return
    try:
        pending = session.pending_window_point
        if pending is not None:
            from ...backend.viewport.drag_preview import current_context

            context = current_context()
            if context_window_pointer(context) != owner_area.window_pointer:
                return
            session.pending_window_point = None
            backend = BlenderWebHostEventBackend()
            _update_target(session, backend.area_point_from_event(context, _WindowMove(*pending)))
            if drag_store().active is not session:
                return
        target = session.preview_target or session.result.target
        if target is None or (target.window_pointer, target.area_pointer) != (
            area_key.window_pointer,
            area_key.area_pointer,
        ):
            return
        if target.region_pointer is not None:
            from ...backend.viewport.drag_preview import current_region_pointer

            if current_region_pointer() != target.region_pointer:
                return
        session.preview.draw(target.x, target.y, target.window_pointer)
        if session.feedback is not None:
            from ...backend.viewport.drag_preview import draw_feedback

            draw_feedback(session.feedback, target.x, target.y, target.window_pointer)
        session.redraw_pending = False
    except _DRAG_ERRORS as exc:
        _preview_failed(session, exc)


def _preview_failed(session: DragSession, exc: Exception) -> None:
    if drag_store().active is session:
        finish_drag("cancelled", "preview_failed")
    ignore_exception("WebDrag", exc, "failed to update drag preview", throttle_key="WebDrag:preview")
