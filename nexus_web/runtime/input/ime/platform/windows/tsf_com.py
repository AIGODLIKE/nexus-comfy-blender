"""Windows TSF COM call helpers."""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import POINTER, byref, c_size_t, c_ssize_t, c_void_p, wintypes
from typing import cast

from ......contracts.errors import report_exception
from .._type_aliases import CtypesArgType
from .platform_api import IS_WINDOWS, POINT, RECT, load_optional_windll
from .tsf_types import (
    E_INVALIDARG,
    E_NOINTERFACE,
    GUID,
    HRESULT,
    IID_IUNKNOWN,
    ITF_COMPOSITION_VIEW_GET_RANGE_METHOD_INDEX,
    ITF_RANGE_ACP_GET_EXTENT_METHOD_INDEX,
    S_OK,
    TF_POPF_ALL,
    TS_LC_CHANGE,
    TS_STATUS,
    TS_TEXTCHANGE,
    AddRefFunc,
    QueryInterfaceFunc,
    ReleaseFunc,
    _guid,
    guid_equals,
    hresult,
    make_callback_type,
)


def _get_ole32() -> ctypes.CDLL | None:
    if not IS_WINDOWS:
        return None
    ole32 = load_optional_windll("ole32", "ime.windows.ole32")
    if ole32 is None:
        return None
    try:
        ole32.CoInitializeEx.argtypes = [c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = HRESULT
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None
        ole32.CoCreateInstance.argtypes = [
            POINTER(GUID),
            c_void_p,
            wintypes.DWORD,
            POINTER(GUID),
            POINTER(c_void_p),
        ]
        ole32.CoCreateInstance.restype = HRESULT
        return ole32
    except (AttributeError, OSError) as exc:
        report_exception(
            "IMETSF",
            exc,
            "load ole32 bindings failed",
            severity="ignorable",
            capture_stack=False,
            throttle_key="IMETSF:ole32:load",
        )
        return None


def _invoke_hresult_method(
    pointer: c_void_p,
    index: int,
    argtypes: tuple[CtypesArgType, ...],
    args: tuple[object, ...],
) -> int:
    vtable = ctypes.cast(pointer, POINTER(POINTER(c_void_p)))[0]
    address = int(ctypes.cast(vtable[index], c_void_p).value or 0)
    prototype = cast(Callable[[int], Callable[..., int]], make_callback_type(HRESULT, c_void_p, *argtypes))
    return int(prototype(address)(pointer, *args))


def _write_interface_pointer(target: c_void_p, value: c_void_p | None) -> None:
    ctypes.cast(target, POINTER(c_void_p))[0] = value or c_void_p()


def _read_guid(target: c_void_p) -> GUID:
    return cast(GUID, ctypes.cast(target, POINTER(GUID))[0])


def _write_long(target: c_void_p, value: int) -> None:
    ctypes.cast(target, POINTER(wintypes.LONG))[0] = wintypes.LONG(value)


def _write_ulong(target: c_void_p, value: int) -> None:
    ctypes.cast(target, POINTER(wintypes.DWORD))[0] = wintypes.DWORD(value)


def _write_bool(target: c_void_p, value: bool) -> None:
    ctypes.cast(target, POINTER(wintypes.BOOL))[0] = wintypes.BOOL(value)


def _write_hresult(target: c_void_p, value: int) -> None:
    ctypes.cast(target, POINTER(HRESULT))[0] = HRESULT(hresult(value))


def _write_rect(target: c_void_p, rect: tuple[int, int, int, int]) -> None:
    rect_ptr = ctypes.cast(target, POINTER(RECT))
    rect_ptr[0].left = rect[0]
    rect_ptr[0].top = rect[1]
    rect_ptr[0].right = rect[2]
    rect_ptr[0].bottom = rect[3]


def _read_point(target: c_void_p) -> tuple[int, int] | None:
    if not target:
        return None
    point_ptr = ctypes.cast(target, POINTER(POINT))
    return (int(point_ptr[0].x), int(point_ptr[0].y))


def _write_status(target: c_void_p, *, dynamic_flags: int, static_flags: int) -> None:
    status_ptr = ctypes.cast(target, POINTER(TS_STATUS))
    status_ptr[0].dwDynamicFlags = dynamic_flags
    status_ptr[0].dwStaticFlags = static_flags


def _write_hwnd(target: c_void_p, hwnd: int) -> None:
    ctypes.cast(target, POINTER(wintypes.HWND))[0] = wintypes.HWND(hwnd)


def _normalize_pointer(pointer: c_void_p | int | None) -> c_void_p | None:
    if pointer is None:
        return None
    if isinstance(pointer, int):
        return None if pointer == 0 else c_void_p(pointer)
    if pointer.value is None:
        return None
    return pointer


def _query_interface(pointer: c_void_p | int | None, iid: GUID) -> c_void_p | None:
    normalized_pointer = _normalize_pointer(pointer)
    if normalized_pointer is None:
        return None
    target = c_void_p()
    result = _invoke_hresult_method(
        normalized_pointer,
        0,
        (POINTER(GUID), POINTER(c_void_p)),
        (byref(iid), byref(target)),
    )
    if result < 0 or not target.value:
        return None
    return target


def _release(pointer: c_void_p | int | None) -> None:
    normalized_pointer = _normalize_pointer(pointer)
    if normalized_pointer is None:
        return
    _invoke_hresult_method(normalized_pointer, 2, (), ())


def _composition_view_get_range(pointer: c_void_p | int | None) -> c_void_p | None:
    normalized_pointer = _normalize_pointer(pointer)
    if normalized_pointer is None:
        return None
    range_pointer = c_void_p()
    result = _invoke_hresult_method(
        normalized_pointer,
        ITF_COMPOSITION_VIEW_GET_RANGE_METHOD_INDEX,
        (POINTER(c_void_p),),
        (byref(range_pointer),),
    )
    if result < 0 or not range_pointer.value:
        return None
    return range_pointer


def _normalize_acp_extent(anchor: int, count: int) -> tuple[int, int]:
    return (min(anchor, anchor + count), max(anchor, anchor + count))


def _range_acp_get_extent(pointer: c_void_p | int | None) -> tuple[int, int] | None:
    normalized_pointer = _normalize_pointer(pointer)
    if normalized_pointer is None:
        return None
    anchor = wintypes.LONG()
    count = wintypes.LONG()
    result = _invoke_hresult_method(
        normalized_pointer,
        ITF_RANGE_ACP_GET_EXTENT_METHOD_INDEX,
        (POINTER(wintypes.LONG), POINTER(wintypes.LONG)),
        (byref(anchor), byref(count)),
    )
    if result < 0:
        return None
    return _normalize_acp_extent(int(anchor.value), int(count.value))


def _thread_mgr_activate(pointer: c_void_p) -> tuple[int, int]:
    client_id = wintypes.DWORD()
    result = _invoke_hresult_method(pointer, 3, (POINTER(wintypes.DWORD),), (byref(client_id),))
    return result, int(client_id.value)


def _thread_mgr_deactivate(pointer: c_void_p) -> int:
    return _invoke_hresult_method(pointer, 4, (), ())


def _thread_mgr_create_document_mgr(pointer: c_void_p) -> tuple[int, c_void_p | None]:
    target = c_void_p()
    result = _invoke_hresult_method(pointer, 5, (POINTER(c_void_p),), (byref(target),))
    return result, target if target.value else None


def _thread_mgr_set_focus(pointer: c_void_p, document_mgr: c_void_p | None) -> int:
    return _invoke_hresult_method(pointer, 8, (c_void_p,), (document_mgr or c_void_p(),))


def _thread_mgr_associate_focus(
    pointer: c_void_p, hwnd: int, document_mgr: c_void_p | None
) -> tuple[int, c_void_p | None]:
    previous = c_void_p()
    result = _invoke_hresult_method(
        pointer,
        9,
        (wintypes.HWND, c_void_p, POINTER(c_void_p)),
        (wintypes.HWND(hwnd), document_mgr or c_void_p(), byref(previous)),
    )
    return result, previous if previous.value else None


def _document_mgr_create_context(
    pointer: c_void_p,
    *,
    client_id: int,
    punk: c_void_p | None,
) -> tuple[int, c_void_p | None, int]:
    context = c_void_p()
    edit_cookie = wintypes.DWORD()
    result = _invoke_hresult_method(
        pointer,
        3,
        (
            wintypes.DWORD,
            wintypes.DWORD,
            c_void_p,
            POINTER(c_void_p),
            POINTER(wintypes.DWORD),
        ),
        (
            wintypes.DWORD(client_id),
            wintypes.DWORD(0),
            punk or c_void_p(),
            byref(context),
            byref(edit_cookie),
        ),
    )
    return result, (context if context.value else None), int(edit_cookie.value)


def _document_mgr_push(pointer: c_void_p, context: c_void_p) -> int:
    return _invoke_hresult_method(pointer, 4, (c_void_p,), (context,))


def _document_mgr_pop(pointer: c_void_p) -> int:
    return _invoke_hresult_method(pointer, 5, (wintypes.DWORD,), (wintypes.DWORD(TF_POPF_ALL),))


def _sink_on_text_change(pointer: c_void_p, change: TS_TEXTCHANGE) -> int:
    return _invoke_hresult_method(
        pointer,
        3,
        (wintypes.DWORD, POINTER(TS_TEXTCHANGE)),
        (wintypes.DWORD(0), byref(change)),
    )


def _sink_on_selection_change(pointer: c_void_p) -> int:
    return _invoke_hresult_method(pointer, 4, (), ())


def _sink_on_layout_change(pointer: c_void_p, *, view_cookie: int) -> int:
    return _invoke_hresult_method(
        pointer,
        5,
        (wintypes.INT, wintypes.DWORD),
        (wintypes.INT(TS_LC_CHANGE), wintypes.DWORD(view_cookie)),
    )


def _sink_on_lock_granted(pointer: c_void_p, *, lock_flags: int) -> int:
    return _invoke_hresult_method(pointer, 8, (wintypes.DWORD,), (wintypes.DWORD(lock_flags),))


_TRACE_IID = _guid("1cd4c13b-1c36-4191-a70a-7f3e611f367d")
_SOURCE_IID = _guid("4ea48a35-60ae-446f-8fd6-e6a8d82459f7")
_KeyTraceFunc = make_callback_type(HRESULT, c_void_p, c_size_t, c_ssize_t)


class _TraceVTable(ctypes.Structure):
    _fields_ = [
        ("query", QueryInterfaceFunc),
        ("add", AddRefFunc),
        ("release", ReleaseFunc),
        ("down", _KeyTraceFunc),
        ("up", _KeyTraceFunc),
    ]


class _TraceObject(ctypes.Structure):
    _fields_ = [("vtable", POINTER(_TraceVTable))]


class SpaceKeyTrace:
    """Keep the COM sink alive until its owner-thread unsubscription."""

    def __init__(
        self,
        observe: Callable[[bool, int], None] | None,
        *,
        on_key: Callable[[int, bool, int], None] | None = None,
    ) -> None:
        self._observe: Callable[[bool, int], None] | None = observe
        self._on_key: Callable[[int, bool, int], None] | None = on_key
        self._refs = 1
        self._callbacks = (
            QueryInterfaceFunc(self._query),
            AddRefFunc(self._add),
            ReleaseFunc(self._release),
            _KeyTraceFunc(self._down),
            _KeyTraceFunc(self._up),
        )
        self._vtable = _TraceVTable(*self._callbacks)
        self._object = _TraceObject(ctypes.pointer(self._vtable))
        self._pointer = ctypes.cast(ctypes.pointer(self._object), c_void_p)
        self._source: c_void_p | None = None
        self._cookie = wintypes.DWORD(0xFFFFFFFF)

    def install(self, thread_mgr: c_void_p) -> int:
        source = _query_interface(thread_mgr, _SOURCE_IID)
        if source is None:
            return hresult(E_NOINTERFACE)
        result = _invoke_hresult_method(
            source,
            3,
            (POINTER(GUID), c_void_p, POINTER(wintypes.DWORD)),
            (byref(_TRACE_IID), self._pointer, byref(self._cookie)),
        )
        if result < 0:
            _release(source)
        else:
            self._source = source
        return result

    def close(self) -> int:
        self._observe = None
        self._on_key = None
        source = self._source
        if source is None:
            return S_OK
        result = _invoke_hresult_method(source, 4, (wintypes.DWORD,), (self._cookie.value,))
        if result >= 0:
            self._source = None
            _release(source)
        return result

    def _query(self, _: c_void_p, iid: c_void_p, target: c_void_p) -> int:
        if not target:
            return hresult(E_INVALIDARG)
        if iid:
            requested = _read_guid(iid)
            if guid_equals(requested, IID_IUNKNOWN) or guid_equals(requested, _TRACE_IID):
                _write_interface_pointer(target, self._pointer)
                self._refs += 1
                return S_OK
        _write_interface_pointer(target, None)
        return hresult(E_NOINTERFACE)

    def _add(self, _: c_void_p) -> int:
        self._refs += 1
        return self._refs

    def _release(self, _: c_void_p) -> int:
        self._refs = max(0, self._refs - 1)
        return self._refs

    def _down(self, _: c_void_p, key: int, flags: int) -> int:
        observe = self._observe
        if key == 0x20 and observe is not None:
            observe(True, flags)
        on_key = self._on_key
        if on_key is not None:
            on_key(key, True, flags)
        return S_OK

    def _up(self, _: c_void_p, key: int, flags: int) -> int:
        observe = self._observe
        if key == 0x20 and observe is not None:
            observe(False, flags)
        on_key = self._on_key
        if on_key is not None:
            on_key(key, False, flags)
        return S_OK


get_ole32 = _get_ole32
write_interface_pointer = _write_interface_pointer
read_guid = _read_guid
write_long = _write_long
write_ulong = _write_ulong
write_bool = _write_bool
write_hresult = _write_hresult
write_rect = _write_rect
read_point = _read_point
write_status = _write_status
write_hwnd = _write_hwnd
query_interface = _query_interface
release = _release
composition_view_get_range = _composition_view_get_range
range_acp_get_extent = _range_acp_get_extent
thread_mgr_activate = _thread_mgr_activate
thread_mgr_deactivate = _thread_mgr_deactivate
thread_mgr_create_document_mgr = _thread_mgr_create_document_mgr
thread_mgr_set_focus = _thread_mgr_set_focus
thread_mgr_associate_focus = _thread_mgr_associate_focus
document_mgr_create_context = _document_mgr_create_context
document_mgr_push = _document_mgr_push
document_mgr_pop = _document_mgr_pop
sink_on_text_change = _sink_on_text_change
sink_on_selection_change = _sink_on_selection_change
sink_on_layout_change = _sink_on_layout_change
sink_on_lock_granted = _sink_on_lock_granted

__all__ = [
    "SpaceKeyTrace",
    "composition_view_get_range",
    "document_mgr_create_context",
    "document_mgr_pop",
    "document_mgr_push",
    "get_ole32",
    "query_interface",
    "range_acp_get_extent",
    "read_guid",
    "read_point",
    "release",
    "sink_on_layout_change",
    "sink_on_lock_granted",
    "sink_on_selection_change",
    "sink_on_text_change",
    "thread_mgr_activate",
    "thread_mgr_associate_focus",
    "thread_mgr_create_document_mgr",
    "thread_mgr_deactivate",
    "thread_mgr_set_focus",
    "write_bool",
    "write_hresult",
    "write_hwnd",
    "write_interface_pointer",
    "write_long",
    "write_rect",
    "write_status",
    "write_ulong",
]
