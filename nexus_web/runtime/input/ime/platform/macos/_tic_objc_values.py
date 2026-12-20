"""ObjC value extraction, libffi/memory helpers and the character-index query port
for the NSTextInputClient backend."""

from __future__ import annotations

import ctypes
import platform
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeGuard, runtime_checkable

from ......contracts.dynlib import load_cdll_candidates
from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...text_ranges import python_range_from_utf16, utf16_offset
from .._type_aliases import HostHandle
from ..common.document_snapshot import clamp_document_index
from ._objc_runtime import objc_send
from ._tic_document import _active_cursor_pos, _active_marked_range, _active_text_snapshot
from ._tic_runtime import _NS_NOT_FOUND, _active_session_or_none, _active_widget, _objc_pointer_value
from .platform_api import NSRange, cls, msg0, msg0_c_char_p, msg1_bool_result
from .positioning import screen_to_window_pixels
from .session_state import get_active_composition_rect_buffer


@runtime_checkable
class _CharacterIndexQueryPort(Protocol):
    def ime_get_query_region_origin(self) -> tuple[float, float]: ...

    def ime_get_query_drag_offset(self) -> tuple[float, float]: ...

    def ime_get_character_index_for_local_point(self, *, x: float, y: float) -> int: ...


def _is_character_index_query_port(value: object) -> TypeGuard[_CharacterIndexQueryPort]:
    return (
        callable(getattr(value, "ime_get_query_region_origin", None))
        and callable(getattr(value, "ime_get_query_drag_offset", None))
        and callable(getattr(value, "ime_get_character_index_for_local_point", None))
    )


def _active_character_index_query_port(
    widget: HostHandle | None,
) -> (
    tuple[
        Callable[[], tuple[float, float]],
        Callable[[], tuple[float, float]],
        Callable[..., int],
    ]
    | None
):
    if not _is_character_index_query_port(widget):
        return None
    region_origin = widget.ime_get_query_region_origin
    drag_offset = widget.ime_get_query_drag_offset
    character_index = widget.ime_get_character_index_for_local_point
    return (region_origin, drag_offset, character_index)


def _active_character_index_for_screen_point(screen_x: float, screen_y: float) -> int:
    session = _active_session_or_none()
    snapshot = _active_text_snapshot()
    if snapshot is None:
        return _active_cursor_pos()
    if session is None:
        return utf16_offset(snapshot.text, _active_cursor_pos())
    text_len = len(snapshot.text)
    fallback_index = clamp_document_index(
        max(session.last_safe_character_index, _active_cursor_pos()), text_len=text_len
    )
    if session.should_short_circuit_character_index_query:
        return utf16_offset(snapshot.text, fallback_index)
    widget = _active_widget()
    query_port = _active_character_index_query_port(widget)
    if query_port is None:
        return utf16_offset(snapshot.text, fallback_index)
    with session.track_character_index_query():
        if session.should_short_circuit_character_index_query:
            return utf16_offset(snapshot.text, fallback_index)
        window_point = screen_to_window_pixels(screen_x, screen_y, ns_window_ptr=session.ns_window_ptr)
        if window_point is None:
            return utf16_offset(snapshot.text, fallback_index)
        region_origin, drag_offset, character_index = query_port
        region_x, region_y = region_origin()
        drag_x, drag_y = drag_offset()
        local_x = window_point[0] - region_x - drag_x
        local_y = window_point[1] - region_y - drag_y
        try:
            index = character_index(x=local_x, y=local_y)
        except RECOVERABLE_EXCEPTIONS as e:
            ignore_exception("TextInputClient", e, "character index query failed", throttle_key="tic:char_index_query")
            return utf16_offset(snapshot.text, fallback_index)
        clamped_index = clamp_document_index(int(index), text_len=text_len)
        session.last_safe_character_index = clamped_index
        return utf16_offset(snapshot.text, clamped_index)


# Internal utilities
def _extract_string_from_id(obj_ptr: int) -> str:
    """Extract a UTF-8 string from an NSString or NSAttributedString.

    The id parameter received in ctypes callbacks is actually a Python int;
    accepting int here avoids Pyright null-inference errors.
    """
    if not obj_ptr:
        return ""
    try:
        ptr = ctypes.c_void_p(obj_ptr)
        if not msg1_bool_result(ptr, "isKindOfClass:", cls("NSString")):
            # NSAttributedString: call .string to get the underlying NSString
            inner = msg0(ptr, "string")
            if not inner:
                return ""
            ptr = inner
        utf8 = msg0_c_char_p(ptr, "UTF8String")
        return utf8.decode("utf-8") if utf8 else ""
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception("TextInputClient", e, "string extraction failed", throttle_key="tic:extract_string")
        return ""


def _capture_marked_text_state(obj_ptr: int) -> tuple[int, int]:
    if not obj_ptr:
        return (0, 0)
    try:
        ptr = ctypes.c_void_p(obj_ptr)
        if not msg1_bool_result(ptr, "isKindOfClass:", cls("NSAttributedString")):
            return (0, 0)
        retained_marked_text = int(obj_ptr)
        _retain_obj(retained_marked_text)
        typing_attributes_ptr = _objc_pointer_value(
            objc_send(
                obj=ptr,
                selector="attributesAtIndex:effectiveRange:",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p],
                args=(0, ctypes.c_void_p(0)),
            )
        )
        if typing_attributes_ptr:
            _retain_obj(typing_attributes_ptr)
        return (retained_marked_text, typing_attributes_ptr)
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception("TextInputClient", e, "capture marked-text state failed", throttle_key="tic:capture_marked")
        return (0, 0)


def _objc_string(rt: ctypes.CDLL, value: bytes) -> int:
    nsstring_cls = int(rt.objc_getClass(b"NSString") or 0)
    if not nsstring_cls:
        return 0
    return _objc_pointer_value(
        objc_send(
            obj=ctypes.c_void_p(nsstring_cls),
            selector="stringWithUTF8String:",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p],
            args=(value,),
        )
    )


def _new_attributed_string(
    rt: ctypes.CDLL,
    attributed_string_class: int,
    string_ptr: int,
    *,
    autorelease: bool,
) -> int:
    if not attributed_string_class or not string_ptr:
        return 0
    alloc_ptr = _objc_pointer_value(
        objc_send(
            obj=ctypes.c_void_p(attributed_string_class),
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
            selector="initWithString:",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
            args=(ctypes.c_void_p(string_ptr),),
        )
    )
    if not init_ptr or not autorelease:
        return init_ptr
    autoreleased_ptr = _objc_pointer_value(
        objc_send(
            obj=ctypes.c_void_p(init_ptr),
            selector="autorelease",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        )
    )
    return autoreleased_ptr or init_ptr


@dataclass(frozen=True, slots=True)
class _AttributedStringFactory:
    rt: ctypes.CDLL
    attributed_string_class: int
    empty_attributed_string: int

    def create(self, text: str) -> int:
        if not text or not self.attributed_string_class:
            return self.empty_attributed_string
        string_ptr = _objc_string(self.rt, text.encode("utf-8"))
        result = _new_attributed_string(
            self.rt,
            self.attributed_string_class,
            string_ptr,
            autorelease=True,
        )
        return result or self.empty_attributed_string


def _attributed_string_factory(rt: ctypes.CDLL) -> _AttributedStringFactory:
    attributed_string_class = int(rt.objc_getClass(b"NSAttributedString") or 0)
    empty_string = _objc_string(rt, b"") if attributed_string_class else 0
    empty_attributed_string = _new_attributed_string(
        rt,
        attributed_string_class,
        empty_string,
        autorelease=False,
    )
    if empty_attributed_string:
        _retain_obj(empty_attributed_string)
    return _AttributedStringFactory(rt, attributed_string_class, empty_attributed_string)


def _active_marked_attributed_substring_for_range(proposed_range: NSRange) -> tuple[int, tuple[int, int]]:
    session = _active_session_or_none()
    if session is None or session.marked_text_ptr == 0:
        return (0, (0, 0))
    marked_start, marked_len = _active_marked_range()
    if marked_start == _NS_NOT_FOUND or marked_len <= 0:
        return (0, (0, 0))
    request_start = max(0, int(proposed_range.location))
    request_end = request_start + max(0, int(proposed_range.length))
    marked_end = marked_start + marked_len
    overlap_start = max(request_start, marked_start)
    overlap_end = min(request_end, marked_end)
    if overlap_end <= overlap_start:
        return (0, (0, 0))
    snapshot = _active_text_snapshot()
    if snapshot is not None:
        start, end = python_range_from_utf16(snapshot.text, overlap_start, overlap_end - overlap_start)
        overlap_start = utf16_offset(snapshot.text, start)
        overlap_end = utf16_offset(snapshot.text, end)
    relative_range = NSRange(location=overlap_start - marked_start, length=overlap_end - overlap_start)
    try:
        substring_ptr = _objc_pointer_value(
            objc_send(
                obj=ctypes.c_void_p(session.marked_text_ptr),
                selector="attributedSubstringFromRange:",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p, NSRange],
                args=(relative_range,),
            )
        )
        return (substring_ptr, (overlap_start, overlap_end - overlap_start))
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception(
            "TextInputClient",
            e,
            "read marked attributed substring failed",
            throttle_key="tic:marked_attr_substring",
        )
        return (0, (0, 0))


def _active_typing_attributes_ptr(*, default_ptr: int) -> int:
    session = _active_session_or_none()
    if session is not None and session.typing_attributes_ptr:
        return session.typing_attributes_ptr
    return default_ptr


# libffi memory layout constants: ffi_cif/closure buffer sizes and protocol struct byte counts
_FFI_CIF_BUF_SIZE: int = 256  # upper bound for ffi_cif struct; 256 has ample margin
_NSRANGE_BYTES: int = 16  # sizeof(NSRange) = 2 x NSUInteger (uint64)
_CGRECT_BYTES: int = 32  # sizeof(CGRect) = 4 x double (CGPoint + CGSize)


def _write_nsrange_pointer(target_ptr: ctypes.c_void_p | int | None, *, location: int, length: int) -> None:
    ptr_value = 0
    if isinstance(target_ptr, ctypes.c_void_p):
        ptr_value = int(target_ptr.value or 0)
    elif isinstance(target_ptr, int):
        ptr_value = target_ptr
    if ptr_value <= 0:
        return
    range_buf = NSRange(location=ctypes.c_ulong(location), length=ctypes.c_ulong(length))
    ctypes.memmove(ptr_value, ctypes.byref(range_buf), _NSRANGE_BYTES)


def _copy_first_rect_result(*, ret_p: ctypes.c_void_p, args_p: ctypes.c_void_p) -> None:
    composition_rect = get_active_composition_rect_buffer()
    ctypes.memmove(ret_p, composition_rect, _CGRECT_BYTES)

    arg_values = ctypes.cast(args_p, ctypes.POINTER(ctypes.c_void_p))
    requested_range = ctypes.cast(arg_values[2], ctypes.POINTER(NSRange)).contents
    actual_range_value = ctypes.cast(arg_values[3], ctypes.POINTER(ctypes.c_void_p)).contents.value
    if actual_range_value is None:
        return
    _write_nsrange_pointer(
        actual_range_value,
        location=int(requested_range.location),
        length=int(requested_range.length),
    )


def _load_libffi_env(tag: str) -> tuple[ctypes.CDLL, type[ctypes.Structure], int]:
    """Load libffi, define the shared FfiType struct, and detect ABI. Used by two closure IMP registrations."""
    libffi = load_cdll_candidates(
        ("/usr/lib/libffi.dylib",),
        required=True,
        tag=tag,
        domain="ime",
        on_ignored=ignore_exception,
    )
    if libffi is None:
        raise RuntimeError("libffi unavailable")

    class _FfiType(ctypes.Structure):
        pass

    _FfiType._fields_ = [
        ("size", ctypes.c_size_t),
        ("alignment", ctypes.c_ushort),
        ("type", ctypes.c_ushort),
        ("elements", ctypes.POINTER(ctypes.POINTER(_FfiType))),
    ]

    ffi_abi = 1 if platform.machine() == "arm64" else 2
    return libffi, _FfiType, ffi_abi


def _retain_obj(ptr: int) -> None:
    """Call retain on an ObjC object, extending its lifetime until module unload."""
    objc_send(
        obj=ctypes.c_void_p(ptr),
        selector="retain",
        restype=ctypes.c_void_p,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )


__all__ = [
    "_AttributedStringFactory",
    "_FFI_CIF_BUF_SIZE",
    "_NSRANGE_BYTES",
    "_active_character_index_for_screen_point",
    "_active_marked_attributed_substring_for_range",
    "_active_typing_attributes_ptr",
    "_attributed_string_factory",
    "_capture_marked_text_state",
    "_copy_first_rect_result",
    "_extract_string_from_id",
    "_load_libffi_env",
    "_objc_string",
    "_retain_obj",
    "_write_nsrange_pointer",
]
