"""Best-effort pointer settlement at focus and lifecycle boundaries."""

from __future__ import annotations

from dataclasses import dataclass

from ....contracts.availability import WebHelperProcessInfo
from ....runtime.input.protocol import WebPointerInputCommand, WebPointerInputKind
from ....runtime.input.router import build_pointer_leave_command
from ...window.registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry
from .clicks import clear_click_candidate, discard_click_candidate_for_record
from .commands import button_command
from .drag import flush_active_window_drag_geometry, helper_result_tuple
from .hit import owner_target_at
from .hover import settle_hovered_session
from .runtime import GatewayWebHostPointerPort, dispatch_pointer_command
from .state import get_web_host_pointer_state
from .transactions import (
    delivered_press_sequence,
    mark_web_down_settled,
    pointer_owner_matches_record,
    quarantine_pointer_sequence,
)
from .types import (
    PointerDispatchContext,
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEventKind,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
)


@dataclass(frozen=True, slots=True)
class _OwnedPointerSettlement:
    target: WebHostPointerHit | None = None
    session_id: str | None = None
    commands: tuple[WebPointerInputCommand, ...] = ()
    helper_results: tuple[WebHelperProcessInfo, ...] = ()
    failed: bool = False


def settle_active_web_host_pointer(
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostPointerPort | None = None,
    state: WebHostPointerState | None = None,
    target_record: WebWindowRecord | None = None,
) -> WebHostPointerDispatchResult:
    """Settle a live Web/drag target, then quarantine held physical buttons."""

    ctx = PointerDispatchContext(
        registry=get_web_window_registry() if registry is None else registry,
        runtime=GatewayWebHostPointerPort() if runtime is None else runtime,
        state=get_web_host_pointer_state() if state is None else state,
    )
    if target_record is None:
        clear_click_candidate(ctx.state)
    else:
        discard_click_candidate_for_record(ctx.state, target_record)
    owned = _settle_owned_pointer(ctx, target_record=target_record)
    hover = settle_hovered_session(
        ctx,
        target_record=target_record,
        except_session_id=owned.session_id,
    )
    return WebHostPointerDispatchResult(
        event_kind=WebHostPointerEventKind.CAPTURE_RELEASE,
        target=owned.target,
        commands=owned.commands + hover.commands,
        helper_results=owned.helper_results + hover.helper_results,
        captured_session_id=ctx.state.captured_session_id,
        hover_session_id=ctx.state.hover_session_id,
        focused_session_id=ctx.state.focused_session_id,
        dragging_session_id=ctx.state.dragging_session_id,
        failed=owned.failed or hover.failed,
    )


def _settle_owned_pointer(
    ctx: PointerDispatchContext,
    *,
    target_record: WebWindowRecord | None,
) -> _OwnedPointerSettlement:
    owner = ctx.state.active_owner
    owner_matches = target_record is None or pointer_owner_matches_record(ctx.state, target_record)
    if not owner_matches or owner is None:
        return _OwnedPointerSettlement()
    if owner.kind == PointerSequenceOwnerKind.WEB:
        return _settle_web_owner(ctx)
    if owner.kind not in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}:
        return _OwnedPointerSettlement()
    geometry = flush_active_window_drag_geometry(registry=ctx.registry, runtime=ctx.runtime, state=ctx.state)
    quarantine_pointer_sequence(ctx.state)
    return _OwnedPointerSettlement(helper_results=helper_result_tuple(geometry))


def _settle_web_owner(ctx: PointerDispatchContext) -> _OwnedPointerSettlement:
    point = ctx.state.delivered_web_point()
    target = None if point is None else owner_target_at(ctx, local_x=point[0], local_y=point[1])
    commands: list[WebPointerInputCommand] = []
    helper_results: list[WebHelperProcessInfo] = []
    failed = False
    if target is not None:
        for button, transaction in delivered_press_sequence(ctx.state):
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
            mark_web_down_settled(ctx.state, button=button)
            commands.append(command)
            helper_results.append(dispatch.result)
            failed = failed or dispatch.failed
        leave_command = build_pointer_leave_command(target.session)
        leave_dispatch = dispatch_pointer_command(ctx.runtime, target.session.session_id, leave_command)
        commands.append(leave_command)
        helper_results.append(leave_dispatch.result)
        failed = failed or leave_dispatch.failed
    quarantine_pointer_sequence(ctx.state)
    return _OwnedPointerSettlement(
        target=target,
        session_id=None if target is None else target.session.session_id,
        commands=tuple(commands),
        helper_results=tuple(helper_results),
        failed=failed,
    )


__all__ = ["settle_active_web_host_pointer"]
