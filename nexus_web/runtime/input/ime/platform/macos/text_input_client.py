"""NSTextInputClient protocol implementation (public facade).

Injects NSTextInputClient protocol methods into Blender's OpenGL view via ctypes, letting
the macOS IME interact with Nexus UI Web through standard protocol callbacks instead of an
NSTextField overlay. This module is the public entry point: it re-exports the four public
names and drives dynamic ObjC subclass assembly; the protocol methods live in
_tic_registrars and its collaborators."""

from __future__ import annotations

import ctypes

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ._tic_document import _active_marked_range, _active_selected_range
from ._tic_registrars import (
    _register_allows_character_picker,
    _register_attributed_substring,
    _register_candidate_list_touch_bar_item,
    _register_char_index_for_point,
    _register_do_command_by_selector,
    _register_first_rect_closure,
    _register_has_marked_text,
    _register_insert_text,
    _register_is_editable,
    _register_is_kind_of_class,
    _register_key_down,
    _register_nsrange_closure,
    _register_responds_to_selector,
    _register_set_marked_text,
    _register_set_marked_text_two_arg,
    _register_set_selected_range,
    _register_typing_attributes,
    _register_unmark_text,
    _register_valid_attributes_for_marked_text,
    _register_window_level,
)
from ._tic_runtime import (
    _active_session_or_none,
    _subclass_cache,
    get_composition_phase,
    keepalive_count,
    rollback_keepalive,
)
from .platform_api import msg0, msg0_void, require_objc
from .session_state import CompositionPhase


# Public API
def set_composition_rect(x: float, y: float, w: float, h: float) -> None:
    session = _active_session_or_none()
    if session is None:
        return
    session.set_composition_rect(x, y, w, h)
    # IDLE phase has no candidate window displayed; no need to notify IMK to update coordinates
    if session.composition_phase == CompositionPhase.IDLE:
        return
    if session.should_skip_coordinate_invalidation:
        return
    # Notify IME to re-fetch coordinates; otherwise the candidate window will use stale cached position
    with session.track_geometry_update():
        try:
            input_ctx = msg0(ctypes.c_void_p(session.view_ptr), "inputContext")
            if input_ctx:
                with session.track_coordinate_invalidation():
                    msg0_void(input_ctx, "invalidateCharacterCoordinates")
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception(
                "TextInputClient", e, "invalidateCharacterCoordinates failed", throttle_key="tic:invalidate_coords"
            )


# Subclass construction
def _make_tic_subclass(superclass_ptr: int) -> int | None:
    """Create a dynamic ObjC subclass implementing the NSTextInputClient protocol for the given superclass."""
    rt = require_objc()

    # Get superclass name to generate a unique subclass name
    class_name_bytes = rt.class_getName(superclass_ptr)
    class_name = class_name_bytes.decode("utf-8") if class_name_bytes else "UnknownView"
    subclass_name = f"NexusWebIME_{class_name}".encode("utf-8")

    # Create subclass
    new_cls: int | None = rt.objc_allocateClassPair(superclass_ptr, subclass_name, 0)
    if not new_cls:
        return None

    # Get and attach the NSTextInputClient protocol
    proto = rt.objc_getProtocol(b"NSTextInputClient")
    if proto:
        rt.class_addProtocol(new_cls, proto)

    keepalive_index = keepalive_count()
    try:
        # Capability probing: IME uses respondsToSelector:/isKindOfClass: during activateServer:
        #   to determine if the client supports composition; return values decide candidate-box vs direct insertText
        _register_responds_to_selector(rt, new_cls)
        _register_valid_attributes_for_marked_text(rt, new_cls)
        _register_is_kind_of_class(rt, new_cls)
        _register_is_editable(rt, new_cls)
        _register_allows_character_picker(rt, new_cls)
        _register_window_level(rt, new_cls)
        _register_typing_attributes(rt, new_cls)
        _register_candidate_list_touch_bar_item(rt, new_cls)
        _register_set_selected_range(rt, new_cls)

        # Editing chain: composition state management and final text commit
        _register_set_marked_text(rt, new_cls)
        _register_set_marked_text_two_arg(rt, new_cls)
        _register_insert_text(rt, new_cls)
        _register_unmark_text(rt, new_cls)
        _register_has_marked_text(rt, new_cls)
        _register_attributed_substring(rt, new_cls)
        _register_char_index_for_point(rt, new_cls)

        # Keyboard event chain: keyDown routes to inputContext, unconsumed commands re-dispatched to Blender
        _register_key_down(rt, new_cls)
        _register_do_command_by_selector(rt, new_cls)

        # Geometry return: markedRange/selectedRange/firstRect (libffi closure)
        _register_nsrange_closure(
            rt,
            new_cls,
            b"markedRange",
            _active_marked_range,
        )
        _register_nsrange_closure(
            rt,
            new_cls,
            b"selectedRange",
            _active_selected_range,
        )
        _register_first_rect_closure(rt, new_cls)

        rt.objc_registerClassPair(new_cls)
    except RECOVERABLE_EXCEPTIONS:
        rollback_keepalive(keepalive_index)
        try:
            rt.objc_disposeClassPair(new_cls)
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "TextInputClient",
                exc,
                "dispose NSTextInputClient subclass failed",
                throttle_key="tic:dispose_subclass",
            )
        raise
    return new_cls


def get_or_create_tic_subclass(superclass_ptr: int) -> int | None:
    """Get or create the NSTextInputClient subclass for the given superclass (cached)."""
    key = superclass_ptr or 0
    if not key:
        return None
    cached = _subclass_cache.get(key)
    if cached:
        return cached
    new_cls = _make_tic_subclass(superclass_ptr)
    if new_cls:
        _subclass_cache[key] = new_cls
    return new_cls


__all__ = [
    "CompositionPhase",
    "get_composition_phase",
    "get_or_create_tic_subclass",
    "set_composition_rect",
]
