"""Blender pointer-event adaptation for the formal Web host."""

from __future__ import annotations

from dataclasses import dataclass, replace
from time import monotonic

from ....contracts.errors import ignore_exception
from ....runtime.input.blender_window import context_window_pointer
from ....runtime.input.protocol import WEB_POINTER_BUTTON_LEFT, WEB_POINTER_BUTTON_NONE
from ...draw_loop import boost_web_host_event_pump
from ...draw_loop.event_pump import pump_web_host_events as _pump_web_host_events
from ...window.registry import WebHostAreaKey, WebWindowRegistry
from ..pointer import (
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerPort,
    WebHostPointerState,
    dispatch_web_host_pointer_event,
    get_web_host_pointer_state,
)
from ..pointer.blender_events import (
    WebHostEventAreaPoint,
    blender_pointer_event,
    captured_release_area_point,
    fallback_pointer_area_point,
    pointer_button,
    pointer_kind,
    pointer_sample_session_ids,
    pointer_sampling_active,
    same_pointer_sample,
    timer_pointer_modifiers,
    track_blender_ui_exit,
)
from ..pointer.button_sampling import (
    PointerButtonSample as _PointerButtonSample,
)
from ..pointer.button_sampling import (
    PointerReleaseConfirmation as _PointerReleaseConfirmation,
)
from ..pointer.button_sampling import (
    confirmed_pointer_buttons,
    sample_pointer_buttons,
)
from ..pointer.coalescing import pointer_move_capture_active, queue_latest_web_pointer_move
from ..pointer.scheduling import (
    dispatch_captured_web_pointer_timer,
    event_requires_pointer_move_barrier,
    flush_final_web_pointer_release,
    queue_raw_captured_web_move,
    request_area_key_redraw,
)
from ..pointer.scheduling import (
    flush_pending_web_pointer_move as _flush_pending_web_pointer_move,
)
from ..pointer.transactions import finish_pointer_press
from ..web_cursor import (
    prepare_web_cursor_pointer,
    sync_active_web_cursor,
    sync_web_cursor_after_pointer,
)
from .backend import WebHostEventBackend

_PASS_THROUGH_RESULT = {"PASS_THROUGH"}
_CONSUMED_RESULT = {"RUNNING_MODAL"}
_POINTER_EVENT_READBACK_RETRY_DELAY_SECONDS = 0.001
_POINTER_BUTTON_SAMPLE_CACHE_SECONDS = 0.008
_pointer_readback_retry_registered = False
_pointer_button_sample_cache: _PointerButtonSample | None = None
_pointer_release_confirmation: _PointerReleaseConfirmation | None = None


def clear_pointer_button_sample_cache() -> None:
    global _pointer_button_sample_cache, _pointer_release_confirmation

    _pointer_button_sample_cache = None
    _pointer_release_confirmation = None


@dataclass(frozen=True, slots=True)
class _PointerEventDispatch:
    operator_result: set[str]
    web_handled: bool
    pointer_result: WebHostPointerDispatchResult
    should_raise_layer: bool = False


def dispatch_pointer_move_fast_path(
    context: object,
    event: object,
    *,
    event_type: str,
    event_value: str,
    backend: WebHostEventBackend,
    state: WebHostPointerState,
) -> set[str] | None:
    """Route redundant movement before resolving any editor geometry."""

    if event_type not in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}:
        return None
    owner = state.active_owner
    if owner is not None and owner.area_key is not None:
        window_pointer = context_window_pointer(context)
        if window_pointer > 0 and window_pointer != owner.area_key.window_pointer:
            return _PASS_THROUGH_RESULT
    handled, redraw_area = queue_raw_captured_web_move(
        event, event_type=event_type, event_value=event_value, state=state
    )
    if handled:
        request_area_key_redraw(backend, redraw_area, state=state)
        return _CONSUMED_RESULT
    if event_type == "INBETWEEN_MOUSEMOVE":
        if owner is None or owner.kind == PointerSequenceOwnerKind.BLENDER:
            # Blender keeps the latest MOUSEMOVE before every ordered input event.
            return _PASS_THROUGH_RESULT
        if owner.kind == PointerSequenceOwnerKind.CONSUMED:
            return _CONSUMED_RESULT
    return None


def is_web_host_pointer_sampling_active(window_pointer: int) -> bool:
    """Return whether this Blender window owns the active pointer sample timer."""

    from ...drag.session import sampling_active

    if sampling_active(window_pointer):
        return True
    state = get_web_host_pointer_state()
    owner = state.active_owner
    return (
        pointer_sampling_active(state)
        and owner is not None
        and owner.area_key is not None
        and owner.area_key.window_pointer == int(window_pointer)
    )


def dispatch_pointer_timer_sample(
    context: object,
    event: object,
    *,
    backend: WebHostEventBackend,
) -> set[str] | None:
    state = get_web_host_pointer_state()
    reconciliation = _reconcile_pointer_state(context, backend=backend, use_cache=True)
    if reconciliation is not None:
        _pump_pointer_reconciliation(reconciliation)
    if not pointer_sampling_active(state):
        if reconciliation is not None:
            return _CONSUMED_RESULT
        return None
    captured_web, captured_result = dispatch_captured_web_pointer_timer(
        context,
        event,
        backend=backend,
        state=state,
        pump_webui=_pump_pointer_sample_webui_events,
    )
    if captured_web:
        return captured_result
    area_point = backend.current_cursor_area_point(context)
    if area_point is None or area_point.area_key is None:
        return None
    if same_pointer_sample(state, area_point):
        pumped_messages = _pump_pointer_sample_webui_events(state)
        sync_active_web_cursor()
        if pumped_messages > 0:
            backend.request_area_redraw(area_point.area_key)
            return _CONSUMED_RESULT
        return _PASS_THROUGH_RESULT
    owner_point = _owner_area_point(context, backend, area_point, state)
    host_event = WebHostPointerEvent(
        kind=WebHostPointerEventKind.MOVE,
        area_key=area_point.area_key,
        x=area_point.x,
        y=area_point.y,
        button=WEB_POINTER_BUTTON_NONE,
        modifiers=timer_pointer_modifiers(event, state),
        over_blocking_panel=area_point.over_blocking_panel,
        window_x=area_point.window_x,
        window_y=area_point.window_y,
        owner_x=None if owner_point is None else owner_point[0],
        owner_y=None if owner_point is None else owner_point[1],
    )
    host_event = prepare_web_cursor_pointer(context, host_event, state)
    result = dispatch_web_host_pointer_event(host_event)
    request_event_redraw(backend, area_point)
    if not result.passed_through:
        _pump_pointer_sample_webui_events(state)
    sync_web_cursor_after_pointer(result, state)
    if result.passed_through:
        return _PASS_THROUGH_RESULT
    return _CONSUMED_RESULT


def _owner_area_point(
    context: object,
    backend: WebHostEventBackend,
    point: WebHostEventAreaPoint,
    state: WebHostPointerState,
) -> tuple[float, float] | None:
    owner = state.active_owner
    if owner is None or owner.area_key is None:
        return None
    if owner.area_key == point.area_key:
        return (float(point.x), float(point.y))
    if point.window_x is None or point.window_y is None:
        return None
    return backend.area_local_point(
        context,
        area_key=owner.area_key,
        window_x=point.window_x,
        window_y=point.window_y,
    )


def _pump_pointer_sample_webui_events(state: WebHostPointerState) -> int:
    session_ids = pointer_sample_session_ids(state)
    if not session_ids:
        return 0
    try:
        result = _pump_web_host_events(session_ids=session_ids)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostEvents",
            exc,
            "failed to pump WebUI events during pointer sample",
            throttle_key="WebHostEvents:pointer_sample_pump",
        )
        return 0
    if result.pumped_messages > 0:
        boost_web_host_event_pump()
    return result.pumped_messages


def pump_pointer_webui_events_after_pointer_dispatch(state: WebHostPointerState) -> int:
    if not pointer_sample_session_ids(state):
        return 0
    pumped_messages = _pump_pointer_sample_webui_events(state)
    if pumped_messages <= 0:
        _schedule_pointer_readback_retry()
    return pumped_messages


def _schedule_pointer_readback_retry() -> None:
    global _pointer_readback_retry_registered

    if _pointer_readback_retry_registered:
        return
    from ....backend import register_timer

    try:
        register_timer(
            _pointer_readback_retry_tick,
            first_interval=_POINTER_EVENT_READBACK_RETRY_DELAY_SECONDS,
            persistent=False,
        )
    except RuntimeError as exc:
        ignore_exception(
            "WebHostEvents",
            exc,
            "failed to schedule deferred WebUI pointer readback",
            throttle_key="WebHostEvents:pointer_readback_retry_timer",
        )
        return
    _pointer_readback_retry_registered = True


def _pointer_readback_retry_tick() -> float | None:
    global _pointer_readback_retry_registered

    _pointer_readback_retry_registered = False
    _pump_pointer_sample_webui_events(get_web_host_pointer_state())
    sync_active_web_cursor()
    return None


def request_event_redraw(backend: WebHostEventBackend, area_point: WebHostEventAreaPoint | None) -> None:
    # Input-driven redraw avoids waiting for the slow pump timer.
    if area_point is None or area_point.area_key is None:
        return
    boost_web_host_event_pump()
    backend.request_area_redraw(area_point.area_key)


def flush_pending_web_pointer_move(
    context: object,
    *,
    backend: WebHostEventBackend | None = None,
    registry: WebWindowRegistry | None = None,
    pointer_runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
    area_key: WebHostAreaKey | None = None,
    display_refresh_hz: float | None = None,
    force: bool = False,
) -> WebHostPointerDispatchResult | None:
    """Dispatch at most one latest captured Web move."""

    active_state = get_web_host_pointer_state() if state is None else state
    return _flush_pending_web_pointer_move(
        context,
        dispatcher=dispatch_web_host_pointer_event,
        backend=backend,
        registry=registry,
        pointer_runtime=pointer_runtime,
        state=active_state,
        area_key=area_key,
        display_refresh_hz=display_refresh_hz,
        force=force,
    )


def flush_pending_web_pointer_move_for_draw(
    *,
    area_key: WebHostAreaKey,
    display_refresh_hz: float | None,
    registry: WebWindowRegistry | None = None,
    pointer_runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
    force: bool = False,
) -> WebHostPointerDispatchResult | None:
    """Flush a pending move at the start of its owning Blender draw callback."""

    from ....backend import environment

    module = environment.load_bpy_module()
    if module is None:
        return None
    return flush_pending_web_pointer_move(
        getattr(module, "context", None),
        registry=registry,
        pointer_runtime=pointer_runtime,
        state=state,
        area_key=area_key,
        display_refresh_hz=display_refresh_hz,
        force=force,
    )


def dispatch_pointer_event(
    context: object,
    event: object,
    *,
    backend: WebHostEventBackend,
    area_point: WebHostEventAreaPoint | None,
    event_type: str,
    event_value: str,
) -> _PointerEventDispatch | None:
    event_kind = pointer_kind(event_type, event_value)
    if event_kind is None:
        return None
    state = get_web_host_pointer_state()
    _settle_previous_blender_release(event, event_kind, event_type=event_type, state=state)
    protected_buttons = pointer_button(event_type) if event_kind == WebHostPointerEventKind.UP else 0
    reconciliation = _reconcile_pointer_state(
        context,
        backend=backend,
        protected_buttons=protected_buttons,
        use_cache=event_kind == WebHostPointerEventKind.MOVE,
    )
    if reconciliation is not None:
        _pump_pointer_reconciliation(reconciliation)
    reconciled = reconciliation is not None
    point = captured_release_area_point(context, backend, area_point, event_kind, state)
    if point is None:
        point = fallback_pointer_area_point(event, event_kind=event_kind, state=state)
        if point is None:
            return None
    if (
        event_kind == WebHostPointerEventKind.MOVE
        and state.active_owner is None
        and state.last_over_blocking_panel
        and state.last_area_key == point.area_key
    ):
        point = replace(point, previous_area_key=state.last_area_key, previous_over_blocking_panel=True)
    flush_final_web_pointer_release(
        context,
        event,
        event_kind=event_kind,
        point=point,
        backend=backend,
        state=state,
        dispatcher=dispatch_web_host_pointer_event,
    )
    owner_point = _owner_area_point(context, backend, point, state)
    host_event = blender_pointer_event(
        context,
        event,
        event_kind=event_kind,
        event_type=event_type,
        event_value=event_value,
        point=point,
        owner_point=owner_point,
    )
    host_event = prepare_web_cursor_pointer(context, host_event, state)
    result = dispatch_web_host_pointer_event(host_event)
    pass_blender_ui_move = track_blender_ui_exit(
        event_type=event_type,
        point=point,
        state=state,
        web_handled=not result.passed_through,
    )
    if result.passed_through:
        return _PointerEventDispatch(
            operator_result=_PASS_THROUGH_RESULT,
            web_handled=reconciled,
            pointer_result=result,
        )
    # Match Core: only a consumed left-button target hit raises the Web layer.
    should_raise_layer = (
        event_kind == WebHostPointerEventKind.DOWN
        and host_event.button == WEB_POINTER_BUTTON_LEFT
        and result.target is not None
    )
    if pass_blender_ui_move:
        return _PointerEventDispatch(
            operator_result=_PASS_THROUGH_RESULT,
            web_handled=True,
            pointer_result=result,
        )
    return _PointerEventDispatch(
        operator_result=_CONSUMED_RESULT,
        web_handled=True,
        pointer_result=result,
        should_raise_layer=should_raise_layer,
    )


def _settle_previous_blender_release(
    event: object,
    kind: WebHostPointerEventKind,
    *,
    event_type: str,
    state: WebHostPointerState,
) -> None:
    owner = state.active_owner
    if kind != WebHostPointerEventKind.DOWN or owner is None or owner.kind != PointerSequenceOwnerKind.BLENDER:
        return
    # A modal tool may have swallowed the last release. The native sample now
    # sees the new press, so use Blender's preceding event to distinguish them.
    if getattr(event, "type_prev", None) == event_type and getattr(event, "value_prev", None) == "RELEASE":
        button = pointer_button(event_type)
        if button in state.active_presses:
            finish_pointer_press(state, button=button)


def _reconcile_pointer_state(
    context: object,
    *,
    backend: WebHostEventBackend,
    protected_buttons: int = 0,
    use_cache: bool,
) -> WebHostPointerDispatchResult | None:
    state = get_web_host_pointer_state()
    before = state.physical_buttons
    if before == 0:
        clear_pointer_button_sample_cache()
        return None
    sample = _sample_pressed_pointer_buttons(context, backend=backend, use_cache=use_cache)
    owner = state.active_owner
    confirmation_buttons = (
        before
        if owner is not None
        and owner.kind
        in {PointerSequenceOwnerKind.WEB, PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}
        else 0
    )
    observed = _confirmed_pressed_pointer_buttons(
        before,
        sample=sample,
        protected_buttons=protected_buttons,
        confirmation_buttons=confirmation_buttons,
    )
    if observed is None:
        return None
    released = before & ~int(observed) & ~int(protected_buttons)
    if released and pointer_move_capture_active(state):
        sampled = backend.current_cursor_area_point(context)
        if sampled is not None and sampled.window_x is not None and sampled.window_y is not None:
            queue_latest_web_pointer_move(
                state,
                window_x=sampled.window_x,
                window_y=sampled.window_y,
                modifiers=state.last_modifiers,
            )
        flush_pending_web_pointer_move(context, backend=backend, force=True)
    from ..pointer import reconcile_released_pointer_buttons

    result = reconcile_released_pointer_buttons(
        observed,
        protected_buttons=protected_buttons,
        state=state,
    )
    changed = state.physical_buttons != before or bool(result.commands) or bool(result.helper_results)
    return result if changed else None


def _pump_pointer_reconciliation(result: WebHostPointerDispatchResult) -> None:
    target = result.target
    if target is not None and result.commands:
        try:
            pumped = _pump_web_host_events(session_ids=(target.session.session_id,))
        except RuntimeError as exc:
            ignore_exception(
                "WebHostEvents",
                exc,
                "failed to pump WebUI events after pointer-state reconciliation",
                throttle_key="WebHostEvents:pointer_reconciliation_pump",
            )
        else:
            if pumped.pumped_messages > 0:
                boost_web_host_event_pump()
    sync_web_cursor_after_pointer(result, get_web_host_pointer_state())


def _sample_pressed_pointer_buttons(
    context: object,
    *,
    backend: WebHostEventBackend,
    use_cache: bool,
) -> _PointerButtonSample:
    global _pointer_button_sample_cache

    sample, _pointer_button_sample_cache = sample_pointer_buttons(
        context,
        read_buttons=lambda: backend.current_pressed_pointer_buttons(context),
        cached=_pointer_button_sample_cache,
        use_cache=use_cache,
        sampled_at=monotonic(),
        cache_seconds=_POINTER_BUTTON_SAMPLE_CACHE_SECONDS,
    )
    return sample


def _confirmed_pressed_pointer_buttons(
    before: int,
    *,
    sample: _PointerButtonSample,
    protected_buttons: int,
    confirmation_buttons: int,
) -> int | None:
    """Require two fresh negative observations before synthesizing a release."""

    global _pointer_release_confirmation

    observed, _pointer_release_confirmation = confirmed_pointer_buttons(
        before,
        sample=sample,
        protected_buttons=protected_buttons,
        confirmation_buttons=confirmation_buttons,
        previous=_pointer_release_confirmation,
    )
    return observed


def deactivate_pointer_window(context: object, *, backend: WebHostEventBackend) -> None:
    """Settle pointer adaptation state before global input deactivation."""

    clear_pointer_button_sample_cache()
    state = get_web_host_pointer_state()
    owner = state.active_owner
    if owner is not None and owner.kind == PointerSequenceOwnerKind.WEB:
        sampled = backend.current_cursor_area_point(context)
        if sampled is not None and sampled.window_x is not None and sampled.window_y is not None:
            queue_latest_web_pointer_move(
                state,
                window_x=sampled.window_x,
                window_y=sampled.window_y,
                modifiers=state.last_modifiers,
            )
        flush_pending_web_pointer_move(context, backend=backend, force=True)


__all__ = [
    "clear_pointer_button_sample_cache",
    "deactivate_pointer_window",
    "dispatch_pointer_event",
    "dispatch_pointer_move_fast_path",
    "dispatch_pointer_timer_sample",
    "event_requires_pointer_move_barrier",
    "flush_pending_web_pointer_move",
    "flush_pending_web_pointer_move_for_draw",
    "get_web_host_pointer_state",
    "is_web_host_pointer_sampling_active",
    "pointer_kind",
    "pump_pointer_webui_events_after_pointer_dispatch",
    "queue_raw_captured_web_move",
    "request_area_key_redraw",
    "request_event_redraw",
    "sync_web_cursor_after_pointer",
]
