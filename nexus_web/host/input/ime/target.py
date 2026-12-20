"""Focused Web IME target resolution."""

from __future__ import annotations

from ....contracts.session import WebSessionInfo
from ....runtime.input.ime.commands import WebIMECommand, WebIMEInputKind
from ..._port_helpers import active_session_by_id
from ...window.registry import WebWindowRecord, WebWindowRegistry
from ..pointer import (
    WebHostPointerState,
    clear_web_host_ime_state,
)
from .contracts import WebHostIMEPort


def _focused_target(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostIMEPort,
    state: WebHostPointerState,
) -> tuple[WebWindowRecord, WebSessionInfo] | None:
    target = _target_from_state(
        registry=registry,
        runtime=runtime,
        session_id=state.focused_session_id,
        window_key=state.focused_window_key,
    )
    if target is None and (state.focused_session_id is not None or state.focused_window_key is not None):
        clear_focus(registry=registry, state=state, target_live=False)
    return target


def dispatch_target_for_command(
    command: WebIMECommand,
    *,
    registry: WebWindowRegistry,
    runtime: WebHostIMEPort,
    state: WebHostPointerState,
) -> tuple[WebWindowRecord, WebSessionInfo] | None:
    if command.kind == WebIMEInputKind.SET_COMPOSITION:
        return _focused_target(registry=registry, runtime=runtime, state=state)
    return ime_or_focused_target(registry=registry, runtime=runtime, state=state)


def ime_or_focused_target(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostIMEPort,
    state: WebHostPointerState,
) -> tuple[WebWindowRecord, WebSessionInfo] | None:
    target = _target_from_state(
        registry=registry,
        runtime=runtime,
        session_id=state.ime_session_id,
        window_key=state.ime_window_key,
    )
    if target is not None:
        return target
    if state.ime_session_id is not None or state.ime_window_key is not None:
        clear_web_host_ime_state(state)
    target = _target_from_state(
        registry=registry,
        runtime=runtime,
        session_id=state.focused_session_id,
        window_key=state.focused_window_key,
    )
    if target is None and (state.focused_session_id is not None or state.focused_window_key is not None):
        clear_focus(registry=registry, state=state, target_live=False)
    return target


def _active_ime_session_by_id(runtime: WebHostIMEPort, session_id: str) -> WebSessionInfo | None:
    return active_session_by_id(runtime, session_id, label="WebHostIME", subject="IME")


def record_key(record: WebWindowRecord) -> tuple[str, str]:
    return (record.plugin_id, record.window_key)


def clear_focus(
    *,
    registry: WebWindowRegistry,
    state: WebHostPointerState,
    target_live: bool = True,
) -> None:
    from ..cleanup import clear_web_host_focus

    clear_web_host_focus(registry=registry, state=state, target_live=target_live)


def _target_from_state(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostIMEPort,
    session_id: str | None,
    window_key: tuple[str, str] | None,
) -> tuple[WebWindowRecord, WebSessionInfo] | None:
    if session_id is None or window_key is None:
        return None
    plugin_id, record_window_key = window_key
    record = registry.get(plugin_id=plugin_id, window_key=record_window_key)
    if record is None or record.session_id != session_id:
        return None
    session = _active_ime_session_by_id(runtime, session_id)
    if session is None:
        return None
    if (
        record.rect != session.rect
        or record.viewport != session.css_viewport_size
        or record.pixel_size != session.pixel_size
        or abs(record.scale_factor - session.scale_factor) > 0.001
    ):
        record = registry.update_geometry(
            plugin_id=record.plugin_id,
            window_key=record.window_key,
            rect=session.rect,
            viewport=session.css_viewport_size,
            pixel_size=session.pixel_size,
            scale_factor=session.scale_factor,
            manual_position=record.manual_position,
        )
    return record, session


__all__ = [
    "clear_focus",
    "dispatch_target_for_command",
    "ime_or_focused_target",
    "record_key",
]
