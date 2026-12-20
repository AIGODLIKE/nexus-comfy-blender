"""NSTextInputClient protocol-method registrars (CFUNCTYPE + libffi closures).

Each registrar installs one ObjC method with its exact type encoding. Method signatures
are sourced from protocol_copyMethodDescriptionList at runtime."""

from __future__ import annotations

import ctypes
from collections.abc import Callable

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ._objc_runtime import objc_send
from ._tic_document import (
    _active_attributed_substring,
    _active_marked_range,
    _apply_insert_text_via_document,
    _apply_marked_text_via_document,
    _clear_marked_tracking_via_document,
)
from ._tic_objc_values import (
    _active_character_index_for_screen_point,
    _active_marked_attributed_substring_for_range,
    _active_typing_attributes_ptr,
    _attributed_string_factory,
    _AttributedStringFactory,
    _capture_marked_text_state,
    _extract_string_from_id,
    _objc_string,
    _retain_obj,
    _write_nsrange_pointer,
)
from ._tic_runtime import (
    _NS_NOT_FOUND,
    _active_session_or_none,
    _objc_int_value,
    _objc_pointer_value,
    install_method,
)
from ._tic_struct_registrars import _register_first_rect_closure, _register_nsrange_closure
from .platform_api import CGPoint, NSRange, msg0, msg1_bool_result, sel
from .session_state import CompositionPhase


def _attributed_substring_callback(
    factory: _AttributedStringFactory,
) -> Callable[[ctypes.c_void_p, ctypes.c_void_p, NSRange, ctypes.c_void_p], int]:
    def callback(
        _self_ptr: ctypes.c_void_p,
        _cmd: ctypes.c_void_p,
        proposed_range: NSRange,
        actual_range_ptr: ctypes.c_void_p,
    ) -> int:
        attributed_ptr, actual_range = _active_marked_attributed_substring_for_range(proposed_range)
        if attributed_ptr:
            _write_nsrange_pointer(actual_range_ptr, location=actual_range[0], length=actual_range[1])
            return attributed_ptr
        text, actual_range = _active_attributed_substring(
            location=int(proposed_range.location),
            length=int(proposed_range.length),
        )
        _write_nsrange_pointer(actual_range_ptr, location=actual_range[0], length=actual_range[1])
        return factory.create(text)

    return callback


# Protocol method registration
def _register_responds_to_selector(rt: ctypes.CDLL, new_cls: int) -> None:
    # respondsToSelector: -> BOOL
    # B24@0:8:16
    RTS_FUNC = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    # Compute superclass once at registration to avoid per-callback lookups
    super_cls = rt.class_getSuperclass(new_cls)
    # Pre-cache selector address: ObjC selectors are globally unique pointers; integer comparison replaces string decoding
    _shr_sel_ptr: int = rt.sel_registerName(b"_sharesParentFirstResponder") or 0

    def _impl_responds_to_selector(
        self_ptr: ctypes.c_void_p,
        _cmd: ctypes.c_void_p,
        query_sel: ctypes.c_void_p,
    ) -> bool:
        try:
            result = False
            if super_cls:
                super_imp = rt.class_getMethodImplementation(super_cls, sel("respondsToSelector:"))
                if super_imp:
                    result = bool(RTS_FUNC(super_imp)(self_ptr, _cmd, query_sel))
            # WeType probes _sharesParentFirstResponder via respondsToSelector: on
            # its re-composition path before taking the NSTextView-specific branch,
            # which would otherwise perform extra view-layer selection ops. Catching
            # the probe here (pointer compare, O(1)) marks the session so downstream
            # IME handling can suppress that path. The flag is reset on keyDown.
            query_sel_int = int(query_sel) if query_sel else 0
            active_session = _active_session_or_none()
            if _shr_sel_ptr and query_sel_int == _shr_sel_ptr and active_session is not None:
                active_session.in_recomp_path = True
            return result
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception("TextInputClient", e, "respondsToSelector failed", throttle_key="tic:responds")
            return False

    rts_imp = RTS_FUNC(_impl_responds_to_selector)
    install_method(rt, new_cls, sel("respondsToSelector:"), rts_imp, b"B24@0:8:16")


def _register_set_marked_text_two_arg(rt: ctypes.CDLL, new_cls: int) -> None:
    # setMarkedText:selectedRange: (2-arg NSTextInput protocol path)
    # v40@0:8@16{_NSRange=QQ}24
    # IMKTextInput proxy may call this 2-arg version instead of the 3-arg NSTextInputClient version
    SET_MARKED_TWO_ARG_FUNC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, NSRange)

    def _impl_set_marked_two_arg(
        _self_ptr: ctypes.c_void_p,
        _cmd: ctypes.c_void_p,
        marked_text: int,
        sel_range: NSRange,
    ) -> None:
        try:
            text = _extract_string_from_id(marked_text)
            active_session = _active_session_or_none()
            if active_session is not None:
                marked_text_ptr, typing_attributes_ptr = _capture_marked_text_state(marked_text)
                active_session.composition_phase = CompositionPhase.COMPOSING if text else CompositionPhase.IDLE
                active_session.composition_len = len(text)
                active_session.replace_marked_text_state(
                    marked_text_ptr=marked_text_ptr,
                    typing_attributes_ptr=typing_attributes_ptr,
                )
                if not _apply_marked_text_via_document(
                    text=text,
                    selected_range=sel_range,
                    replacement_range=None,
                ):
                    active_session.callbacks.deliver_composition(text)
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception(
                "TextInputClient", e, "setMarkedText 2-arg path failed", throttle_key="tic:set_marked_2arg"
            )

    set_marked_two_arg_imp = SET_MARKED_TWO_ARG_FUNC(_impl_set_marked_two_arg)
    install_method(
        rt, new_cls, sel("setMarkedText:selectedRange:"), set_marked_two_arg_imp, b"v40@0:8@16{_NSRange=QQ}24"
    )


def _register_set_marked_text(rt: ctypes.CDLL, new_cls: int) -> None:
    # setMarkedText:selectedRange:replacementRange:
    # v56@0:8@16{_NSRange=QQ}24{_NSRange=QQ}40
    SET_MARKED_FUNC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, NSRange, NSRange)

    def _impl_set_marked(
        _self_ptr: ctypes.c_void_p,
        _cmd: ctypes.c_void_p,
        marked_text: int,
        _selected_range: NSRange,
        _replacement_range: NSRange,
    ) -> None:
        try:
            text = _extract_string_from_id(marked_text)
            active_session = _active_session_or_none()
            if active_session is not None:
                marked_text_ptr, typing_attributes_ptr = _capture_marked_text_state(marked_text)
                active_session.composition_phase = CompositionPhase.COMPOSING if text else CompositionPhase.IDLE
                active_session.composition_len = len(text)
                active_session.replace_marked_text_state(
                    marked_text_ptr=marked_text_ptr,
                    typing_attributes_ptr=typing_attributes_ptr,
                )
                if not _apply_marked_text_via_document(
                    text=text,
                    selected_range=_selected_range,
                    replacement_range=_replacement_range,
                ):
                    active_session.callbacks.deliver_composition(text)
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception("TextInputClient", e, "setMarkedText failed", throttle_key="tic:set_marked")

    set_marked_imp = SET_MARKED_FUNC(_impl_set_marked)
    install_method(
        rt,
        new_cls,
        sel("setMarkedText:selectedRange:replacementRange:"),
        set_marked_imp,
        b"v56@0:8@16{_NSRange=QQ}24{_NSRange=QQ}40",
    )


def _register_insert_text(rt: ctypes.CDLL, new_cls: int) -> None:
    # insertText:replacementRange:
    # v40@0:8@16{_NSRange=QQ}24
    INSERT_TEXT_FUNC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, NSRange)

    def _impl_insert_text(
        _self_ptr: ctypes.c_void_p,
        _cmd: ctypes.c_void_p,
        text_id: int,
        _replacement_range: NSRange,
    ) -> None:
        try:
            text = _extract_string_from_id(text_id)
            active_session = _active_session_or_none()
            if (
                text
                and active_session is not None
                and not _apply_insert_text_via_document(
                    text=text,
                    replacement_range=_replacement_range,
                )
            ):
                active_session.callbacks.deliver_result(text)
            if active_session is not None:
                active_session.clear_marked_text_state()
                active_session.composition_phase = CompositionPhase.IDLE
                active_session.composition_len = 0
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception("TextInputClient", e, "insertText failed", throttle_key="tic:insert_text")

    insert_text_imp = INSERT_TEXT_FUNC(_impl_insert_text)
    install_method(rt, new_cls, sel("insertText:replacementRange:"), insert_text_imp, b"v40@0:8@16{_NSRange=QQ}24")


def _register_unmark_text(rt: ctypes.CDLL, new_cls: int) -> None:
    # unmarkText
    # v16@0:8
    UNMARK_FUNC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

    def _impl_unmark(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> None:
        try:
            active_session = _active_session_or_none()
            if active_session is not None:
                active_session.clear_marked_text_state()
                if not _clear_marked_tracking_via_document():
                    active_session.callbacks.deliver_composition("")
                active_session.composition_phase = CompositionPhase.IDLE
                active_session.composition_len = 0
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception("TextInputClient", e, "unmarkText failed", throttle_key="tic:unmark")

    unmark_imp = UNMARK_FUNC(_impl_unmark)
    install_method(rt, new_cls, sel("unmarkText"), unmark_imp, b"v16@0:8")


def _register_has_marked_text(rt: ctypes.CDLL, new_cls: int) -> None:
    # hasMarkedText -> BOOL
    # B16@0:8
    HAS_MARKED_FUNC = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _impl_has_marked(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> bool:
        loc, length = _active_marked_range()
        result = loc != _NS_NOT_FOUND and length > 0
        return result

    has_marked_imp = HAS_MARKED_FUNC(_impl_has_marked)
    install_method(rt, new_cls, sel("hasMarkedText"), has_marked_imp, b"B16@0:8")


def _register_char_index_for_point(rt: ctypes.CDLL, new_cls: int) -> None:
    # characterIndexForPoint: -> NSUInteger
    # Q32@0:8{CGPoint=dd}16
    CHAR_INDEX_FUNC = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p, CGPoint)

    def _impl_char_index(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p, _point: CGPoint) -> int:
        result = _active_character_index_for_screen_point(float(_point.x), float(_point.y))
        return result

    char_index_imp = CHAR_INDEX_FUNC(_impl_char_index)
    install_method(rt, new_cls, sel("characterIndexForPoint:"), char_index_imp, b"Q32@0:8{CGPoint=dd}16")


def _register_key_down(rt: ctypes.CDLL, new_cls: int) -> None:
    # keyDown: -> void
    # Blender's keyDown: does not call handleEvent:, preventing IME from receiving key events.
    # Intercept here: when a Web text field has focus, route to inputContext first.
    KEY_DOWN_FUNC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    def _impl_key_down(self_ptr: int | None, _cmd: int | None, event_ptr: int | None) -> None:
        try:
            active_session = _active_session_or_none()
            if active_session is not None:
                active_session.in_recomp_path = False
            call_super = True
            if active_session is not None:
                active_session.current_key_event = event_ptr or None
                input_ctx = msg0(ctypes.c_void_p(self_ptr), "inputContext")
                if input_ctx:
                    handled = msg1_bool_result(input_ctx, "handleEvent:", event_ptr)
                    # If IME consumed the event, do not pass through; passing through would cause
                    # Blender to double-process single-character direct commits from third-party IMEs.
                    if handled:
                        call_super = False
                active_session.current_key_event = None
            if call_super:
                super_cls = rt.class_getSuperclass(new_cls)
                if not super_cls:
                    return
                super_imp = rt.class_getMethodImplementation(super_cls, sel("keyDown:"))
                if super_imp:
                    KEY_DOWN_FUNC(super_imp)(self_ptr, _cmd, event_ptr)
        except RECOVERABLE_EXCEPTIONS as e:
            active_session = _active_session_or_none()
            if active_session is not None:
                active_session.current_key_event = None
            ignore_exception("TextInputClient", e, "keyDown failed", throttle_key="tic:key_down")

    key_down_imp = KEY_DOWN_FUNC(_impl_key_down)
    install_method(rt, new_cls, sel("keyDown:"), key_down_imp, b"v24@0:8@16")


def _register_window_level(rt: ctypes.CDLL, new_cls: int) -> None:
    # windowLevel -> NSWindowLevel (NSInteger = long, 8 bytes)
    # l16@0:8
    # Third-party IMEs (WeChat, Sogou, etc.) query this value during activateServer: to determine
    # candidate window z-order; if the method is missing, the IME assumes the client lacks candidate
    # window capability and degrades to passthrough direct insertText
    WINDOW_LEVEL_FUNC = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)

    def _impl_window_level(self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> int:
        try:
            window_ptr = msg0(self_ptr, "window")
            if window_ptr:
                level = objc_send(
                    obj=window_ptr,
                    selector="level",
                    restype=ctypes.c_long,
                    argtypes=[ctypes.c_void_p, ctypes.c_void_p],
                )
                return _objc_int_value(level)
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception("TextInputClient", e, "windowLevel failed", throttle_key="tic:window_level")
        return 0

    window_level_imp = WINDOW_LEVEL_FUNC(_impl_window_level)
    install_method(rt, new_cls, sel("windowLevel"), window_level_imp, b"l16@0:8")


def _register_valid_attributes_for_marked_text(rt: ctypes.CDLL, new_cls: int) -> None:
    # validAttributesForMarkedText -> NSArray*
    # @16@0:8
    # Must include NSMarkedClauseSegmentAttributeName;
    # an empty array is equivalent to "no marked attributes supported", causing third-party IMEs like WeChat to degrade to direct-insert mode
    VALID_ATTRS_FUNC = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    # Create NSString via ObjC runtime to avoid loading Foundation separately
    _nsstring_cls = int(rt.objc_getClass(b"NSString") or 0)
    _attr_names_raw = [
        b"NSMarkedClauseSegment",
        # WeType's isCanInput() checks this attribute to determine if the client supports composition;
        # without it, WeType falls back to direct insertText
        b"NSDictationHiliteMarkedText",
    ]
    _attr_strs: list[int] = [
        _objc_pointer_value(
            objc_send(
                obj=ctypes.c_void_p(_nsstring_cls),
                selector="stringWithUTF8String:",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p],
                args=(name,),
            )
        )
        for name in _attr_names_raw
        if _nsstring_cls
    ]

    _nsarray_cls = int(rt.objc_getClass(b"NSArray") or 0)
    if _attr_strs:
        _obj_c_arr = (ctypes.c_void_p * len(_attr_strs))(*_attr_strs)
        _array_obj = _objc_pointer_value(
            objc_send(
                obj=ctypes.c_void_p(_nsarray_cls),
                selector="alloc",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p],
            )
        )
        if _array_obj:
            _attrs_array: int = _objc_pointer_value(
                objc_send(
                    obj=ctypes.c_void_p(_array_obj),
                    selector="initWithObjects:count:",
                    restype=ctypes.c_void_p,
                    argtypes=[
                        ctypes.c_void_p,
                        ctypes.c_void_p,
                        ctypes.c_void_p,
                        ctypes.c_uint64,
                    ],
                    args=(ctypes.cast(_obj_c_arr, ctypes.c_void_p), len(_attr_strs)),
                )
            )
        else:
            _attrs_array = 0
    else:
        # Fallback: return at least an empty array (better than nil)
        _attrs_array = _objc_pointer_value(
            objc_send(
                obj=ctypes.c_void_p(_nsarray_cls),
                selector="array",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p],
            )
        )

    if _attrs_array:
        _retain_obj(_attrs_array)

    def _impl_valid_attrs(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> int:
        return _attrs_array

    valid_attrs_imp = VALID_ATTRS_FUNC(_impl_valid_attrs)
    install_method(rt, new_cls, sel("validAttributesForMarkedText"), valid_attrs_imp, b"@16@0:8")


def _register_attributed_substring(rt: ctypes.CDLL, new_cls: int) -> None:
    # attributedSubstringForProposedRange:actualRange: -> NSAttributedString*
    # @40@0:8{_NSRange=QQ}16^{_NSRange=QQ}32
    ATTR_SUBSTR_FUNC = ctypes.CFUNCTYPE(
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        NSRange,
        ctypes.c_void_p,
    )
    factory = _attributed_string_factory(rt)
    attr_substr_imp = ATTR_SUBSTR_FUNC(_attributed_substring_callback(factory))
    install_method(
        rt,
        new_cls,
        sel("attributedSubstringForProposedRange:actualRange:"),
        attr_substr_imp,
        b"@40@0:8{_NSRange=QQ}16^{_NSRange=QQ}32",
    )


def _register_do_command_by_selector(rt: ctypes.CDLL, new_cls: int) -> None:
    # doCommandBySelector: -> void
    # v24@0:8:16
    DO_CMD_FUNC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    def _impl_do_command(self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p, action_sel: ctypes.c_void_p) -> None:
        try:
            super_cls = rt.class_getSuperclass(new_cls)
            active_session = _active_session_or_none()
            # In non-composing state, re-dispatch the original keyDown event to the superclass,
            # letting Blender handle editing commands like backspace/enter
            if (
                active_session is not None
                and active_session.current_key_event is not None
                and active_session.composition_phase == CompositionPhase.IDLE
            ):
                if super_cls:
                    super_kd_imp = rt.class_getMethodImplementation(super_cls, sel("keyDown:"))
                    if super_kd_imp:
                        DO_CMD_FUNC(super_kd_imp)(self_ptr, sel("keyDown:"), active_session.current_key_event)
                return
            if not super_cls:
                return
            # Pass unrecognized commands through to super for Blender's native handling of system commands (e.g. Cmd+C/V)
            super_imp = rt.class_getMethodImplementation(super_cls, sel("doCommandBySelector:"))
            if super_imp:
                DO_CMD_FUNC(super_imp)(self_ptr, _cmd, action_sel)
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception("TextInputClient", e, "doCommandBySelector failed", throttle_key="tic:do_cmd")

    do_cmd_imp = DO_CMD_FUNC(_impl_do_command)
    install_method(rt, new_cls, sel("doCommandBySelector:"), do_cmd_imp, b"v24@0:8:16")


def _register_is_kind_of_class(rt: ctypes.CDLL, new_cls: int) -> None:
    # isKindOfClass: -> BOOL
    # c24@0:8@16
    # Diagnostic confirmed: WeChat IME calls isKindOfClass:NSTextView when processing Space key;
    # returning NO causes WeChat to degrade to direct ASCII insert; returning YES triggers composition mode
    IS_KIND_FUNC = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    super_cls = rt.class_getSuperclass(new_cls)
    # Both NSTextView and NSText need to return YES: NSTextView inherits from NSText, and both may be checked
    _nstext_view_cls: int = rt.objc_getClass(b"NSTextView") or 0
    _nstext_cls: int = rt.objc_getClass(b"NSText") or 0

    def _impl_is_kind_of_class(
        self_ptr: ctypes.c_void_p,
        _cmd: ctypes.c_void_p,
        cls_ptr: ctypes.c_void_p,
    ) -> bool:
        cls_int = int(cls_ptr) if cls_ptr else 0
        is_text_cls = bool(cls_int) and (cls_int == _nstext_view_cls or cls_int == _nstext_cls)
        # Under re-composition path, do not masquerade as NSTextView: already-committed text should not be pulled back by WeType
        active_session = _active_session_or_none()
        if is_text_cls and active_session is not None and active_session.in_recomp_path:
            result = False
        elif is_text_cls:
            result = True
        elif super_cls:
            super_imp = rt.class_getMethodImplementation(super_cls, sel("isKindOfClass:"))
            result = bool(IS_KIND_FUNC(super_imp)(self_ptr, _cmd, cls_ptr)) if super_imp else False
        else:
            result = False
        return result

    is_kind_imp = IS_KIND_FUNC(_impl_is_kind_of_class)
    install_method(rt, new_cls, sel("isKindOfClass:"), is_kind_imp, b"c24@0:8@16")


def _register_allows_character_picker(rt: ctypes.CDLL, new_cls: int) -> None:
    # allowsCharacterPickerTouchBarItem → BOOL
    # c16@0:8
    # Optional NSTextInputClient method (macOS 10.14+); WeChat checks via respondsToSelector,
    # False causes degradation to direct-insert mode
    ALLOWS_PICKER_FUNC = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _impl_allows_picker(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> bool:
        return True

    allows_picker_imp = ALLOWS_PICKER_FUNC(_impl_allows_picker)
    install_method(rt, new_cls, sel("allowsCharacterPickerTouchBarItem"), allows_picker_imp, b"c16@0:8")


def _register_is_editable(rt: ctypes.CDLL, new_cls: int) -> None:
    # isEditable → BOOL
    # c16@0:8
    # Diagnostic confirmed: WeChat IME calls respondsToSelector:'isEditable' as the first step during
    # activateServer:; returning NO marks the view as non-editable and WeChat degrades to direct ASCII insert;
    # returning YES triggers candidate-box composition mode
    IS_EDITABLE_FUNC = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _impl_is_editable(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> bool:
        return True

    is_editable_imp = IS_EDITABLE_FUNC(_impl_is_editable)
    install_method(rt, new_cls, sel("isEditable"), is_editable_imp, b"c16@0:8")


def _register_typing_attributes(rt: ctypes.CDLL, new_cls: int) -> None:
    # typingAttributes -> NSDictionary*
    # @16@0:8
    TYPING_ATTRS_FUNC = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    _nsdict_cls = int(rt.objc_getClass(b"NSDictionary") or 0)
    _empty_dict: int = _objc_pointer_value(
        objc_send(
            obj=ctypes.c_void_p(_nsdict_cls),
            selector="dictionary",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        )
    )
    if _empty_dict:
        _retain_obj(_empty_dict)

    def _impl_typing_attributes(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> int:
        active_ptr = _active_typing_attributes_ptr(default_ptr=_empty_dict)
        return active_ptr

    typing_attrs_imp = TYPING_ATTRS_FUNC(_impl_typing_attributes)
    install_method(rt, new_cls, sel("typingAttributes"), typing_attrs_imp, b"@16@0:8")


def _new_candidate_list_touch_bar_item(rt: ctypes.CDLL) -> int:
    clti_cls: int = rt.objc_getClass(b"NSCandidateListTouchBarItem") or 0
    if not clti_cls:
        return 0
    ident_ptr = _objc_string(rt, b"com.nexuswebui.candidatelist")
    if not ident_ptr:
        return 0
    alloc_ptr = _objc_pointer_value(
        objc_send(
            obj=ctypes.c_void_p(clti_cls),
            selector="alloc",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        )
    )
    if not alloc_ptr:
        return 0
    init_ptr = _objc_pointer_value(
        objc_send(
            obj=ctypes.c_void_p(alloc_ptr),
            selector="initWithIdentifier:",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
            args=(ctypes.c_void_p(ident_ptr),),
        )
    )
    if init_ptr:
        _retain_obj(init_ptr)
    return init_ptr


def _register_candidate_list_touch_bar_item(rt: ctypes.CDLL, new_cls: int) -> None:
    # candidateListTouchBarItem → id (NSCandidateListTouchBarItem*)
    # WeChat checks this selector 3 times via respondsToSelector: during activation;
    # returning nil from an actual call may trigger fallback to direct ASCII input mode
    CLTI_FUNC = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

    _clti_obj = _new_candidate_list_touch_bar_item(rt)

    def _impl_clti(_self_ptr: ctypes.c_void_p, _cmd: ctypes.c_void_p) -> int:
        return _clti_obj

    clti_imp = CLTI_FUNC(_impl_clti)
    install_method(rt, new_cls, sel("candidateListTouchBarItem"), clti_imp, b"@16@0:8")


def _register_set_selected_range(rt: ctypes.CDLL, new_cls: int) -> None:
    # setSelectedRange: -> void
    # v32@0:8{_NSRange=QQ}16
    # This selector must exist on the registered text-input class: the macOS IME
    # framework may message it (e.g. WeType after isKindOfClass:NSTextView -> YES,
    # to re-select just-deleted characters and trigger re-composition). We do not
    # maintain a selection range, so the callback is an intentional no-op that
    # simply absorbs the call. Removing it would drop the selector and could break
    # IME registration, so it stays even though it has never been observed firing
    # on the primary path.
    SET_SEL_RANGE_FUNC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, NSRange)

    def _impl_set_selected_range(
        _self_ptr: ctypes.c_void_p,
        _cmd: ctypes.c_void_p,
        new_range: NSRange,
    ) -> None:
        del _self_ptr, _cmd, new_range

    set_sel_range_imp = SET_SEL_RANGE_FUNC(_impl_set_selected_range)
    install_method(rt, new_cls, sel("setSelectedRange:"), set_sel_range_imp, b"v32@0:8{_NSRange=QQ}16")


__all__ = [
    "_register_allows_character_picker",
    "_register_attributed_substring",
    "_register_candidate_list_touch_bar_item",
    "_register_char_index_for_point",
    "_register_do_command_by_selector",
    "_register_first_rect_closure",
    "_register_has_marked_text",
    "_register_insert_text",
    "_register_is_editable",
    "_register_is_kind_of_class",
    "_register_key_down",
    "_register_nsrange_closure",
    "_register_responds_to_selector",
    "_register_set_marked_text",
    "_register_set_marked_text_two_arg",
    "_register_set_selected_range",
    "_register_typing_attributes",
    "_register_unmark_text",
    "_register_valid_attributes_for_marked_text",
    "_register_window_level",
]
