"""Hover settlement shared by normal dispatch and lifecycle cleanup."""

from __future__ import annotations

from ....runtime.input.router import build_pointer_leave_command
from ...window.registry import WebWindowRecord
from .runtime import active_session_by_id, dispatch_pointer_command
from .state import record_key
from .types import LeaveDispatch, PointerDispatchContext


def leave_hovered_session(
    ctx: PointerDispatchContext,
    *,
    except_session_id: str | None = None,
) -> LeaveDispatch:
    session_id = ctx.state.hover_session_id
    if session_id is None or session_id == except_session_id:
        return LeaveDispatch(commands=(), helper_results=(), failed=False)
    ctx.state.hover_session_id = None
    ctx.state.hover_window_key = None
    session = active_session_by_id(ctx.runtime, session_id)
    if session is None:
        return LeaveDispatch(commands=(), helper_results=(), failed=False)
    command = build_pointer_leave_command(session)
    dispatch = dispatch_pointer_command(ctx.runtime, session_id, command)
    return LeaveDispatch(commands=(command,), helper_results=(dispatch.result,), failed=dispatch.failed)


def settle_hovered_session(
    ctx: PointerDispatchContext,
    *,
    target_record: WebWindowRecord | None,
    except_session_id: str | None,
) -> LeaveDispatch:
    if target_record is not None and ctx.state.hover_window_key != record_key(target_record):
        return LeaveDispatch(commands=(), helper_results=(), failed=False)
    if except_session_id is not None and ctx.state.hover_session_id == except_session_id:
        ctx.state.hover_session_id = None
        ctx.state.hover_window_key = None
        return LeaveDispatch(commands=(), helper_results=(), failed=False)
    return leave_hovered_session(ctx)


__all__ = ["leave_hovered_session", "settle_hovered_session"]
