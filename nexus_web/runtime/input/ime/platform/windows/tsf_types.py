"""Windows TSF ctypes types, GUIDs, and constants."""

from __future__ import annotations

import ctypes
import uuid
from _ctypes import CFuncPtr
from collections.abc import Callable
from ctypes import POINTER, byref, c_long, c_ubyte, c_ulong, c_void_p, wintypes
from typing import cast

from .._type_aliases import CtypesArgType, CtypesReturnType
from .platform_api import POINT, RECT

HRESULT = c_long
ULONG = c_ulong

_S_OK = 0
_S_FALSE = 1
_E_NOTIMPL = 0x80004001
_E_NOINTERFACE = 0x80004002
_E_FAIL = 0x80004005
_E_INVALIDARG = 0x80070057
_RPC_E_CHANGED_MODE = 0x80010106

_COINIT_APARTMENTTHREADED = 0x2
_CLSCTX_INPROC_SERVER = 0x1
_TF_POPF_ALL = 0x0001

_TS_LF_SYNC = 0x1
_TS_LF_READ = 0x2
_TS_LF_READWRITE = 0x6

_TS_IAS_QUERYONLY = 0x2

_TS_AS_TEXT_CHANGE = 0x1
_TS_AS_SEL_CHANGE = 0x2
_TS_AS_LAYOUT_CHANGE = 0x4

_TS_DEFAULT_SELECTION = 0xFFFFFFFF
_TS_AE_END = 0x2
_TS_RT_PLAIN = 0

_TS_LC_CHANGE = 0x1
_TS_VIEW_COOKIE = 1
_GXFPF_ROUND_NEAREST = 0x1
_GXFPF_NEAREST = 0x2


def _make_itf_hresult(code: int, *, severity: int) -> int:
    return ((severity & 0x1) << 31) | (0x4 << 16) | (code & 0xFFFF)


_TS_E_INVALIDPOS = _make_itf_hresult(0x0200, severity=1)
_TS_E_NOLOCK = _make_itf_hresult(0x0201, severity=1)
_TS_E_INVALIDARG = _make_itf_hresult(0x0204, severity=1)
_TS_E_NOSELECTION = _make_itf_hresult(0x0205, severity=1)
_TS_E_NOLAYOUT = _make_itf_hresult(0x0206, severity=1)
_TS_E_INVALIDPOINT = _make_itf_hresult(0x0207, severity=1)
_TS_E_SYNCHRONOUS = _make_itf_hresult(0x0208, severity=1)
_TS_S_ASYNC = _make_itf_hresult(0x0300, severity=0)


def _hresult(value: int) -> int:
    return int(c_long(value).value)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", c_ubyte * 8),
    ]


class _TS_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwDynamicFlags", wintypes.DWORD),
        ("dwStaticFlags", wintypes.DWORD),
    ]


class _TS_TEXTCHANGE(ctypes.Structure):
    _fields_ = [
        ("acpStart", wintypes.LONG),
        ("acpOldEnd", wintypes.LONG),
        ("acpNewEnd", wintypes.LONG),
    ]


class _TS_SELECTIONSTYLE(ctypes.Structure):
    _fields_ = [
        ("ase", wintypes.INT),
        ("fInterimChar", wintypes.BOOL),
    ]


class _TS_SELECTION_ACP(ctypes.Structure):
    _fields_ = [
        ("acpStart", wintypes.LONG),
        ("acpEnd", wintypes.LONG),
        ("style", _TS_SELECTIONSTYLE),
    ]


class _TS_RUNINFO(ctypes.Structure):
    _fields_ = [
        ("uCount", ULONG),
        ("type", wintypes.INT),
    ]


def _guid(value: str) -> _GUID:
    parsed = uuid.UUID(value)
    data4 = (c_ubyte * 8)(*parsed.bytes[8:])
    return _GUID(
        Data1=(parsed.time_low & 0xFFFFFFFF),
        Data2=(parsed.time_mid & 0xFFFF),
        Data3=(parsed.time_hi_version & 0xFFFF),
        Data4=data4,
    )


def _guid_equals(left: _GUID, right: _GUID) -> bool:
    return ctypes.string_at(byref(left), ctypes.sizeof(_GUID)) == ctypes.string_at(byref(right), ctypes.sizeof(_GUID))


_IID_IUNKNOWN = _guid("00000000-0000-0000-C000-000000000046")
_CLSID_TF_THREAD_MGR = _guid("529A9E6B-6587-4F23-AB9E-9C7D683E3C50")
_IID_ITF_THREAD_MGR = _guid("AA80E801-2021-11D2-93E0-0060B067B86E")
_IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK = _guid("5F20AA40-B57A-4F34-96AB-3576F377CC79")
_IID_ITF_RANGE_ACP = _guid("057A6296-029B-4154-B79A-0D461D4EA94C")
_IID_ITEXT_STORE_ACP = _guid("28888fe3-c2a0-483a-a3ea-8cb1ce51ff3d")
_IID_ITEXT_STORE_ACP_SINK = _guid("22d44c94-a419-4542-a272-ae26093ececf")

_ITF_COMPOSITION_VIEW_GET_RANGE_METHOD_INDEX = 4
_ITF_RANGE_ACP_GET_EXTENT_METHOD_INDEX = 25


def _make_callback_type(restype: CtypesReturnType, *argtypes: CtypesArgType) -> type[CFuncPtr]:
    factory = cast(Callable[..., type[CFuncPtr]], ctypes.CFUNCTYPE)
    return factory(restype, *argtypes)


class _TextStoreVTable(ctypes.Structure):
    pass


class _TextStoreObject(ctypes.Structure):
    _fields_ = [("lpVtbl", POINTER(_TextStoreVTable))]


class _ContextOwnerCompositionSinkVTable(ctypes.Structure):
    pass


class _ContextOwnerCompositionSinkObject(ctypes.Structure):
    _fields_ = [("lpVtbl", POINTER(_ContextOwnerCompositionSinkVTable))]


_QueryInterfaceFunc = _make_callback_type(HRESULT, c_void_p, POINTER(_GUID), POINTER(c_void_p))
_AddRefFunc = _make_callback_type(ULONG, c_void_p)
_ReleaseFunc = _make_callback_type(ULONG, c_void_p)

_TextStoreAdviseSinkFunc = _make_callback_type(HRESULT, c_void_p, POINTER(_GUID), c_void_p, wintypes.DWORD)
_TextStoreUnadviseSinkFunc = _make_callback_type(HRESULT, c_void_p, c_void_p)
_TextStoreRequestLockFunc = _make_callback_type(HRESULT, c_void_p, wintypes.DWORD, POINTER(HRESULT))
_TextStoreGetStatusFunc = _make_callback_type(HRESULT, c_void_p, POINTER(_TS_STATUS))
_TextStoreQueryInsertFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.LONG,
    wintypes.LONG,
    ULONG,
    POINTER(wintypes.LONG),
    POINTER(wintypes.LONG),
)
_TextStoreGetSelectionFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    ULONG,
    ULONG,
    POINTER(_TS_SELECTION_ACP),
    POINTER(ULONG),
)
_TextStoreSetSelectionFunc = _make_callback_type(HRESULT, c_void_p, ULONG, POINTER(_TS_SELECTION_ACP))
_TextStoreGetTextFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.LONG,
    wintypes.LONG,
    c_void_p,
    ULONG,
    POINTER(ULONG),
    POINTER(_TS_RUNINFO),
    ULONG,
    POINTER(ULONG),
    POINTER(wintypes.LONG),
)
_TextStoreSetTextFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.DWORD,
    wintypes.LONG,
    wintypes.LONG,
    c_void_p,
    ULONG,
    POINTER(_TS_TEXTCHANGE),
)
_TextStoreGetFormattedTextFunc = _make_callback_type(HRESULT, c_void_p, wintypes.LONG, wintypes.LONG, POINTER(c_void_p))
_TextStoreGetEmbeddedFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.LONG,
    POINTER(_GUID),
    POINTER(_GUID),
    POINTER(c_void_p),
)
_TextStoreQueryInsertEmbeddedFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    POINTER(_GUID),
    c_void_p,
    POINTER(wintypes.BOOL),
)
_TextStoreInsertEmbeddedFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.DWORD,
    wintypes.LONG,
    wintypes.LONG,
    c_void_p,
    POINTER(_TS_TEXTCHANGE),
)
_TextStoreInsertTextAtSelectionFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.DWORD,
    c_void_p,
    ULONG,
    POINTER(wintypes.LONG),
    POINTER(wintypes.LONG),
    POINTER(_TS_TEXTCHANGE),
)
_TextStoreInsertEmbeddedAtSelectionFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.DWORD,
    c_void_p,
    POINTER(wintypes.LONG),
    POINTER(wintypes.LONG),
    POINTER(_TS_TEXTCHANGE),
)
_TextStoreRequestSupportedAttrsFunc = _make_callback_type(HRESULT, c_void_p, wintypes.DWORD, ULONG, c_void_p)
_TextStoreRequestAttrsAtPositionFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.LONG,
    ULONG,
    c_void_p,
    wintypes.DWORD,
)
_TextStoreRequestAttrsTransitioningAtPositionFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.LONG,
    ULONG,
    c_void_p,
    wintypes.DWORD,
)
_TextStoreFindNextAttrTransitionFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.LONG,
    wintypes.LONG,
    ULONG,
    c_void_p,
    wintypes.DWORD,
    POINTER(wintypes.LONG),
    POINTER(wintypes.BOOL),
    POINTER(wintypes.LONG),
)
_TextStoreRetrieveRequestedAttrsFunc = _make_callback_type(HRESULT, c_void_p, ULONG, c_void_p, POINTER(ULONG))
_TextStoreGetEndACPFunc = _make_callback_type(HRESULT, c_void_p, POINTER(wintypes.LONG))
_TextStoreGetActiveViewFunc = _make_callback_type(HRESULT, c_void_p, POINTER(wintypes.DWORD))
_TextStoreGetACPFromPointFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.DWORD,
    POINTER(POINT),
    wintypes.DWORD,
    POINTER(wintypes.LONG),
)
_TextStoreGetTextExtFunc = _make_callback_type(
    HRESULT,
    c_void_p,
    wintypes.DWORD,
    wintypes.LONG,
    wintypes.LONG,
    POINTER(RECT),
    POINTER(wintypes.BOOL),
)
_TextStoreGetScreenExtFunc = _make_callback_type(HRESULT, c_void_p, wintypes.DWORD, POINTER(RECT))
_TextStoreGetWndFunc = _make_callback_type(HRESULT, c_void_p, wintypes.DWORD, POINTER(wintypes.HWND))

_OnStartCompositionFunc = _make_callback_type(HRESULT, c_void_p, c_void_p, POINTER(wintypes.BOOL))
_OnUpdateCompositionFunc = _make_callback_type(HRESULT, c_void_p, c_void_p, c_void_p)
_OnEndCompositionFunc = _make_callback_type(HRESULT, c_void_p, c_void_p)


_TextStoreVTable._fields_ = [
    ("QueryInterface", _QueryInterfaceFunc),
    ("AddRef", _AddRefFunc),
    ("Release", _ReleaseFunc),
    ("AdviseSink", _TextStoreAdviseSinkFunc),
    ("UnadviseSink", _TextStoreUnadviseSinkFunc),
    ("RequestLock", _TextStoreRequestLockFunc),
    ("GetStatus", _TextStoreGetStatusFunc),
    ("QueryInsert", _TextStoreQueryInsertFunc),
    ("GetSelection", _TextStoreGetSelectionFunc),
    ("SetSelection", _TextStoreSetSelectionFunc),
    ("GetText", _TextStoreGetTextFunc),
    ("SetText", _TextStoreSetTextFunc),
    ("GetFormattedText", _TextStoreGetFormattedTextFunc),
    ("GetEmbedded", _TextStoreGetEmbeddedFunc),
    ("QueryInsertEmbedded", _TextStoreQueryInsertEmbeddedFunc),
    ("InsertEmbedded", _TextStoreInsertEmbeddedFunc),
    ("InsertTextAtSelection", _TextStoreInsertTextAtSelectionFunc),
    ("InsertEmbeddedAtSelection", _TextStoreInsertEmbeddedAtSelectionFunc),
    ("RequestSupportedAttrs", _TextStoreRequestSupportedAttrsFunc),
    ("RequestAttrsAtPosition", _TextStoreRequestAttrsAtPositionFunc),
    ("RequestAttrsTransitioningAtPosition", _TextStoreRequestAttrsTransitioningAtPositionFunc),
    ("FindNextAttrTransition", _TextStoreFindNextAttrTransitionFunc),
    ("RetrieveRequestedAttrs", _TextStoreRetrieveRequestedAttrsFunc),
    ("GetEndACP", _TextStoreGetEndACPFunc),
    ("GetActiveView", _TextStoreGetActiveViewFunc),
    ("GetACPFromPoint", _TextStoreGetACPFromPointFunc),
    ("GetTextExt", _TextStoreGetTextExtFunc),
    ("GetScreenExt", _TextStoreGetScreenExtFunc),
    ("GetWnd", _TextStoreGetWndFunc),
]

_ContextOwnerCompositionSinkVTable._fields_ = [
    ("QueryInterface", _QueryInterfaceFunc),
    ("AddRef", _AddRefFunc),
    ("Release", _ReleaseFunc),
    ("OnStartComposition", _OnStartCompositionFunc),
    ("OnUpdateComposition", _OnUpdateCompositionFunc),
    ("OnEndComposition", _OnEndCompositionFunc),
]

GUID = _GUID
TS_STATUS = _TS_STATUS
TS_TEXTCHANGE = _TS_TEXTCHANGE
TS_SELECTIONSTYLE = _TS_SELECTIONSTYLE
TS_SELECTION_ACP = _TS_SELECTION_ACP
TS_RUNINFO = _TS_RUNINFO
guid_equals = _guid_equals
hresult = _hresult
make_callback_type = _make_callback_type

S_OK = _S_OK
S_FALSE = _S_FALSE
E_NOTIMPL = _E_NOTIMPL
E_NOINTERFACE = _E_NOINTERFACE
E_FAIL = _E_FAIL
E_INVALIDARG = _E_INVALIDARG
RPC_E_CHANGED_MODE = _RPC_E_CHANGED_MODE

COINIT_APARTMENTTHREADED = _COINIT_APARTMENTTHREADED
CLSCTX_INPROC_SERVER = _CLSCTX_INPROC_SERVER
TF_POPF_ALL = _TF_POPF_ALL

TS_LF_SYNC = _TS_LF_SYNC
TS_LF_READ = _TS_LF_READ
TS_LF_READWRITE = _TS_LF_READWRITE
TS_IAS_QUERYONLY = _TS_IAS_QUERYONLY
TS_AS_TEXT_CHANGE = _TS_AS_TEXT_CHANGE
TS_AS_SEL_CHANGE = _TS_AS_SEL_CHANGE
TS_AS_LAYOUT_CHANGE = _TS_AS_LAYOUT_CHANGE
TS_DEFAULT_SELECTION = _TS_DEFAULT_SELECTION
TS_AE_END = _TS_AE_END
TS_RT_PLAIN = _TS_RT_PLAIN
TS_LC_CHANGE = _TS_LC_CHANGE
TS_VIEW_COOKIE = _TS_VIEW_COOKIE
GXFPF_ROUND_NEAREST = _GXFPF_ROUND_NEAREST
GXFPF_NEAREST = _GXFPF_NEAREST

TS_E_INVALIDPOS = _TS_E_INVALIDPOS
TS_E_NOLOCK = _TS_E_NOLOCK
TS_E_INVALIDARG = _TS_E_INVALIDARG
TS_E_NOSELECTION = _TS_E_NOSELECTION
TS_E_NOLAYOUT = _TS_E_NOLAYOUT
TS_E_INVALIDPOINT = _TS_E_INVALIDPOINT
TS_E_SYNCHRONOUS = _TS_E_SYNCHRONOUS
TS_S_ASYNC = _TS_S_ASYNC

IID_IUNKNOWN = _IID_IUNKNOWN
CLSID_TF_THREAD_MGR = _CLSID_TF_THREAD_MGR
IID_ITF_THREAD_MGR = _IID_ITF_THREAD_MGR
IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK = _IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK
IID_ITF_RANGE_ACP = _IID_ITF_RANGE_ACP
IID_ITEXT_STORE_ACP = _IID_ITEXT_STORE_ACP
IID_ITEXT_STORE_ACP_SINK = _IID_ITEXT_STORE_ACP_SINK

ITF_COMPOSITION_VIEW_GET_RANGE_METHOD_INDEX = _ITF_COMPOSITION_VIEW_GET_RANGE_METHOD_INDEX
ITF_RANGE_ACP_GET_EXTENT_METHOD_INDEX = _ITF_RANGE_ACP_GET_EXTENT_METHOD_INDEX

TextStoreVTable = _TextStoreVTable
TextStoreObject = _TextStoreObject
ContextOwnerCompositionSinkVTable = _ContextOwnerCompositionSinkVTable
ContextOwnerCompositionSinkObject = _ContextOwnerCompositionSinkObject
QueryInterfaceFunc = _QueryInterfaceFunc
AddRefFunc = _AddRefFunc
ReleaseFunc = _ReleaseFunc
TextStoreAdviseSinkFunc = _TextStoreAdviseSinkFunc
TextStoreUnadviseSinkFunc = _TextStoreUnadviseSinkFunc
TextStoreRequestLockFunc = _TextStoreRequestLockFunc
TextStoreGetStatusFunc = _TextStoreGetStatusFunc
TextStoreQueryInsertFunc = _TextStoreQueryInsertFunc
TextStoreGetSelectionFunc = _TextStoreGetSelectionFunc
TextStoreSetSelectionFunc = _TextStoreSetSelectionFunc
TextStoreGetTextFunc = _TextStoreGetTextFunc
TextStoreSetTextFunc = _TextStoreSetTextFunc
TextStoreGetFormattedTextFunc = _TextStoreGetFormattedTextFunc
TextStoreGetEmbeddedFunc = _TextStoreGetEmbeddedFunc
TextStoreQueryInsertEmbeddedFunc = _TextStoreQueryInsertEmbeddedFunc
TextStoreInsertEmbeddedFunc = _TextStoreInsertEmbeddedFunc
TextStoreInsertTextAtSelectionFunc = _TextStoreInsertTextAtSelectionFunc
TextStoreInsertEmbeddedAtSelectionFunc = _TextStoreInsertEmbeddedAtSelectionFunc
TextStoreRequestSupportedAttrsFunc = _TextStoreRequestSupportedAttrsFunc
TextStoreRequestAttrsAtPositionFunc = _TextStoreRequestAttrsAtPositionFunc
TextStoreRequestAttrsTransitioningAtPositionFunc = _TextStoreRequestAttrsTransitioningAtPositionFunc
TextStoreFindNextAttrTransitionFunc = _TextStoreFindNextAttrTransitionFunc
TextStoreRetrieveRequestedAttrsFunc = _TextStoreRetrieveRequestedAttrsFunc
TextStoreGetEndACPFunc = _TextStoreGetEndACPFunc
TextStoreGetActiveViewFunc = _TextStoreGetActiveViewFunc
TextStoreGetACPFromPointFunc = _TextStoreGetACPFromPointFunc
TextStoreGetTextExtFunc = _TextStoreGetTextExtFunc
TextStoreGetScreenExtFunc = _TextStoreGetScreenExtFunc
TextStoreGetWndFunc = _TextStoreGetWndFunc
OnStartCompositionFunc = _OnStartCompositionFunc
OnUpdateCompositionFunc = _OnUpdateCompositionFunc
OnEndCompositionFunc = _OnEndCompositionFunc

__all__ = [
    "AddRefFunc",
    "CLSID_TF_THREAD_MGR",
    "CLSCTX_INPROC_SERVER",
    "COINIT_APARTMENTTHREADED",
    "ContextOwnerCompositionSinkObject",
    "ContextOwnerCompositionSinkVTable",
    "E_FAIL",
    "E_INVALIDARG",
    "E_NOINTERFACE",
    "E_NOTIMPL",
    "GUID",
    "GXFPF_NEAREST",
    "GXFPF_ROUND_NEAREST",
    "HRESULT",
    "IID_ITEXT_STORE_ACP",
    "IID_ITEXT_STORE_ACP_SINK",
    "IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK",
    "IID_ITF_RANGE_ACP",
    "IID_ITF_THREAD_MGR",
    "IID_IUNKNOWN",
    "ITF_COMPOSITION_VIEW_GET_RANGE_METHOD_INDEX",
    "ITF_RANGE_ACP_GET_EXTENT_METHOD_INDEX",
    "OnEndCompositionFunc",
    "OnStartCompositionFunc",
    "OnUpdateCompositionFunc",
    "QueryInterfaceFunc",
    "RPC_E_CHANGED_MODE",
    "ReleaseFunc",
    "S_FALSE",
    "S_OK",
    "TF_POPF_ALL",
    "TS_AS_LAYOUT_CHANGE",
    "TS_AS_SEL_CHANGE",
    "TS_AS_TEXT_CHANGE",
    "TS_AE_END",
    "TS_DEFAULT_SELECTION",
    "TS_E_INVALIDARG",
    "TS_E_INVALIDPOINT",
    "TS_E_INVALIDPOS",
    "TS_E_NOLAYOUT",
    "TS_E_NOLOCK",
    "TS_E_NOSELECTION",
    "TS_E_SYNCHRONOUS",
    "TS_IAS_QUERYONLY",
    "TS_LC_CHANGE",
    "TS_LF_READ",
    "TS_LF_READWRITE",
    "TS_LF_SYNC",
    "TS_RT_PLAIN",
    "TS_RUNINFO",
    "TS_SELECTIONSTYLE",
    "TS_SELECTION_ACP",
    "TS_STATUS",
    "TS_S_ASYNC",
    "TS_TEXTCHANGE",
    "TS_VIEW_COOKIE",
    "TextStoreAdviseSinkFunc",
    "TextStoreFindNextAttrTransitionFunc",
    "TextStoreGetACPFromPointFunc",
    "TextStoreGetActiveViewFunc",
    "TextStoreGetEmbeddedFunc",
    "TextStoreGetEndACPFunc",
    "TextStoreGetFormattedTextFunc",
    "TextStoreGetScreenExtFunc",
    "TextStoreGetSelectionFunc",
    "TextStoreGetStatusFunc",
    "TextStoreGetTextExtFunc",
    "TextStoreGetTextFunc",
    "TextStoreGetWndFunc",
    "TextStoreInsertEmbeddedAtSelectionFunc",
    "TextStoreInsertEmbeddedFunc",
    "TextStoreInsertTextAtSelectionFunc",
    "TextStoreObject",
    "TextStoreQueryInsertEmbeddedFunc",
    "TextStoreQueryInsertFunc",
    "TextStoreRequestAttrsAtPositionFunc",
    "TextStoreRequestAttrsTransitioningAtPositionFunc",
    "TextStoreRequestLockFunc",
    "TextStoreRequestSupportedAttrsFunc",
    "TextStoreRetrieveRequestedAttrsFunc",
    "TextStoreSetSelectionFunc",
    "TextStoreSetTextFunc",
    "TextStoreUnadviseSinkFunc",
    "TextStoreVTable",
    "ULONG",
    "guid_equals",
    "hresult",
    "make_callback_type",
]
