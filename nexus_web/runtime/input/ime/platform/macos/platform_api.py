from __future__ import annotations

import ctypes

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ._objc_runtime import (
    IS_MACOS,
    CGPoint,
    NSPoint,
    NSRange,
    NSRect,
    NSSize,
    cls,
    msg0,
    msg0_c_char_p,
    msg0_double,
    msg0_nsrect,
    msg0_void,
    msg1_bool_result,
    msg1_nspoint,
    require_objc,
    sel,
)
from ._objc_runtime import (
    msg0_ulong as _msg0_ulong,
)
from ._objc_runtime import (
    msg1_ulong as _msg1_ulong,
)

__all__ = [
    "CGPoint",
    "IS_MACOS",
    "NSPoint",
    "NSRect",
    "NSRange",
    "NSSize",
    "cls",
    "get_blender_window",
    "msg0",
    "msg0_c_char_p",
    "msg0_double",
    "msg0_nsrect",
    "msg0_void",
    "msg1_bool_result",
    "msg1_nspoint",
    "require_objc",
    "sel",
]


def get_blender_window() -> tuple[ctypes.c_void_p, ctypes.c_void_p] | None:
    """Get the Blender main window and its contentView."""
    try:
        ns_app = msg0(cls("NSApplication"), "sharedApplication")
        if not ns_app:
            return None
        window = msg0(ns_app, "keyWindow") or msg0(ns_app, "mainWindow")
        if not window:
            windows = msg0(ns_app, "windows")
            if windows:
                count = _msg0_ulong(windows, "count")
                if count > 0:
                    window = _msg1_ulong(windows, "objectAtIndex:", 0)
        if not window:
            return None
        content_view = msg0(window, "contentView")
        if not content_view:
            return None
        return (window, content_view)
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception(
            "ExceptionPolicy",
            e,
            "recoverable fallback path",
            throttle_key="platform_api:get_blender_window",
        )
        return None
