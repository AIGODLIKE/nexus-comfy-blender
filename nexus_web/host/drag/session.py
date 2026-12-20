"""Single-owner image drag lifecycle, shared by every embedded framework copy."""

from __future__ import annotations

import math
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic
from typing import Literal, Protocol, cast
from uuid import uuid4

from ...contracts.drag import WebDragFeedback, WebDragPreview, WebDragState, WebDragTarget, WebDragValidator
from ...contracts.thread_affinity import assert_main_thread
from ...identity.resolution import shared_namespace
from ...runtime.input.protocol import WEB_POINTER_BUTTON_LEFT
from ...sharing import get_or_create_owned_state
from ..input.events.backend import BlenderWebHostEventBackend
from ..input.pointer.blender_events import WebHostEventAreaPoint
from ..input.pointer.button_sampling import PointerReleaseConfirmation
from ..input.pointer.state import get_web_host_pointer_state
from ..window.registry import WebWindowRecord, get_web_window_registry


class PreviewPort(Protocol):
    def draw(self, x: float, y: float, window_pointer: int) -> None: ...
    def close(self) -> None: ...


@dataclass(slots=True)
class DragSession:
    client_instance_id: str
    record: WebWindowRecord
    mode: Literal["release", "click"]
    preview: PreviewPort
    result: WebDragState
    release_confirmation: PointerReleaseConfirmation | None = None
    pending_window_point: tuple[float, float] | None = None
    last_move_at: float = 0.0
    redraw_pending: bool = False
    hide_source: bool = False
    validate_target: WebDragValidator | None = None
    feedback: WebDragFeedback | None = None
    preview_target: WebDragTarget | None = None


def _empty_results() -> dict[str, WebDragState]:
    return {}


@dataclass(slots=True)
class DragStore:
    active: DragSession | None = None
    results: dict[str, WebDragState] = field(default_factory=_empty_results)
    settling: tuple[int, str] | None = None


def drag_store() -> DragStore:
    value = cast(
        object,
        get_or_create_owned_state(
            namespace=shared_namespace("host"),
            name="image_drag",
            state_kind="host.image_drag",
            state_abi=1,
            factory=DragStore,
        ),
    )
    if not isinstance(value, DragStore):
        raise RuntimeError("Nexus Web drag state belongs to an incompatible provider.")
    return value


def validate_preview(preview: WebDragPreview) -> None:
    if not isinstance(cast(object, preview.path), (str, Path)) or not str(preview.path):
        raise ValueError("Drag preview requires a local image path.")
    if len(preview.size) != 2 or len(preview.offset) != 2:
        raise ValueError("Drag preview size and offset require two values.")
    values = (*preview.size, *preview.offset, preview.opacity)
    if any(
        isinstance(value, bool) or not isinstance(cast(object, value), (int, float)) or not math.isfinite(value)
        for value in values
    ):
        raise ValueError("Drag preview values must be finite numbers.")
    if min(preview.size) <= 0 or not 0 <= preview.opacity <= 1:
        raise ValueError("Drag preview size must be positive and opacity between zero and one.")


def _require_source_press(plugin_id: str, window_key: str, buttons: int | None) -> None:
    pointer = get_web_host_pointer_state()
    owner = pointer.active_owner
    if (
        owner is None
        or owner.window_key != (plugin_id, window_key)
        or WEB_POINTER_BUTTON_LEFT not in pointer.active_presses
        or buttons is not None
        and not buttons & WEB_POINTER_BUTTON_LEFT
    ):
        raise RuntimeError("The starting left-button press has already ended.")


def _require_source_window(plugin_id: str, client_key: str, window_key: str) -> WebWindowRecord:
    record = get_web_window_registry().get(plugin_id=plugin_id, window_key=window_key)
    if (
        record is None
        or record.client_key != client_key
        or record.area_key is None
        or record.session_id is None
        or record.hidden
    ):
        raise ValueError("Drag requires a visible live window owned by this client.")
    return record


def _starting_point(record: WebWindowRecord, mode: str) -> WebHostEventAreaPoint:
    from ...backend.viewport.drag_preview import current_context

    backend = BlenderWebHostEventBackend()
    context = current_context()
    point = backend.current_cursor_area_point(context)
    if mode == "release":
        _require_source_press(record.plugin_id, record.window_key, backend.current_pressed_pointer_buttons(context))
    area_key = record.area_key
    assert area_key is not None
    if point is None or point.area_key is None or point.area_key.window_pointer != area_key.window_pointer:
        raise RuntimeError("The cursor must be inside the owning Blender window.")
    return point


def begin_drag(
    *,
    client_instance_id: str,
    plugin_id: str,
    client_key: str,
    window_key: str,
    preview: WebDragPreview,
    mode: str,
    hide_source: bool = False,
    validate_target: WebDragValidator | None = None,
) -> WebDragState:
    assert_main_thread("WebDrag", "begin_drag")
    if mode not in {"release", "click"}:
        raise ValueError("Drag mode must be release or click.")
    if (hide_source or validate_target is not None) and mode != "click":
        raise ValueError("Hidden-source placement and target validation require click mode.")
    validate_preview(preview)
    record = _require_source_window(plugin_id, client_key, window_key)
    area_key = record.area_key
    assert area_key is not None
    store = drag_store()
    if store.active is not None:
        raise RuntimeError("Another drag is already active.")
    from ...backend.viewport.drag_preview import DragPreview
    from ...backend.viewport.draw import tag_bindable_redraw
    from ..input.cleanup import blur_all_web_host_input
    from .targets import target_at

    point = _starting_point(record, mode)
    result = WebDragState(uuid4().hex, "dragging", None)
    session = DragSession(
        client_instance_id,
        record,
        cast(Literal["release", "click"], mode),
        DragPreview(preview),
        result,
        validate_target=validate_target,
    )
    with ExitStack() as rollback:
        rollback.callback(_abort_start, store, session)
        store.active = session
        settlement = blur_all_web_host_input()
        if settlement.pointer_result.failed:
            raise RuntimeError("Could not release the previous Web pointer interaction.")
        if store.active is not session:
            raise RuntimeError("The drag ended while releasing the previous pointer interaction.")
        if hide_source:
            session.record = get_web_window_registry().set_hidden(record, True)
            session.hide_source = True
            tag_bindable_redraw(area_keys=((area_key.window_pointer, area_key.area_pointer),), force=True)
        session.preview_target = target_at(point, session.record)
        session.result = replace(result, target=session.preview_target)
        if validate_target is not None:
            session.feedback = validate_target(session.result.target)
            if store.active is not session:
                raise RuntimeError("The drag ended during target validation.")
        redraw(session.result)
        session.last_move_at = monotonic()
        store.results.pop(client_instance_id, None)
        rollback.pop_all()
        return session.result


def _abort_start(store: DragStore, session: DragSession) -> None:
    if store.active is not session:
        return
    store.active = None
    try:
        if session.hide_source:
            _restore_source(session.record, refit=False)
    finally:
        session.preview.close()


def _restore_source(record: WebWindowRecord, *, refit: bool) -> None:
    from ...backend.viewport.draw import tag_bindable_redraw
    from ..window.visibility import restore_window

    store = drag_store()
    active = store.active
    if active is not None and active.record.session_id == record.session_id:
        return
    try:
        if refit:
            restore_window(record)
    finally:
        registry = get_web_window_registry()
        current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
        if (
            store.active is active
            and current is not None
            and current.session_id == record.session_id
            and current.hidden
        ):
            registry.set_hidden(current, False)
            tag_bindable_redraw(area_keys=None, force=True)


def redraw(result: WebDragState, *, force: bool = True) -> None:
    target = result.target
    if target is not None:
        from ...backend.viewport.draw import tag_bindable_redraw

        tag_bindable_redraw(area_keys=((target.window_pointer, target.area_pointer),), force=force)


def finish_drag(phase: Literal["dropped", "cancelled"], reason: str = "") -> WebDragState | None:
    store = drag_store()
    session = store.active
    if session is None:
        return None
    result = replace(session.result, phase=phase, reason=reason)
    store.active = None
    store.results[session.client_instance_id] = result
    with ExitStack() as cleanup:
        if phase == "cancelled" and session.hide_source and reason not in {"window_closed", "client_disposed"}:
            cleanup.callback(_restore_source, session.record, refit=True)
        cleanup.callback(redraw, replace(result, target=session.preview_target))
        session.preview.close()
    return result


def drag_state(client_instance_id: str, drag_id: str) -> WebDragState | None:
    assert_main_thread("WebDrag", "drag_state")
    store = drag_store()
    session = store.active
    if session is not None and session.client_instance_id == client_instance_id:
        if session.result.drag_id == drag_id:
            return session.result
    result = store.results.get(client_instance_id)
    return result if result is not None and result.drag_id == drag_id else None


def cancel_drag(client_instance_id: str, drag_id: str) -> WebDragState | None:
    assert_main_thread("WebDrag", "cancel_drag")
    session = drag_store().active
    if session is not None and session.client_instance_id == client_instance_id and session.result.drag_id == drag_id:
        return finish_drag("cancelled", "cancelled_by_plugin")
    return drag_state(client_instance_id, drag_id)


def cancel_for_record(record: WebWindowRecord) -> None:
    session = drag_store().active
    if session is not None and session.record.session_id == record.session_id:
        finish_drag("cancelled", "window_closed")


def release_client(client_instance_id: str) -> None:
    store = drag_store()
    session = store.active
    if session is not None and session.client_instance_id == client_instance_id:
        finish_drag("cancelled", "client_disposed")
    store.results.pop(client_instance_id, None)


def sampling_active(window_pointer: int) -> bool:
    session = drag_store().active
    return (
        session is not None
        and session.record.area_key is not None
        and session.record.area_key.window_pointer == window_pointer
    )
