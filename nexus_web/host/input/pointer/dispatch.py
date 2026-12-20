"""Pointer-sequence dispatch for the formal Web host."""

from __future__ import annotations

from ....contracts.availability import WebHelperProcessInfo
from ....runtime.input.protocol import WEB_POINTER_BUTTON_LEFT, WEB_POINTER_BUTTON_NONE, WebPointerInputCommand
from ....runtime.input.router import WebPointerOwner, decide_web_pointer_owner
from ...window.registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .clicks import clear_click_candidate, remember_completed_web_click, resolve_web_click_event
from .commands import command_for_event, event_button
from .drag import (
    flush_active_window_drag_geometry,
    helper_result_tuple,
    moved_window_drag_result,
    unchanged_window_drag_result,
)
from .focus import focus_pointer_hit
from .hit import active_owner_hit, hit_test_web_host_pointer, owner_record
from .hover import leave_hovered_session
from .resize import arm_window_resize, moved_window_resize_result
from .runtime import GatewayWebHostPointerPort, dispatch_pointer_command, sync_helper_surface_geometry
from .settlement import settle_active_web_host_pointer
from .state import get_web_host_pointer_state, record_key
from .transactions import (
    arm_window_drag,
    begin_pointer_sequence,
    finish_pointer_press,
    mark_web_down_delivered,
    record_pointer_press,
    update_window_drag_phase,
)
from .types import (
    LeaveDispatch,
    PointerDispatchContext,
    PointerDragPhase,
    PointerSequenceOwner,
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
)


def blur_web_host_window_focus(
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
) -> WebHostPointerDispatchResult:
    """Settle Web pointer ownership and clear Web input focus."""

    from ..cleanup import blur_all_web_host_input

    return blur_all_web_host_input(registry=registry, pointer_runtime=runtime, state=state).pointer_result


def dispatch_web_host_pointer_event(
    event: WebHostPointerEvent,
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
) -> WebHostPointerDispatchResult:
    """Route one event by the owner selected on the first physical press."""

    ctx = _resolve_context(registry, runtime, state)
    ctx.state.remember_event(event)
    if event.kind == WebHostPointerEventKind.BLUR:
        return blur_web_host_window_focus(registry=ctx.registry, runtime=ctx.runtime, state=ctx.state)
    if event.kind == WebHostPointerEventKind.CAPTURE_RELEASE:
        return settle_active_web_host_pointer(registry=ctx.registry, runtime=ctx.runtime, state=ctx.state)
    if event.kind == WebHostPointerEventKind.WHEEL:
        clear_click_candidate(ctx.state)
    if ctx.state.active_owner is not None:
        return _dispatch_owned_event(event, ctx)
    return _dispatch_unowned_event(event, ctx)


def _resolve_context(
    registry: WebWindowRegistry | None,
    runtime: WebHostPointerPort | None,
    state: WebHostPointerState | None,
) -> PointerDispatchContext:
    return PointerDispatchContext(
        registry=get_web_window_registry() if registry is None else registry,
        runtime=GatewayWebHostPointerPort() if runtime is None else runtime,
        state=get_web_host_pointer_state() if state is None else state,
    )


def _dispatch_owned_event(event: WebHostPointerEvent, ctx: PointerDispatchContext) -> WebHostPointerDispatchResult:
    owner = ctx.state.active_owner
    if owner is None:
        return _dispatch_unowned_event(event, ctx)
    if owner.kind == PointerSequenceOwnerKind.BLENDER:
        return _dispatch_passthrough_sequence(event, ctx)
    if owner.kind == PointerSequenceOwnerKind.CONSUMED:
        return _dispatch_consumed_sequence(event, ctx)
    if owner.kind in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}:
        return _dispatch_window_drag_sequence(event, ctx)
    return _dispatch_web_sequence(event, ctx)


def _dispatch_passthrough_sequence(
    event: WebHostPointerEvent,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    button = event_button(event)
    if event.kind == WebHostPointerEventKind.DOWN:
        clear_click_candidate(ctx.state)
        record_pointer_press(
            ctx.state,
            button=button,
            click_count=event.click_count,
            down_x=event.x,
            down_y=event.y,
            web_down_delivered=False,
            down_time_ms=event.event_time_ms,
        )
    elif event.kind == WebHostPointerEventKind.UP and button in ctx.state.active_presses:
        finish_pointer_press(ctx.state, button=button)
    return _result_from_state(ctx.state, event_kind=event.kind, passed_through=True)


def _dispatch_consumed_sequence(
    event: WebHostPointerEvent,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    button = event_button(event)
    if event.kind == WebHostPointerEventKind.DOWN:
        clear_click_candidate(ctx.state)
        record_pointer_press(
            ctx.state,
            button=button,
            click_count=event.click_count,
            down_x=event.x,
            down_y=event.y,
            web_down_delivered=False,
            down_time_ms=event.event_time_ms,
        )
    elif event.kind == WebHostPointerEventKind.UP and button in ctx.state.active_presses:
        finish_pointer_press(ctx.state, button=button)
    return _result_from_state(ctx.state, event_kind=event.kind)


def _dispatch_web_sequence(event: WebHostPointerEvent, ctx: PointerDispatchContext) -> WebHostPointerDispatchResult:
    hit = active_owner_hit(event, ctx)
    if hit is None:
        record = owner_record(ctx)
        return settle_active_web_host_pointer(
            registry=ctx.registry,
            runtime=ctx.runtime,
            state=ctx.state,
            target_record=record,
        )
    if event.kind == WebHostPointerEventKind.LEAVE:
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit)
    if event.kind in {WebHostPointerEventKind.MOVE, WebHostPointerEventKind.WHEEL}:
        return _dispatch_web_move_or_wheel(event, hit, ctx)
    button = event_button(event)
    if event.kind == WebHostPointerEventKind.DOWN:
        return _dispatch_additional_web_down(event, hit, button=button, ctx=ctx)
    if event.kind == WebHostPointerEventKind.UP:
        return _dispatch_web_up(event, hit, button=button, ctx=ctx)
    return _result_from_state(ctx.state, event_kind=event.kind, target=hit)


def _dispatch_web_move_or_wheel(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    command = command_for_event(
        hit.session,
        event,
        local_x=hit.local_x,
        local_y=hit.local_y,
        buttons=ctx.state.web_buttons,
    )
    if command is None:
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit)
    dispatch = dispatch_pointer_command(ctx.runtime, hit.session.session_id, command)
    if not dispatch.failed:
        ctx.state.remember_delivered_web_point(local_x=hit.local_x, local_y=hit.local_y)
    return _result_from_state(
        ctx.state,
        event_kind=event.kind,
        target=hit,
        commands=(command,),
        helper_results=(dispatch.result,),
        failed=dispatch.failed,
    )


def _dispatch_additional_web_down(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    *,
    button: int,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    if button == WEB_POINTER_BUTTON_NONE or button in ctx.state.active_presses:
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit)
    clear_click_candidate(ctx.state)
    record_pointer_press(
        ctx.state,
        button=button,
        click_count=event.click_count,
        down_x=hit.local_x,
        down_y=hit.local_y,
        web_down_delivered=False,
        down_time_ms=event.event_time_ms,
    )
    command = command_for_event(
        hit.session,
        event,
        local_x=hit.local_x,
        local_y=hit.local_y,
        buttons=ctx.state.web_buttons | button,
    )
    if command is None:
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit)
    dispatch = dispatch_pointer_command(ctx.runtime, hit.session.session_id, command)
    if not dispatch.failed:
        mark_web_down_delivered(ctx.state, button=button)
        ctx.state.remember_delivered_web_point(local_x=hit.local_x, local_y=hit.local_y)
    return _result_from_state(
        ctx.state,
        event_kind=event.kind,
        target=hit,
        commands=(command,),
        helper_results=(dispatch.result,),
        failed=dispatch.failed,
    )


def _dispatch_web_up(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    *,
    button: int,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    transaction = ctx.state.active_presses.get(button)
    if transaction is None:
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit)
    commands: tuple[WebPointerInputCommand, ...] = ()
    helper_results: tuple[WebHelperProcessInfo, ...] = ()
    failed = False
    release_delivered = False
    if transaction.web_down_delivered:
        command = command_for_event(
            hit.session,
            event,
            local_x=hit.local_x,
            local_y=hit.local_y,
            buttons=ctx.state.web_buttons & ~button,
            click_count=transaction.click_count,
        )
        if command is not None:
            dispatch = dispatch_pointer_command(ctx.runtime, hit.session.session_id, command)
            commands = (command,)
            helper_results = (dispatch.result,)
            failed = dispatch.failed
            release_delivered = not dispatch.failed
    finish_pointer_press(ctx.state, button=button)
    remember_completed_web_click(
        event,
        hit,
        transaction,
        state=ctx.state,
        delivered=release_delivered,
    )
    if ctx.state.active_owner is None:
        hover = _correct_final_web_hover(hit, ctx)
        commands += hover.commands
        helper_results += hover.helper_results
        failed = failed or hover.failed
    return _result_from_state(
        ctx.state,
        event_kind=event.kind,
        target=hit,
        commands=commands,
        helper_results=helper_results,
        failed=failed,
    )


def _correct_final_web_hover(hit: WebHostPointerHit, ctx: PointerDispatchContext) -> LeaveDispatch:
    if not (0.0 <= hit.local_x <= float(hit.record.rect.width) and 0.0 <= hit.local_y <= float(hit.record.rect.height)):
        return leave_hovered_session(ctx)
    decision = decide_web_pointer_owner(hit.session, local_x=hit.local_x, local_y=hit.local_y)
    if decision.owner == WebPointerOwner.WEB:
        ctx.state.hover_session_id = hit.session.session_id
        ctx.state.hover_window_key = record_key(hit.record)
        return LeaveDispatch(commands=(), helper_results=(), failed=False)
    return leave_hovered_session(ctx)


def _dispatch_window_drag_sequence(
    event: WebHostPointerEvent,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    hit = active_owner_hit(event, ctx)
    if hit is None:
        return settle_active_web_host_pointer(registry=ctx.registry, runtime=ctx.runtime, state=ctx.state)
    button = event_button(event)
    if event.kind == WebHostPointerEventKind.DOWN:
        clear_click_candidate(ctx.state)
        record_pointer_press(
            ctx.state,
            button=button,
            click_count=event.click_count,
            down_x=hit.local_x,
            down_y=hit.local_y,
            web_down_delivered=False,
            down_time_ms=event.event_time_ms,
        )
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit)
    if event.kind == WebHostPointerEventKind.MOVE:
        phase = update_window_drag_phase(ctx.state, x=_owner_x(event), y=_owner_y(event))
        if phase == PointerDragPhase.DRAGGING:
            return _move_window_result(
                _event_in_owner_area(event),
                hit,
                registry=ctx.registry,
                runtime=ctx.runtime,
                state=ctx.state,
            )
        return unchanged_window_drag_result(event_kind=event.kind, hit=hit, state=ctx.state)
    if event.kind == WebHostPointerEventKind.UP and button in ctx.state.active_presses:
        return _finish_window_drag_press(event, hit, button=button, ctx=ctx)
    return _result_from_state(ctx.state, event_kind=event.kind, target=hit)


def _move_window_result(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    *,
    registry: WebWindowRegistry,
    runtime: WebHostPointerPort,
    state: WebHostPointerState,
) -> WebHostPointerDispatchResult:
    move = moved_window_resize_result if state.resize_origin is not None else moved_window_drag_result
    return move(event, hit, registry=registry, runtime=runtime, state=state)


def _finish_window_drag_press(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    *,
    button: int,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    moved: WebHostPointerDispatchResult | None = None
    if button == WEB_POINTER_BUTTON_LEFT and ctx.state.drag_phase == PointerDragPhase.DRAGGING:
        moved = _move_window_result(
            _event_in_owner_area(event),
            hit,
            registry=ctx.registry,
            runtime=ctx.runtime,
            state=ctx.state,
        )
    geometry = (
        flush_active_window_drag_geometry(registry=ctx.registry, runtime=ctx.runtime, state=ctx.state)
        if button == WEB_POINTER_BUTTON_LEFT
        else None
    )
    finish_pointer_press(ctx.state, button=button)
    return _result_from_state(
        ctx.state,
        event_kind=event.kind,
        target=hit if moved is None else moved.target,
        dragged_record=None if moved is None else moved.dragged_record,
        helper_results=(() if moved is None else moved.helper_results) + helper_result_tuple(geometry),
        failed=False if moved is None else moved.failed,
    )


def _dispatch_unowned_event(event: WebHostPointerEvent, ctx: PointerDispatchContext) -> WebHostPointerDispatchResult:
    if event.kind == WebHostPointerEventKind.UP:
        return _result_from_state(ctx.state, event_kind=event.kind, passed_through=True)
    if event.kind == WebHostPointerEventKind.LEAVE:
        leave = leave_hovered_session(ctx)
        return _result_from_state(
            ctx.state,
            event_kind=event.kind,
            commands=leave.commands,
            helper_results=leave.helper_results,
            passed_through=True,
            failed=leave.failed,
        )
    hit = _hit_for_pointer_event(event, ctx)
    if hit is None:
        return _dispatch_unowned_no_hit(event, ctx)
    if hit.decision.owner == WebPointerOwner.WINDOW_DRAG:
        return _dispatch_initial_window_drag(event, hit, ctx)
    return _dispatch_unowned_web_event(event, hit, ctx)


def _dispatch_unowned_no_hit(
    event: WebHostPointerEvent,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    leave = leave_hovered_session(ctx)
    if event.kind == WebHostPointerEventKind.DOWN:
        button = event_button(event)
        clear_click_candidate(ctx.state)
        if button != WEB_POINTER_BUTTON_NONE:
            begin_pointer_sequence(
                ctx.state,
                owner=PointerSequenceOwner(kind=PointerSequenceOwnerKind.BLENDER),
                button=button,
                click_count=event.click_count,
                down_x=event.x,
                down_y=event.y,
                web_down_delivered=False,
                down_time_ms=event.event_time_ms,
            )
        from ..cleanup import clear_web_host_focus

        clear_web_host_focus(registry=ctx.registry, state=ctx.state)
    return _result_from_state(
        ctx.state,
        event_kind=event.kind,
        commands=leave.commands,
        helper_results=leave.helper_results,
        passed_through=True,
        failed=leave.failed,
    )


def _dispatch_initial_window_drag(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    leave = leave_hovered_session(ctx)
    if event.kind != WebHostPointerEventKind.DOWN:
        return _result_from_state(
            ctx.state,
            event_kind=event.kind,
            target=hit,
            commands=leave.commands,
            helper_results=leave.helper_results,
            failed=leave.failed,
        )
    button = event_button(event)
    clear_click_candidate(ctx.state)
    hit, focused = focus_pointer_hit(hit, registry=ctx.registry, state=ctx.state)
    begin_pointer_sequence(
        ctx.state,
        owner=_target_owner(
            PointerSequenceOwnerKind.WINDOW_RESIZE
            if hit.resize_direction != (0, 0)
            else PointerSequenceOwnerKind.WINDOW_DRAG,
            hit,
        ),
        button=button,
        click_count=event.click_count,
        down_x=hit.local_x,
        down_y=hit.local_y,
        web_down_delivered=False,
        down_time_ms=event.event_time_ms,
    )
    arm_window_drag(
        ctx.state,
        button=button,
        down_x=_owner_x(event),
        down_y=_owner_y(event),
        rect_x=hit.record.rect.x,
        rect_y=hit.record.rect.y,
    )
    if hit.resize_direction != (0, 0):
        arm_window_resize(ctx.state, event=event, hit=hit, button=button)
    return _result_from_state(
        ctx.state,
        event_kind=event.kind,
        target=hit,
        focused_record=focused,
        commands=leave.commands,
        helper_results=leave.helper_results,
        failed=leave.failed,
    )


def _dispatch_unowned_web_event(
    event: WebHostPointerEvent,
    hit: WebHostPointerHit,
    ctx: PointerDispatchContext,
) -> WebHostPointerDispatchResult:
    leave = leave_hovered_session(ctx, except_session_id=hit.session.session_id)
    focused: WebWindowRecord | None = None
    geometry: WebHelperProcessInfo | None = None
    button = event_button(event)
    if event.kind == WebHostPointerEventKind.DOWN and (
        ctx.runtime.visible_resize_pending(hit.session.session_id)
        or ctx.registry.resize_blocks_page_press(hit.record, hit.session)
    ):
        clear_click_candidate(ctx.state)
        begin_pointer_sequence(
            ctx.state,
            owner=PointerSequenceOwner(kind=PointerSequenceOwnerKind.CONSUMED),
            button=button,
            click_count=1,
            down_x=hit.local_x,
            down_y=hit.local_y,
            web_down_delivered=False,
        )
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit)
    if event.kind == WebHostPointerEventKind.DOWN:
        event = resolve_web_click_event(event, hit, state=ctx.state)
        hit, focused = focus_pointer_hit(hit, registry=ctx.registry, state=ctx.state)
        geometry = sync_helper_surface_geometry(ctx.runtime, focused)
    buttons = button if event.kind == WebHostPointerEventKind.DOWN else WEB_POINTER_BUTTON_NONE
    command = command_for_event(
        hit.session,
        event,
        local_x=hit.local_x,
        local_y=hit.local_y,
        buttons=buttons,
    )
    if command is None:
        return _result_from_state(ctx.state, event_kind=event.kind, target=hit, focused_record=focused)
    dispatch = dispatch_pointer_command(ctx.runtime, hit.session.session_id, command)
    if event.kind == WebHostPointerEventKind.DOWN and button != WEB_POINTER_BUTTON_NONE:
        owner_kind = PointerSequenceOwnerKind.WEB if not dispatch.failed else PointerSequenceOwnerKind.CONSUMED
        begin_pointer_sequence(
            ctx.state,
            owner=_target_owner(owner_kind, hit),
            button=button,
            click_count=event.click_count,
            down_x=hit.local_x,
            down_y=hit.local_y,
            web_down_delivered=not dispatch.failed,
            down_time_ms=event.event_time_ms,
        )
    if not dispatch.failed:
        ctx.state.remember_delivered_web_point(local_x=hit.local_x, local_y=hit.local_y)
        ctx.state.hover_session_id = hit.session.session_id
        ctx.state.hover_window_key = record_key(hit.record)
    return _result_from_state(
        ctx.state,
        event_kind=event.kind,
        target=hit,
        focused_record=focused,
        commands=leave.commands + (command,),
        helper_results=leave.helper_results + helper_result_tuple(geometry) + (dispatch.result,),
        failed=leave.failed or dispatch.failed,
    )


def _target_owner(kind: PointerSequenceOwnerKind, hit: WebHostPointerHit) -> PointerSequenceOwner:
    if kind == PointerSequenceOwnerKind.CONSUMED:
        return PointerSequenceOwner(kind=kind)
    return PointerSequenceOwner(
        kind=kind,
        session_id=hit.session.session_id,
        window_key=record_key(hit.record),
        area_key=hit.record.area_key,
    )


def _hit_for_pointer_event(event: WebHostPointerEvent, ctx: PointerDispatchContext) -> WebHostPointerHit | None:
    if event.over_blocking_panel:
        return None
    if event.hit_tested:
        return event.hit
    return hit_test_web_host_pointer(
        area_key=event.area_key,
        x=event.x,
        y=event.y,
        middle_press=event.is_middle_press,
        registry=ctx.registry,
        runtime=ctx.runtime,
    )


def _owner_x(event: WebHostPointerEvent) -> float:
    return float(event.x if event.owner_x is None else event.owner_x)


def _owner_y(event: WebHostPointerEvent) -> float:
    return float(event.y if event.owner_y is None else event.owner_y)


def _event_in_owner_area(event: WebHostPointerEvent) -> WebHostPointerEvent:
    from dataclasses import replace

    return replace(event, x=_owner_x(event), y=_owner_y(event))


def _result_from_state(
    state: WebHostPointerState,
    *,
    event_kind: WebHostPointerEventKind,
    target: WebHostPointerHit | None = None,
    focused_record: WebWindowRecord | None = None,
    dragged_record: WebWindowRecord | None = None,
    commands: tuple[WebPointerInputCommand, ...] = (),
    helper_results: tuple[WebHelperProcessInfo, ...] = (),
    passed_through: bool = False,
    failed: bool = False,
) -> WebHostPointerDispatchResult:
    return WebHostPointerDispatchResult(
        event_kind=event_kind,
        target=target,
        focused_record=focused_record,
        dragged_record=dragged_record,
        commands=commands,
        helper_results=helper_results,
        passed_through=passed_through,
        captured_session_id=state.captured_session_id,
        hover_session_id=state.hover_session_id,
        focused_session_id=state.focused_session_id,
        dragging_session_id=state.dragging_session_id,
        failed=failed,
    )


__all__ = [
    "blur_web_host_window_focus",
    "dispatch_web_host_pointer_event",
    "settle_active_web_host_pointer",
]
