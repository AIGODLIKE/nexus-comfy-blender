"""Cursor ownership and freshness rules for formal Web windows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from time import monotonic
from typing import cast

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ...contracts.source import WebSourceKind
from ...identity.resolution import shared_namespace
from ...runtime.input.blender_window import context_window_pointer as _context_window_pointer
from ...runtime.input.cursor import WebCursorIntent, WebCursorType
from ...runtime.input.router import WebPointerOwner
from ...runtime.session.webui.support import local_file_document_key
from ...sharing import get_or_create_owned_state
from .pointer import (
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerState,
    hit_test_web_host_pointer,
)

_HOST_NAMESPACE = shared_namespace("host")
_CURSOR_STATE_NAME = "web_cursor"
_CURSOR_RETRY_SECONDS = 0.15
_CURSOR_RETRY_INTERVAL_SECONDS = 0.005


def _new_cursor_state() -> dict[str, object]:
    return {
        "window_pointer": 0,
        "session_id": None,
        "owner_kind": None,
        "min_sequence": 0,
        "last_sequence": 0,
        "retry_deadline": 0.0,
        "retry_callback": None,
        "pending_release": False,
    }


def prepare_web_cursor_pointer(
    context: object,
    event: WebHostPointerEvent,
    pointer_state: WebHostPointerState,
) -> WebHostPointerEvent:
    """Resolve exact cursor ownership before the pointer reaches CEF."""

    if pointer_state.active_owner is not None:
        return _prepare_owned_cursor(context, event, pointer_state)
    if event.over_blocking_panel:
        _mark_pending_release()
        return event
    hit = (
        event.hit
        if event.hit_tested
        else hit_test_web_host_pointer(
            area_key=event.area_key, x=event.x, y=event.y, middle_press=event.is_middle_press
        )
    )
    event = replace(event, hit_tested=True, hit=hit)
    if hit is None:
        _mark_pending_release()
        return event
    window_pointer = (
        hit.record.area_key.window_pointer if hit.record.area_key is not None else _context_window_pointer(context)
    )
    if hit.resize_direction != (0, 0):
        _activate_resize_target(window_pointer, hit.resize_direction, session_id=hit.session.session_id)
        return event
    if not _session_uses_framework_cursor(hit.session):
        _mark_pending_release()
        return event
    if hit.decision.owner == WebPointerOwner.WINDOW_DRAG:
        _activate_window_drag_target(window_pointer=window_pointer)
        return event
    _activate_web_target(
        window_pointer=window_pointer,
        session_id=hit.session.session_id,
    )

    return event


def _prepare_owned_cursor(
    context: object, event: WebHostPointerEvent, pointer_state: WebHostPointerState
) -> WebHostPointerEvent:
    owner = pointer_state.active_owner
    if (
        owner is not None
        and owner.kind == PointerSequenceOwnerKind.WINDOW_RESIZE
        and pointer_state.resize_origin is not None
    ):
        _activate_resize_target(
            _owner_window_pointer(owner.area_key, context),
            pointer_state.resize_origin.direction,
            session_id=owner.session_id,
        )
        return event
    if owner is not None:
        if owner.kind == PointerSequenceOwnerKind.WEB and owner.session_id is not None:
            if not _owner_uses_framework_cursor(owner):
                _mark_pending_release()
                return event
            _activate_web_target(
                window_pointer=_owner_window_pointer(owner.area_key, context),
                session_id=owner.session_id,
            )
            return event
        if owner.kind == PointerSequenceOwnerKind.WINDOW_DRAG:
            if not _owner_uses_framework_cursor(owner):
                _mark_pending_release()
                return event
            _activate_window_drag_target(
                window_pointer=_owner_window_pointer(owner.area_key, context),
            )
            return event
        if owner.kind == PointerSequenceOwnerKind.CONSUMED:
            if not _activate_current_safe_target():
                _mark_pending_release()
            return event
        _mark_pending_release()
        return event
    return event


def sync_web_cursor_after_pointer(
    result: WebHostPointerDispatchResult,
    pointer_state: WebHostPointerState,
) -> None:
    state = _cursor_state()
    active_owner = pointer_state.active_owner
    if bool(state.get("pending_release", False)):
        _release_active_cursor(safe_default=False)
        return
    if bool(getattr(result, "failed", False)):
        _activate_current_safe_target()
        return
    if active_owner is not None and active_owner.kind == PointerSequenceOwnerKind.BLENDER:
        _release_active_cursor(safe_default=False)
        return
    owner_kind = state.get("owner_kind")
    if owner_kind == "safe":
        if active_owner is None:
            _release_active_cursor(safe_default=False)
        else:
            _apply_safe_cursor(state)
        return
    if owner_kind == "window_resize":
        if pointer_state.resize_origin is None and result.event_kind in {
            WebHostPointerEventKind.UP,
            WebHostPointerEventKind.CAPTURE_RELEASE,
            WebHostPointerEventKind.BLUR,
        }:
            prepare_web_cursor_pointer(
                None,
                WebHostPointerEvent(
                    kind=WebHostPointerEventKind.MOVE,
                    area_key=pointer_state.last_area_key,
                    x=pointer_state.last_x,
                    y=pointer_state.last_y,
                    over_blocking_panel=pointer_state.last_over_blocking_panel,
                ),
                pointer_state,
            )
            if bool(state.get("pending_release", False)):
                _release_active_cursor(safe_default=False)
        return
    if owner_kind == "window_drag":
        _apply_window_drag_cursor(
            state,
            dragging=getattr(result, "dragging_session_id", None) is not None,
        )
        return
    if owner_kind == "web":
        sync_active_web_cursor()


def sync_active_web_cursor() -> None:
    """Apply a fresh cursor event, including CSS changes while pointer is still."""

    state = _cursor_state()
    if state.get("owner_kind") != "web":
        return
    if not _active_web_target_uses_framework_cursor(state):
        _release_active_cursor(safe_default=True)
        return
    if not _ensure_cursor_lease(state):
        _continue_retry_if_pending(state)
        return
    intent = _read_cursor_intent(_state_session_id(state))
    if _is_fresh_intent(state, intent) and _apply_intent(state, cast(WebCursorIntent, intent)):
        state["retry_deadline"] = 0.0
        _cancel_retry_timer(state)
        return
    _continue_retry_if_pending(state)


def release_web_cursor_for_session(
    session_id: str,
    *,
    safe_default: bool,
) -> None:
    state = _cursor_state()
    if _state_session_id(state) == session_id:
        _release_active_cursor(safe_default=safe_default)


def reset_all_web_host_cursors(*, safe_default: bool) -> None:
    _release_active_cursor(safe_default=safe_default)
    from ...backend.input.pointer import reset_all_web_cursors

    reset_all_web_cursors(safe_default=safe_default)


def _activate_web_target(*, window_pointer: int, session_id: str) -> None:
    if window_pointer <= 0:
        _mark_pending_release()
        return
    state = _cursor_state()
    if (
        _state_window_pointer(state) == window_pointer
        and _state_session_id(state) == session_id
        and state.get("owner_kind") == "web"
    ):
        state["pending_release"] = False
        return
    _prepare_target_switch(state, window_pointer=window_pointer)
    intent = _read_cursor_intent(session_id)
    watermark = 0 if intent is None else intent.sequence
    state.update(
        {
            "window_pointer": window_pointer,
            "session_id": session_id,
            "owner_kind": "web",
            "min_sequence": watermark,
            "last_sequence": 0,
            "retry_deadline": monotonic() + _CURSOR_RETRY_SECONDS,
            "pending_release": False,
        }
    )
    _apply_safe_cursor(state)


def _activate_resize_target(window_pointer: int, direction: tuple[int, int], *, session_id: str | None) -> None:
    if window_pointer <= 0:
        _mark_pending_release()
        return
    state = _cursor_state()
    _prepare_target_switch(state, window_pointer=window_pointer)
    _cancel_retry_timer(state)
    state.update(
        window_pointer=window_pointer,
        session_id=session_id,
        owner_kind="window_resize",
        min_sequence=0,
        last_sequence=0,
        retry_deadline=0.0,
        pending_release=False,
    )
    x, y = direction
    cursor = (
        (WebCursorType.NORTHEASTSOUTHWESTRESIZE if x == y else WebCursorType.NORTHWESTSOUTHEASTRESIZE)
        if x and y
        else (WebCursorType.EASTWESTRESIZE if x else WebCursorType.NORTHSOUTHRESIZE)
    )
    _apply_intent(state, WebCursorIntent(sequence=0, surface_id="", cursor_type=cursor))


def _activate_window_drag_target(*, window_pointer: int) -> None:
    if window_pointer <= 0:
        _mark_pending_release()
        return
    state = _cursor_state()
    if _state_window_pointer(state) == window_pointer and state.get("owner_kind") == "window_drag":
        state["pending_release"] = False
        return
    _prepare_target_switch(state, window_pointer=window_pointer)
    _cancel_retry_timer(state)
    state.update(
        {
            "window_pointer": window_pointer,
            "session_id": None,
            "owner_kind": "window_drag",
            "min_sequence": 0,
            "last_sequence": 0,
            "retry_deadline": 0.0,
            "pending_release": False,
        }
    )
    _apply_window_drag_cursor(state, dragging=False)


def _activate_current_safe_target() -> bool:
    state = _cursor_state()
    if _state_window_pointer(state) <= 0:
        return False
    _cancel_retry_timer(state)
    state.update(
        {
            "session_id": None,
            "owner_kind": "safe",
            "min_sequence": 0,
            "last_sequence": 0,
            "retry_deadline": 0.0,
            "pending_release": False,
        }
    )
    _apply_safe_cursor(state)
    return True


def _prepare_target_switch(state: dict[str, object], *, window_pointer: int) -> None:
    current_window = _state_window_pointer(state)
    if current_window > 0 and current_window != window_pointer:
        _release_active_cursor(safe_default=False)
    from ...backend.input.pointer import acquire_web_cursor

    acquire_web_cursor(window_pointer)


def _ensure_cursor_lease(state: dict[str, object]) -> bool:
    window_pointer = _state_window_pointer(state)
    if window_pointer <= 0:
        return False
    from ...backend.input.pointer import acquire_web_cursor

    return acquire_web_cursor(window_pointer)


def _mark_pending_release() -> None:
    state = _cursor_state()
    state["pending_release"] = _state_window_pointer(state) > 0


def _apply_safe_cursor(state: dict[str, object]) -> None:
    window_pointer = _state_window_pointer(state)
    if window_pointer <= 0:
        return
    from ...backend.input.pointer import apply_safe_web_cursor

    apply_safe_web_cursor(window_pointer)


def _apply_window_drag_cursor(
    state: dict[str, object],
    *,
    dragging: bool,
) -> None:
    window_pointer = _state_window_pointer(state)
    if window_pointer <= 0:
        return
    from ...backend.input.pointer import apply_web_window_drag_cursor

    apply_web_window_drag_cursor(window_pointer, dragging=dragging)


def _apply_intent(
    state: dict[str, object],
    intent: WebCursorIntent,
) -> bool:
    window_pointer = _state_window_pointer(state)
    if window_pointer <= 0:
        return False
    from ...backend.input.pointer import apply_safe_web_cursor, apply_web_cursor_intent

    if not apply_web_cursor_intent(window_pointer, intent):
        apply_safe_web_cursor(window_pointer)
        return False
    state["last_sequence"] = intent.sequence
    return True


def _release_active_cursor(*, safe_default: bool) -> None:
    state = _cursor_state()
    _cancel_retry_timer(state)
    window_pointer = _state_window_pointer(state)
    if window_pointer > 0:
        from ...backend.input.pointer import release_web_cursor

        release_web_cursor(window_pointer, safe_default=safe_default)
    state.clear()
    state.update(_new_cursor_state())


def _read_cursor_intent(session_id: str | None) -> WebCursorIntent | None:
    if session_id is None:
        return None
    try:
        from ...runtime.gateway.sessions import read_cursor_intent

        return read_cursor_intent(session_id)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostCursor",
            exc,
            "failed to read helper cursor intent",
            throttle_key=f"WebHostCursor:read:{session_id}",
        )
        return None


def _is_fresh_intent(
    state: dict[str, object],
    intent: WebCursorIntent | None,
) -> bool:
    if intent is None or intent.surface_id == "":
        return False
    return intent.sequence >= _state_int(state, "min_sequence") and intent.sequence > _state_int(state, "last_sequence")


def _continue_retry_if_pending(state: dict[str, object]) -> None:
    retry_deadline = _state_float(state, "retry_deadline")
    if retry_deadline > monotonic():
        _ensure_retry_timer(state)
    elif retry_deadline > 0.0:
        state["retry_deadline"] = 0.0
        _cancel_retry_timer(state)


def _ensure_retry_timer(state: dict[str, object]) -> None:
    from ...backend import is_timer_registered, register_timer

    callback = _state_retry_callback(state)
    if callback is not None:
        try:
            if is_timer_registered(callback):
                return
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "WebHostCursor",
                exc,
                "failed to inspect cursor readback retry",
                throttle_key="WebHostCursor:retry_timer_inspect",
            )
            return
        state["retry_callback"] = None

    def _retry_tick() -> float | None:
        return _cursor_retry_tick(_retry_tick)

    try:
        register_timer(
            _retry_tick,
            first_interval=_CURSOR_RETRY_INTERVAL_SECONDS,
            persistent=False,
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostCursor",
            exc,
            "failed to schedule cursor readback retry",
            throttle_key="WebHostCursor:retry_timer",
        )
        return
    state["retry_callback"] = _retry_tick


def _cursor_retry_tick(callback: Callable[[], float | None]) -> float | None:
    state = _cursor_state()
    if _state_retry_callback(state) is not callback:
        return None
    if state.get("owner_kind") != "web":
        state["retry_callback"] = None
        return None
    if not _active_web_target_uses_framework_cursor(state):
        _release_active_cursor(safe_default=True)
        return None
    if not _ensure_cursor_lease(state):
        if monotonic() < _state_float(state, "retry_deadline"):
            return _CURSOR_RETRY_INTERVAL_SECONDS
        state["retry_deadline"] = 0.0
        state["retry_callback"] = None
        return None
    intent = _read_cursor_intent(_state_session_id(state))
    if _is_fresh_intent(state, intent) and _apply_intent(state, cast(WebCursorIntent, intent)):
        state["retry_deadline"] = 0.0
        state["retry_callback"] = None
        return None
    if monotonic() < _state_float(state, "retry_deadline"):
        return _CURSOR_RETRY_INTERVAL_SECONDS
    state["retry_deadline"] = 0.0
    state["retry_callback"] = None
    return None


def _cancel_retry_timer(state: dict[str, object]) -> None:
    callback = _state_retry_callback(state)
    state["retry_callback"] = None
    if callback is None:
        return
    from ...backend import is_timer_registered, unregister_timer

    try:
        if is_timer_registered(callback):
            unregister_timer(callback)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostCursor",
            exc,
            "failed to cancel cursor readback retry",
            throttle_key="WebHostCursor:retry_timer_cancel",
        )


def _cursor_state() -> dict[str, object]:
    return get_or_create_owned_state(
        namespace=_HOST_NAMESPACE,
        name=_CURSOR_STATE_NAME,
        state_kind="host.web_cursor",
        state_abi=1,
        factory=_new_cursor_state,
    )


def _owner_window_pointer(area_key: object | None, context: object) -> int:
    value = getattr(area_key, "window_pointer", None)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return _context_window_pointer(context)


def _owner_uses_framework_cursor(owner: object) -> bool:
    window_key = getattr(owner, "window_key", None)
    session_id = getattr(owner, "session_id", None)
    if not isinstance(window_key, tuple):
        return False
    typed_window_key = cast(tuple[object, ...], window_key)
    if len(typed_window_key) != 2:
        return False
    plugin_id = typed_window_key[0]
    record_window_key = typed_window_key[1]
    if not isinstance(plugin_id, str) or not plugin_id:
        return False
    if not isinstance(record_window_key, str) or not record_window_key:
        return False
    if not isinstance(session_id, str) or not session_id:
        return False
    from ..window.registry import get_web_window_registry

    record = get_web_window_registry().get(
        plugin_id=plugin_id,
        window_key=record_window_key,
    )
    if record is None or record.session_id != session_id:
        return False
    return _session_uses_framework_cursor(_read_cursor_session(session_id))


def _active_web_target_uses_framework_cursor(state: dict[str, object]) -> bool:
    session_id = _state_session_id(state)
    return session_id is not None and _session_uses_framework_cursor(_read_cursor_session(session_id))


def _read_cursor_session(session_id: str) -> WebSessionInfo | None:
    try:
        from ...runtime.gateway.sessions import get_session

        return get_session(session_id)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostCursor",
            exc,
            "failed to read cursor session state",
            throttle_key=f"WebHostCursor:session:{session_id}",
        )
        return None


def _session_uses_framework_cursor(session: WebSessionInfo | None) -> bool:
    if (
        session is None
        or session.status in _INACTIVE_SESSION_STATUSES
        or session.source.kind != WebSourceKind.LOCAL_PLUGIN
    ):
        return False
    current_url = session.current_url
    if not isinstance(current_url, str):
        return False
    # Cursor control is bound to the original local document. Query/fragment
    # changes keep the same document, while any path/origin navigation returns
    # to the safe default arrow.
    return local_file_document_key(session.source.value) == local_file_document_key(current_url)


def _state_window_pointer(state: dict[str, object]) -> int:
    value = state.get("window_pointer", 0)
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


def _state_session_id(state: dict[str, object]) -> str | None:
    value = state.get("session_id")
    return value if isinstance(value, str) and value else None


def _state_int(state: dict[str, object], key: str) -> int:
    value = state.get(key, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _state_float(state: dict[str, object], key: str) -> float:
    value = state.get(key, 0.0)
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _state_retry_callback(
    state: dict[str, object],
) -> Callable[[], float | None] | None:
    value = state.get("retry_callback")
    return cast(Callable[[], float | None], value) if callable(value) else None


__all__ = [
    "prepare_web_cursor_pointer",
    "release_web_cursor_for_session",
    "reset_all_web_host_cursors",
    "sync_active_web_cursor",
    "sync_web_cursor_after_pointer",
]
