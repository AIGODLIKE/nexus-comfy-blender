from __future__ import annotations

import ctypes
from typing import Protocol, cast

from ......contracts.dynlib import load_cdll_candidates
from ......contracts.errors import ignore_exception
from ......contracts.platform import is_macos
from .._type_aliases import CtypesArgType, CtypesReturnType, ObjcMessageArg, ObjcReturnValue

IS_MACOS = is_macos()

objc: ctypes.CDLL | None = None

if IS_MACOS:
    objc_lib = load_cdll_candidates(
        ("objc", "/usr/lib/libobjc.dylib"),
        required=True,
        tag="ime.macos.objc",
        domain="ime",
        on_ignored=ignore_exception,
    )
    if objc_lib is None:
        raise RuntimeError("objc runtime unavailable on macOS")
    objc = objc_lib

    objc_lib.objc_getClass.argtypes = [ctypes.c_char_p]
    objc_lib.objc_getClass.restype = ctypes.c_void_p
    objc_lib.sel_registerName.argtypes = [ctypes.c_char_p]
    objc_lib.sel_registerName.restype = ctypes.c_void_p
    objc_lib.object_getClass.argtypes = [ctypes.c_void_p]
    objc_lib.object_getClass.restype = ctypes.c_void_p

    objc_lib.objc_allocateClassPair.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    objc_lib.objc_allocateClassPair.restype = ctypes.c_void_p

    objc_lib.objc_registerClassPair.argtypes = [ctypes.c_void_p]
    objc_lib.objc_registerClassPair.restype = None

    objc_lib.objc_disposeClassPair.argtypes = [ctypes.c_void_p]
    objc_lib.objc_disposeClassPair.restype = None

    objc_lib.objc_getProtocol.argtypes = [ctypes.c_char_p]
    objc_lib.objc_getProtocol.restype = ctypes.c_void_p

    objc_lib.class_addProtocol.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    objc_lib.class_addProtocol.restype = ctypes.c_bool

    objc_lib.class_addMethod.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
    objc_lib.class_addMethod.restype = ctypes.c_bool

    objc_lib.object_setClass.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    objc_lib.object_setClass.restype = ctypes.c_void_p

    objc_lib.class_getName.argtypes = [ctypes.c_void_p]
    objc_lib.class_getName.restype = ctypes.c_char_p

    objc_lib.sel_getName.argtypes = [ctypes.c_void_p]
    objc_lib.sel_getName.restype = ctypes.c_char_p

    objc_lib.class_getSuperclass.argtypes = [ctypes.c_void_p]
    objc_lib.class_getSuperclass.restype = ctypes.c_void_p

    objc_lib.class_getMethodImplementation.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    objc_lib.class_getMethodImplementation.restype = ctypes.c_void_p


class NSPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class NSSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class NSRect(ctypes.Structure):
    _fields_ = [("origin", NSPoint), ("size", NSSize)]


class NSRange(ctypes.Structure):
    _fields_ = [("location", ctypes.c_ulong), ("length", ctypes.c_ulong)]


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def require_objc() -> ctypes.CDLL:
    if objc is None:
        raise RuntimeError("objc runtime unavailable")
    return objc


def sel(name: str | bytes) -> ctypes.c_void_p:
    rt = require_objc()
    return cast(ctypes.c_void_p, rt.sel_registerName(name.encode("utf-8") if isinstance(name, str) else name))


def cls(name: str | bytes) -> ctypes.c_void_p:
    rt = require_objc()
    return cast(ctypes.c_void_p, rt.objc_getClass(name.encode("utf-8") if isinstance(name, str) else name))


class _ObjcMsgSendPort(Protocol):
    argtypes: list[CtypesArgType]
    restype: CtypesReturnType

    def __call__(self, *args: ObjcMessageArg) -> ObjcReturnValue: ...


def objc_send(
    *,
    obj: ctypes.c_void_p,
    selector: str,
    restype: CtypesReturnType,
    argtypes: list[CtypesArgType],
    args: tuple[ObjcMessageArg, ...] = (),
) -> ObjcReturnValue:
    """Unified objc_msgSend entry point; explicitly configures ABI signature on every call."""
    rt = require_objc()
    msg_send = cast(_ObjcMsgSendPort, rt.objc_msgSend)
    msg_send.argtypes = argtypes
    msg_send.restype = restype
    return msg_send(obj, sel(selector), *args)


def msg0(obj: ctypes.c_void_p, selector: str) -> ctypes.c_void_p:
    return cast(
        ctypes.c_void_p,
        objc_send(
            obj=obj,
            selector=selector,
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        ),
    )


def msg0_void(obj: ctypes.c_void_p, selector: str) -> None:
    objc_send(
        obj=obj,
        selector=selector,
        restype=None,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )


def msg0_double(obj: ctypes.c_void_p, selector: str) -> float:
    value = objc_send(
        obj=obj,
        selector=selector,
        restype=ctypes.c_double,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )
    return float(cast(float, value))


def msg0_nsrect(obj: ctypes.c_void_p, selector: str) -> NSRect:
    return cast(
        NSRect,
        objc_send(
            obj=obj,
            selector=selector,
            restype=NSRect,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        ),
    )


def msg0_ulong(obj: ctypes.c_void_p, selector: str) -> int:
    value = objc_send(
        obj=obj,
        selector=selector,
        restype=ctypes.c_ulong,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )
    return int(cast(int | ctypes.c_ulong, value))


def msg0_c_char_p(obj: ctypes.c_void_p, selector: str) -> bytes | None:
    value = objc_send(
        obj=obj,
        selector=selector,
        restype=ctypes.c_char_p,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )
    if value is None:
        return None
    return cast(bytes, value)


def msg1(
    obj: ctypes.c_void_p,
    selector: str,
    arg1: ObjcMessageArg,
    arg1_type: CtypesArgType = ctypes.c_void_p,
) -> ctypes.c_void_p:
    return cast(
        ctypes.c_void_p,
        objc_send(
            obj=obj,
            selector=selector,
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, arg1_type],
            args=(arg1,),
        ),
    )


def msg1_ulong(obj: ctypes.c_void_p, selector: str, arg1: int) -> ctypes.c_void_p:
    return msg1(obj, selector, arg1, ctypes.c_ulong)


def msg1_bool_result(obj: ctypes.c_void_p, selector: str, arg1: ObjcMessageArg) -> bool:
    return bool(
        objc_send(
            obj=obj,
            selector=selector,
            restype=ctypes.c_bool,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
            args=(arg1,),
        )
    )


def msg1_nspoint(obj: ctypes.c_void_p, selector: str, point: NSPoint) -> NSPoint:
    return cast(
        NSPoint,
        objc_send(
            obj=obj,
            selector=selector,
            restype=NSPoint,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, NSPoint],
            args=(point,),
        ),
    )


__all__ = [
    "CGPoint",
    "IS_MACOS",
    "NSPoint",
    "NSRect",
    "NSRange",
    "NSSize",
    "cls",
    "objc_send",
    "msg0",
    "msg0_c_char_p",
    "msg0_double",
    "msg0_nsrect",
    "msg0_ulong",
    "msg0_void",
    "msg1",
    "msg1_bool_result",
    "msg1_nspoint",
    "msg1_ulong",
    "require_objc",
    "sel",
]
