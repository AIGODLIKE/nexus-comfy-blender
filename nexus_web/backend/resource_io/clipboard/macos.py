"""macOS NSPasteboard bitmap reader."""

from __future__ import annotations

import ctypes
from typing import Final, cast

from ....contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception


def read_clipboard_bitmap_png() -> bytes | None:
    try:
        from ....runtime.input.ime.platform.macos._objc_runtime import cls, msg0, msg0_void

        pool = msg0(msg0(cls("NSAutoreleasePool"), "alloc"), "init")
        if not pool:
            return None
        try:
            pasteboard = msg0(cls("NSPasteboard"), "generalPasteboard")
            if not pasteboard:
                return None
            png_data = _pasteboard_data_for_uti(pasteboard, b"public.png")
            if png_data:
                return _nsdata_to_bytes(png_data)
            tiff_data = _pasteboard_data_for_uti(pasteboard, b"public.tiff")
            if not tiff_data:
                return None
            return _tiff_data_to_png_bytes(tiff_data)
        finally:
            msg0_void(pool, "drain")
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to read macOS clipboard bitmap",
            throttle_key="NexusWebBackend:clipboard_macos_bitmap",
        )
        return None


def _pasteboard_data_for_uti(pasteboard: ctypes.c_void_p, uti: bytes) -> ctypes.c_void_p:
    from ....runtime.input.ime.platform.macos._objc_runtime import cls, objc_send

    type_string = objc_send(
        obj=cls("NSString"),
        selector="stringWithUTF8String:",
        restype=ctypes.c_void_p,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p],
        args=(uti,),
    )
    if not type_string:
        return ctypes.c_void_p(0)
    return cast(
        ctypes.c_void_p,
        objc_send(
            obj=pasteboard,
            selector="dataForType:",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
            args=(type_string,),
        ),
    )


_NS_BITMAP_IMAGE_FILE_TYPE_PNG: Final = 4


def _tiff_data_to_png_bytes(tiff_data: ctypes.c_void_p) -> bytes | None:
    from ....runtime.input.ime.platform.macos._objc_runtime import cls, objc_send

    rep = objc_send(
        obj=cls("NSBitmapImageRep"),
        selector="imageRepWithData:",
        restype=ctypes.c_void_p,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
        args=(tiff_data,),
    )
    if not rep:
        return None
    empty_properties = objc_send(
        obj=cls("NSDictionary"),
        selector="dictionary",
        restype=ctypes.c_void_p,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )
    png_data = objc_send(
        obj=cast(ctypes.c_void_p, rep),
        selector="representationUsingType:properties:",
        restype=ctypes.c_void_p,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p],
        args=(_NS_BITMAP_IMAGE_FILE_TYPE_PNG, empty_properties),
    )
    if not png_data:
        return None
    return _nsdata_to_bytes(cast(ctypes.c_void_p, png_data))


def _nsdata_to_bytes(data: ctypes.c_void_p) -> bytes | None:
    from ....runtime.input.ime.platform.macos._objc_runtime import msg0_ulong, objc_send

    length = msg0_ulong(data, "length")
    if length <= 0:
        return None
    pointer = objc_send(
        obj=data,
        selector="bytes",
        restype=ctypes.c_void_p,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )
    if not pointer:
        return None
    buffer = ctypes.create_string_buffer(length)
    ctypes.memmove(buffer, cast(int, pointer), length)
    return buffer.raw


__all__ = ["read_clipboard_bitmap_png"]
