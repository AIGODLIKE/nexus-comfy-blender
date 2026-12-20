"""Focus policy for Web host pointer dispatch."""

from __future__ import annotations

from ...window.registry import WebWindowRecord, WebWindowRegistry
from .state import record_key
from .types import WebHostPointerHit, WebHostPointerState


def focus_pointer_hit(
    hit: WebHostPointerHit,
    *,
    registry: WebWindowRegistry,
    state: WebHostPointerState,
) -> tuple[WebHostPointerHit, WebWindowRecord]:
    requested_key = record_key(hit.record)
    stale_focus = state.focused_window_key is not None and state.focused_window_key != requested_key
    stale_ime = state.ime_window_key is not None and state.ime_window_key != requested_key
    if stale_focus or stale_ime:
        from ..cleanup import clear_web_host_focus

        clear_web_host_focus(registry=registry, state=state)
    focused = registry.focus(plugin_id=hit.record.plugin_id, window_key=hit.record.window_key)
    focused_key = record_key(focused)
    state.focused_session_id = focused.session_id
    state.focused_window_key = focused_key
    return WebHostPointerHit(
        record=focused,
        session=hit.session,
        local_x=hit.local_x,
        local_y=hit.local_y,
        decision=hit.decision,
        resize_direction=hit.resize_direction,
    ), focused


__all__ = [
    "focus_pointer_hit",
]
