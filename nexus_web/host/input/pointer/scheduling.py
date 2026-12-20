"""Display-paced delivery for captured Web and window-drag movement."""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic
from typing import Protocol

from ....runtime.input.protocol import WEB_POINTER_BUTTON_NONE
from ...draw_loop import boost_web_host_event_pump
from ...window.registry import WebHostAreaKey, WebWindowRegistry
from ..events.backend import BlenderWebHostEventBackend, WebHostEventBackend
from ..web_cursor import prepare_web_cursor_pointer, sync_active_web_cursor, sync_web_cursor_after_pointer
from .blender_events import (
    WebHostEventAreaPoint,
    numeric_event_attr,
    pointer_kind,
    pointer_modifiers,
    same_pointer_sample,
    timer_pointer_modifiers,
)
from .coalescing import (
    mark_web_pointer_move_dispatched,
    pending_web_pointer_move,
    pointer_move_capture_active,
    queue_latest_web_pointer_move,
    web_pointer_move_gate_open,
)
from .types import (
    PendingWebPointerMove,
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerPort,
    WebHostPointerState,
)


class PointerDispatcher(Protocol):
    def __call__(
        self,
        event: WebHostPointerEvent,
        *,
        registry: WebWindowRegistry | None = None,
        runtime: WebHostPointerPort | None = None,
        state: WebHostPointerState | None = None,
    ) -> WebHostPointerDispatchResult: ...


def event_requires_pointer_move_barrier(
    event_kind: WebHostPointerEventKind | None,
    *,
    event_type: str,
    event_value: str,
) -> bool:
    if event_kind not in {None, WebHostPointerEventKind.MOVE, WebHostPointerEventKind.UP}:
        return True
    return event_kind is None and (event_value in {"PRESS", "RELEASE"} or event_type == "TEXTINPUT")


def queue_raw_captured_web_move(
    event: object,
    *,
    event_type: str,
    event_value: str,
    state: WebHostPointerState,
) -> tuple[bool, WebHostAreaKey | None]:
    if pointer_kind(event_type, event_value) != WebHostPointerEventKind.MOVE:
        return (False, None)
    owner = state.active_owner
    if not pointer_move_capture_active(state):
        return (False, None)
    window_x = numeric_event_attr(event, "mouse_x")
    window_y = numeric_event_attr(event, "mouse_y")
    if window_x is None or window_y is None or owner is None:
        return (False, None)
    needs_redraw = queue_latest_web_pointer_move(
        state,
        window_x=window_x,
        window_y=window_y,
        modifiers=pointer_modifiers(event),
    )
    return (True, owner.area_key if needs_redraw else None)


def request_area_key_redraw(
    backend: WebHostEventBackend,
    area_key: WebHostAreaKey | None,
    *,
    state: WebHostPointerState | None = None,
) -> bool:
    if area_key is None:
        return False
    boost_web_host_event_pump()
    accepted = backend.request_area_redraw(area_key) is not False
    if state is not None and state.pending_web_move is not None and accepted:
        state.pending_web_move_redraw_requested = True
    return accepted


def _retry_pending_web_move_redraw(
    backend: WebHostEventBackend,
    state: WebHostPointerState,
    area_key: WebHostAreaKey | None,
) -> None:
    if pending_web_pointer_move(state) is not None and not state.pending_web_move_redraw_requested:
        request_area_key_redraw(backend, area_key, state=state)


def dispatch_captured_web_pointer_timer(
    context: object,
    event: object,
    *,
    backend: WebHostEventBackend,
    state: WebHostPointerState,
    pump_webui: Callable[[WebHostPointerState], int],
) -> tuple[bool, set[str]]:
    owner = state.active_owner
    if owner is None or not pointer_move_capture_active(state):
        return (False, {"PASS_THROUGH"})
    if not web_pointer_recovery_sample_due(state):
        _retry_pending_web_move_redraw(backend, state, owner.area_key)
        if owner.kind == PointerSequenceOwnerKind.WEB and pump_webui(state) > 0:
            sync_active_web_cursor()
            return (True, {"RUNNING_MODAL"})
        return (True, {"PASS_THROUGH"})
    area_point = backend.current_cursor_area_point(context)
    if (
        area_point is None
        or area_point.window_x is None
        or area_point.window_y is None
        or same_pointer_sample(state, area_point)
    ):
        _retry_pending_web_move_redraw(backend, state, owner.area_key)
        return (True, {"PASS_THROUGH"})
    needs_redraw = queue_latest_web_pointer_move(
        state,
        window_x=area_point.window_x,
        window_y=area_point.window_y,
        modifiers=timer_pointer_modifiers(event, state),
    )
    if needs_redraw:
        request_area_key_redraw(backend, owner.area_key, state=state)
    return (True, {"RUNNING_MODAL"})


def web_pointer_recovery_sample_due(state: WebHostPointerState) -> bool:
    owner = state.active_owner
    if owner is None or owner.area_key is None:
        return False
    from ....backend import current_display_refresh_hz

    refresh_hz = current_display_refresh_hz(window_pointer=owner.area_key.window_pointer)
    target = 60.0 if refresh_hz is None else min(144.0, max(1.0, float(refresh_hz)))
    return monotonic() - state.last_raw_web_move_monotonic >= 1.0 / target


def flush_final_web_pointer_release(
    context: object,
    event: object,
    *,
    event_kind: WebHostPointerEventKind,
    point: WebHostEventAreaPoint,
    backend: WebHostEventBackend,
    state: WebHostPointerState,
    dispatcher: PointerDispatcher,
) -> None:
    owner = state.active_owner
    if (
        event_kind != WebHostPointerEventKind.UP
        or owner is None
        or not pointer_move_capture_active(state)
        or point.window_x is None
        or point.window_y is None
    ):
        return
    queue_latest_web_pointer_move(
        state,
        window_x=point.window_x,
        window_y=point.window_y,
        modifiers=pointer_modifiers(event),
    )
    flush_pending_web_pointer_move(
        context,
        backend=backend,
        state=state,
        force=True,
        dispatcher=dispatcher,
    )


def flush_pending_web_pointer_ordering_barrier(
    state: WebHostPointerState,
    *,
    registry: WebWindowRegistry | None = None,
) -> WebHostPointerDispatchResult | None:
    """Flush captured movement before a direct ordered Host input command."""

    pending = pending_web_pointer_move(state)
    if pending is None or pending.owner.area_key is None:
        return None
    from ..events.pointer_adapter import flush_pending_web_pointer_move_for_draw

    return flush_pending_web_pointer_move_for_draw(
        area_key=pending.owner.area_key,
        display_refresh_hz=None,
        registry=registry,
        state=state,
        force=True,
    )


def flush_pending_web_pointer_move(
    context: object,
    *,
    dispatcher: PointerDispatcher,
    backend: WebHostEventBackend | None = None,
    registry: WebWindowRegistry | None = None,
    pointer_runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState,
    area_key: WebHostAreaKey | None = None,
    display_refresh_hz: float | None = None,
    force: bool = False,
) -> WebHostPointerDispatchResult | None:
    pending = pending_web_pointer_move(state)
    if pending is None or pending.owner.area_key is None:
        return None
    if area_key is not None and area_key != pending.owner.area_key:
        return None
    active_backend = BlenderWebHostEventBackend() if backend is None else backend
    refresh_hz = _display_refresh_hz(display_refresh_hz, pending.owner.area_key)
    if not force and not web_pointer_move_gate_open(state, display_refresh_hz=refresh_hz):
        state.pending_web_move_redraw_requested = False
        return None
    local = active_backend.area_local_point(
        context,
        area_key=pending.owner.area_key,
        window_x=pending.window_x,
        window_y=pending.window_y,
    )
    if local is None:
        state.pending_web_move_redraw_requested = False
        return None
    host_event = _pending_host_event(pending, local=local, force=force)
    host_event = prepare_web_cursor_pointer(context, host_event, state)
    result = _dispatch_pending(
        dispatcher,
        host_event,
        registry=registry,
        pointer_runtime=pointer_runtime,
        state=state,
    )
    if not bool(getattr(result, "failed", False)):
        mark_web_pointer_move_dispatched(
            state,
            pending,
            display_refresh_hz=refresh_hz,
            advance_display_phase=not force,
        )
    else:
        state.pending_web_move_redraw_requested = False
    sync_web_cursor_after_pointer(result, state)
    return result


def _display_refresh_hz(candidate: float | None, area_key: WebHostAreaKey) -> float | None:
    if candidate is not None:
        return candidate
    from ....backend import current_display_refresh_hz

    return current_display_refresh_hz(window_pointer=area_key.window_pointer)


def _pending_host_event(
    pending: PendingWebPointerMove,
    *,
    local: tuple[float, float],
    force: bool,
) -> WebHostPointerEvent:
    if pending.owner.area_key is None:
        raise TypeError("pending Web pointer move is invalid")
    return WebHostPointerEvent(
        kind=WebHostPointerEventKind.MOVE,
        area_key=pending.owner.area_key,
        x=local[0],
        y=local[1],
        button=WEB_POINTER_BUTTON_NONE,
        modifiers=pending.modifiers,
        window_x=pending.window_x,
        window_y=pending.window_y,
        owner_x=local[0],
        owner_y=local[1],
        delivery_barrier=force,
    )


def _dispatch_pending(
    dispatcher: PointerDispatcher,
    event: WebHostPointerEvent,
    *,
    registry: WebWindowRegistry | None,
    pointer_runtime: WebHostPointerPort | None,
    state: WebHostPointerState,
) -> WebHostPointerDispatchResult:
    if registry is None and pointer_runtime is None:
        return dispatcher(event)
    return dispatcher(event, registry=registry, runtime=pointer_runtime, state=state)


__all__ = [
    "PointerDispatcher",
    "dispatch_captured_web_pointer_timer",
    "event_requires_pointer_move_barrier",
    "flush_final_web_pointer_release",
    "flush_pending_web_pointer_move",
    "flush_pending_web_pointer_ordering_barrier",
    "queue_raw_captured_web_move",
    "request_area_key_redraw",
    "web_pointer_recovery_sample_due",
]
