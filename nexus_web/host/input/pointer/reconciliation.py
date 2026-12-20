"""Repair pointer transactions whose native release event was not observed."""

from __future__ import annotations

from dataclasses import dataclass, field

from ....contracts.availability import WebHelperProcessInfo
from ....runtime.input.protocol import (
    WEB_POINTER_BUTTON_LEFT,
    WEB_POINTER_BUTTON_MIDDLE,
    WEB_POINTER_BUTTON_RIGHT,
    WebPointerInputCommand,
    WebPointerInputKind,
)
from ...window.registry import WebWindowRegistry, get_web_window_registry
from .clicks import clear_click_candidate
from .commands import button_command
from .drag import flush_active_window_drag_geometry, helper_result_tuple
from .hit import owner_target_at
from .hover import leave_hovered_session
from .runtime import GatewayWebHostPointerPort, dispatch_pointer_command
from .state import get_web_host_pointer_state
from .transactions import finish_pointer_press, mark_web_down_settled
from .types import (
    PointerDispatchContext,
    PointerDragPhase,
    PointerPressTransaction,
    PointerSequenceOwner,
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEventKind,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
)

_KNOWN_BUTTONS = WEB_POINTER_BUTTON_LEFT | WEB_POINTER_BUTTON_RIGHT | WEB_POINTER_BUTTON_MIDDLE


@dataclass(slots=True)
class _ReconciliationOutput:
    commands: list[WebPointerInputCommand] = field(default_factory=lambda: list[WebPointerInputCommand]())
    helper_results: list[WebHelperProcessInfo] = field(default_factory=lambda: list[WebHelperProcessInfo]())
    failed: bool = False


def reconcile_released_pointer_buttons(
    observed_buttons: int,
    *,
    protected_buttons: int = 0,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
) -> WebHostPointerDispatchResult:
    """Settle internally-held buttons absent from one trustworthy native snapshot."""

    ctx = PointerDispatchContext(
        registry=get_web_window_registry() if registry is None else registry,
        runtime=GatewayWebHostPointerPort() if runtime is None else runtime,
        state=get_web_host_pointer_state() if state is None else state,
    )
    observed = int(observed_buttons) & _KNOWN_BUTTONS
    protected = int(protected_buttons) & _KNOWN_BUTTONS
    released = ctx.state.physical_buttons & ~observed & ~protected
    if released == 0:
        return _result(ctx)

    clear_click_candidate(ctx.state)
    owner = ctx.state.active_owner
    output = _ReconciliationOutput()
    target = None
    if owner is not None and owner.kind == PointerSequenceOwnerKind.WEB:
        point = ctx.state.delivered_web_point()
        if point is not None:
            target = owner_target_at(ctx, local_x=point[0], local_y=point[1])

    for button, transaction in reversed(tuple(ctx.state.active_presses.items())):
        if not released & button:
            continue
        _settle_released_button(ctx, owner, target, button, transaction, output)
        finish_pointer_press(ctx.state, button=button)

    if owner is not None and owner.kind == PointerSequenceOwnerKind.WEB and ctx.state.active_owner is None:
        leave = leave_hovered_session(ctx)
        output.commands.extend(leave.commands)
        output.helper_results.extend(leave.helper_results)
        output.failed = output.failed or leave.failed
    return _result(
        ctx,
        target=target,
        commands=tuple(output.commands),
        helper_results=tuple(output.helper_results),
        failed=output.failed,
    )


def _settle_released_button(
    ctx: PointerDispatchContext,
    owner: PointerSequenceOwner | None,
    target: WebHostPointerHit | None,
    button: int,
    transaction: PointerPressTransaction,
    output: _ReconciliationOutput,
) -> None:
    if owner is not None and owner.kind == PointerSequenceOwnerKind.WEB:
        _settle_web_button(ctx, target, button, transaction, output)
        return
    if (
        owner is not None
        and owner.kind in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}
        and button == WEB_POINTER_BUTTON_LEFT
        and ctx.state.drag_phase == PointerDragPhase.DRAGGING
    ):
        geometry = flush_active_window_drag_geometry(
            registry=ctx.registry,
            runtime=ctx.runtime,
            state=ctx.state,
        )
        output.helper_results.extend(helper_result_tuple(geometry))


def _settle_web_button(
    ctx: PointerDispatchContext,
    target: WebHostPointerHit | None,
    button: int,
    transaction: PointerPressTransaction,
    output: _ReconciliationOutput,
) -> None:
    if target is not None and transaction.web_down_delivered:
        command = button_command(
            target.session,
            kind=WebPointerInputKind.UP,
            local_x=target.local_x,
            local_y=target.local_y,
            button=button,
            buttons=ctx.state.web_buttons & ~button,
            modifiers=ctx.state.last_modifiers,
            click_count=transaction.click_count,
        )
        dispatch = dispatch_pointer_command(ctx.runtime, target.session.session_id, command)
        output.commands.append(command)
        output.helper_results.append(dispatch.result)
        output.failed = output.failed or dispatch.failed
    mark_web_down_settled(ctx.state, button=button)


def _result(
    ctx: PointerDispatchContext,
    *,
    target: WebHostPointerHit | None = None,
    commands: tuple[WebPointerInputCommand, ...] = (),
    helper_results: tuple[WebHelperProcessInfo, ...] = (),
    failed: bool = False,
) -> WebHostPointerDispatchResult:
    return WebHostPointerDispatchResult(
        event_kind=WebHostPointerEventKind.CAPTURE_RELEASE,
        target=target,
        commands=commands,
        helper_results=helper_results,
        captured_session_id=ctx.state.captured_session_id,
        hover_session_id=ctx.state.hover_session_id,
        focused_session_id=ctx.state.focused_session_id,
        dragging_session_id=ctx.state.dragging_session_id,
        failed=failed,
    )


__all__ = ["reconcile_released_pointer_buttons"]
