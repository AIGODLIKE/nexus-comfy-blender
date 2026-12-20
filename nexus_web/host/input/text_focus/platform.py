"""Platform text-input focus binding for Web host windows."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ....contracts.session import WebSessionInfo
from ...window.registry import WebWindowRecord

if TYPE_CHECKING:
    from ..pointer.types import WebHostPointerState


def bind_platform_text_focus(record: WebWindowRecord) -> None:
    area_key = record.area_key
    if area_key is None:
        return
    # Lazy import: IME platform binding imports host.ime -> host.pointer, so a
    # top-level import would form a cycle during package initialization.
    from ..ime.platform_binding import get_web_host_ime_binding

    get_web_host_ime_binding().bind_focus(
        blender_window_ptr=area_key.window_pointer,
        area_pointer=area_key.area_pointer,
    )


def unbind_platform_text_focus() -> None:
    from ..ime.platform_binding import get_web_host_ime_binding

    get_web_host_ime_binding().unbind_focus()


def sync_platform_text_focus(
    record: WebWindowRecord,
    session: WebSessionInfo,
    *,
    state: WebHostPointerState,
) -> bool:
    """Bind platform text input only while the focused page target is editable."""

    key = _record_key(record)
    focus = session.text_focus
    can_bind = (
        focus is not None
        and focus.focused
        and focus.editable
        and state.focused_session_id == session.session_id
        and state.focused_window_key == key
        and record.session_id == session.session_id
    )
    if can_bind:
        state.ime_session_id = session.session_id
        state.ime_window_key = key
        bind_platform_text_focus(record)
        return True
    if state.ime_session_id == session.session_id and state.ime_window_key == key:
        from ..pointer.state import clear_web_host_ime_state

        clear_web_host_ime_state(state)
        unbind_platform_text_focus()
    return False


def _record_key(record: WebWindowRecord) -> tuple[str, str]:
    return (record.plugin_id, record.window_key)


__all__ = [
    "bind_platform_text_focus",
    "sync_platform_text_focus",
    "unbind_platform_text_focus",
]
