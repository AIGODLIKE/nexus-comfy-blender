"""macOS cursor sampling and Web cursor application."""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from functools import cache
from typing import cast

from ....contracts.dynlib import load_cdll_candidates
from ....contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ....contracts.platform import is_macos
from ....runtime.input.blender_window import context_window_pointer as _context_window_pointer
from ....runtime.input.cursor import WebCursorIntent
from ....runtime.input.ime.platform.macos._objc_runtime import NSPoint, NSSize, cls, msg1_bool_result, objc_send, sel
from ....runtime.input.ime.platform.macos.native_window_registry import (
    resolve_native_window,
)
from ....runtime.input.ime.platform.macos.positioning import screen_to_window_pixels
from ....runtime.input.protocol import (
    WEB_POINTER_BUTTON_LEFT,
    WEB_POINTER_BUTTON_MIDDLE,
    WEB_POINTER_BUTTON_NONE,
    WEB_POINTER_BUTTON_RIGHT,
)

_active_web_cursor: ctypes.c_void_p | None = None
_owned_web_cursor: ctypes.c_void_p | None = None

_SYSTEM_CURSOR_SELECTORS = {
    "arrow": "arrowCursor",
    "help": "arrowCursor",
}
_DIAGONAL_RESIZE_POSITIONS = {
    "resize_nesw": (1 << 0) | (1 << 3),  # NSCursorFrameResizePositionTopRight
    "resize_nwse": (1 << 2) | (1 << 3),  # NSCursorFrameResizePositionBottomRight
}
_RESIZE_DIRECTIONS_ALL = (1 << 0) | (1 << 1)


def current_macos_window_cursor_point(context: object) -> tuple[float, float] | None:
    """Return the current cursor point in Blender window pixels on macOS."""

    if not is_macos():
        return None
    window_ptr = _context_window_pointer(context)
    if window_ptr <= 0:
        return None
    try:
        ns_window_ptr = resolve_native_window(window_ptr)
        if ns_window_ptr is None:
            return None
        point = cast(
            NSPoint,
            objc_send(
                obj=cls("NSEvent"),
                selector="mouseLocation",
                restype=NSPoint,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p],
            ),
        )
        return screen_to_window_pixels(float(point.x), float(point.y), ns_window_ptr=ns_window_ptr)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to sample macOS cursor for external file drop",
            throttle_key="NexusWebBackend:cursor_macos",
        )
        return None


def current_macos_pressed_pointer_buttons(context: object) -> int | None:
    """Read the session's current mouse buttons for a live Blender event context."""

    if not is_macos() or _context_window_pointer(context) <= 0:
        return None
    read_button = _quartz_button_state()
    if read_button is None:
        return None
    # Blender modal tools can consume a release while AppKit's activation check
    # prevents readback. Query the login session for the current button state.
    combined_session = 0  # kCGEventSourceStateCombinedSessionState
    buttons = WEB_POINTER_BUTTON_NONE
    for button, mask in enumerate((WEB_POINTER_BUTTON_LEFT, WEB_POINTER_BUTTON_RIGHT, WEB_POINTER_BUTTON_MIDDLE)):
        if read_button(combined_session, button):
            buttons |= mask
    return buttons


@cache
def _quartz_button_state() -> Callable[[int, int], bool] | None:
    graphics = load_cdll_candidates(
        ("CoreGraphics",),
        required=False,
        tag="backend.pointer_buttons.darwin",
        domain="web.backend",
        on_ignored=ignore_exception,
    )
    if graphics is None:
        return None
    read_button = graphics.CGEventSourceButtonState
    read_button.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    read_button.restype = ctypes.c_bool
    return cast(Callable[[int, int], bool], read_button)


def set_macos_web_cursor(
    *,
    kind: str,
    intent: WebCursorIntent | None = None,
) -> bool:
    """Set one AppKit cursor without using the NSCursor push/pop stack."""

    if not is_macos():
        return False
    try:
        objc_send(
            obj=cls("NSApplication"),
            selector="sharedApplication",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        )
        if kind == "custom":
            if intent is None:
                return False
            cursor = _create_custom_cursor(intent)
            if cursor is None:
                return False
            _set_active_web_cursor(cursor, owned=True)
            return True
        position = _DIAGONAL_RESIZE_POSITIONS.get(kind)
        if position is not None:
            cursor = _system_diagonal_resize_cursor(position)
            if cursor:
                _set_active_web_cursor(cursor, owned=False)
                return True
            rgba, width, height, hotspot = _diagonal_resize_bitmap(kind)
            cursor = _create_cursor_from_rgba(
                rgba=rgba,
                width=width,
                height=height,
                hotspot_x=hotspot,
                hotspot_y=hotspot,
                image_scale_factor=2.0,
            )
            if cursor is None:
                return False
            _set_active_web_cursor(cursor, owned=True)
            return True
        selector = _SYSTEM_CURSOR_SELECTORS.get(kind, "arrowCursor")
        cursor = cast(
            ctypes.c_void_p,
            objc_send(
                obj=cls("NSCursor"),
                selector=selector,
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p],
            ),
        )
        if not cursor:
            return False
        _set_active_web_cursor(cursor, owned=False)
        return True
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to set macOS Web cursor",
            throttle_key=f"NexusWebBackend:cursor_macos:set:{kind}",
        )
        return False


def release_macos_web_cursor() -> None:
    global _active_web_cursor, _owned_web_cursor

    active = _active_web_cursor
    owned = _owned_web_cursor
    _active_web_cursor = None
    _owned_web_cursor = None
    try:
        if active:
            arrow = cast(
                ctypes.c_void_p,
                objc_send(
                    obj=cls("NSCursor"),
                    selector="arrowCursor",
                    restype=ctypes.c_void_p,
                    argtypes=[ctypes.c_void_p, ctypes.c_void_p],
                ),
            )
            if arrow:
                objc_send(
                    obj=arrow,
                    selector="set",
                    restype=None,
                    argtypes=[ctypes.c_void_p, ctypes.c_void_p],
                )
    finally:
        if owned:
            _release_objc(owned)


def _set_active_web_cursor(cursor: ctypes.c_void_p, *, owned: bool) -> None:
    global _active_web_cursor, _owned_web_cursor

    previous_owned = _owned_web_cursor
    try:
        objc_send(
            obj=cursor,
            selector="set",
            restype=None,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        )
    except RECOVERABLE_EXCEPTIONS:
        if owned:
            _release_objc(cursor)
        raise
    _active_web_cursor = cursor
    _owned_web_cursor = cursor if owned else None
    if previous_owned and _objc_pointer_value(previous_owned) != _objc_pointer_value(cursor):
        _release_objc(previous_owned)


def _objc_pointer_value(value: ctypes.c_void_p) -> int:
    raw: object = getattr(value, "value", value)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _create_custom_cursor(intent: WebCursorIntent) -> ctypes.c_void_p | None:
    if (
        not intent.valid
        or intent.width <= 0
        or intent.height <= 0
        or len(intent.bgra) != intent.width * intent.height * 4
    ):
        return None
    # CEF sends BGRA. AppKit reads four interleaved 8-bit samples as RGBA.
    rgba = bytearray(intent.bgra)
    rgba[0::4] = intent.bgra[2::4]
    rgba[2::4] = intent.bgra[0::4]
    return _create_cursor_from_rgba(
        rgba=bytes(rgba),
        width=intent.width,
        height=intent.height,
        hotspot_x=intent.hotspot_x,
        hotspot_y=intent.hotspot_y,
        image_scale_factor=intent.image_scale_factor,
    )


def _create_cursor_from_rgba(
    *,
    rgba: bytes,
    width: int,
    height: int,
    hotspot_x: int,
    hotspot_y: int,
    image_scale_factor: float,
) -> ctypes.c_void_p | None:
    scale = max(0.0001, float(image_scale_factor))
    rep = _create_bitmap_rep(width=width, height=height)
    if not rep:
        return None
    image: ctypes.c_void_p | None = None
    try:
        bitmap_data = cast(
            ctypes.c_void_p,
            objc_send(
                obj=rep,
                selector="bitmapData",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p],
            ),
        )
        if not bitmap_data:
            return None
        ctypes.memmove(bitmap_data, rgba, len(rgba))
        image = _create_ns_image(rep, size=NSSize(width / scale, height / scale))
        if not image:
            return None
        return _create_ns_cursor(
            image,
            hotspot=NSPoint(hotspot_x / scale, hotspot_y / scale),
        )
    finally:
        if image:
            _release_objc(image)
        _release_objc(rep)


def _create_bitmap_rep(*, width: int, height: int) -> ctypes.c_void_p | None:
    color_space = cast(
        ctypes.c_void_p,
        objc_send(
            obj=cls("NSString"),
            selector="stringWithUTF8String:",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p],
            args=(b"NSDeviceRGBColorSpace",),
        ),
    )
    allocated = cast(
        ctypes.c_void_p,
        objc_send(
            obj=cls("NSBitmapImageRep"),
            selector="alloc",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        ),
    )
    return cast(
        ctypes.c_void_p,
        objc_send(
            obj=allocated,
            selector=(
                "initWithBitmapDataPlanes:pixelsWide:pixelsHigh:"
                "bitsPerSample:samplesPerPixel:hasAlpha:isPlanar:"
                "colorSpaceName:bitmapFormat:bytesPerRow:bitsPerPixel:"
            ),
            restype=ctypes.c_void_p,
            argtypes=[
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_long,
                ctypes.c_long,
                ctypes.c_long,
                ctypes.c_long,
                ctypes.c_bool,
                ctypes.c_bool,
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_long,
                ctypes.c_long,
            ],
            args=(
                None,
                width,
                height,
                8,
                4,
                True,
                False,
                color_space,
                0,  # Interleaved RGBA with alpha last.
                width * 4,
                32,
            ),
        ),
    )


def _create_ns_image(
    rep: ctypes.c_void_p,
    *,
    size: NSSize,
) -> ctypes.c_void_p | None:
    objc_send(
        obj=rep,
        selector="setSize:",
        restype=None,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p, NSSize],
        args=(size,),
    )
    allocated = cast(
        ctypes.c_void_p,
        objc_send(
            obj=cls("NSImage"),
            selector="alloc",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        ),
    )
    image = cast(
        ctypes.c_void_p,
        objc_send(
            obj=allocated,
            selector="initWithSize:",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, NSSize],
            args=(size,),
        ),
    )
    if not image:
        return None
    objc_send(
        obj=image,
        selector="addRepresentation:",
        restype=None,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
        args=(rep,),
    )
    return image


def _create_ns_cursor(
    image: ctypes.c_void_p,
    *,
    hotspot: NSPoint,
) -> ctypes.c_void_p | None:
    allocated = cast(
        ctypes.c_void_p,
        objc_send(
            obj=cls("NSCursor"),
            selector="alloc",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        ),
    )
    cursor = cast(
        ctypes.c_void_p,
        objc_send(
            obj=allocated,
            selector="initWithImage:hotSpot:",
            restype=ctypes.c_void_p,
            argtypes=[
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                NSPoint,
            ],
            args=(image, hotspot),
        ),
    )
    return cursor or None


def _system_diagonal_resize_cursor(position: int) -> ctypes.c_void_p | None:
    cursor_class = cls("NSCursor")
    selector = "frameResizeCursorFromPosition:inDirections:"
    # AppKit added this cursor API in macOS 15.
    if not msg1_bool_result(cursor_class, "respondsToSelector:", sel(selector)):
        return None
    return cast(
        ctypes.c_void_p,
        objc_send(
            obj=cursor_class,
            selector=selector,
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong],
            args=(position, _RESIZE_DIRECTIONS_ALL),
        ),
    )


def _diagonal_resize_bitmap(kind: str) -> tuple[bytes, int, int, int]:
    size = 44
    last = size - 1
    pixels = bytearray(size * size * 4)
    for y in range(size):
        for x in range(size):
            along = abs(x + y - last)
            across = abs(x - y)
            if kind == "resize_nesw":
                along, across = across, along
            # Each head widens toward the center; its larger white triangle outlines it.
            edge = along + 2 * across
            offset = (y * size + x) * 4
            if along >= 7 and edge <= 28:
                pixels[offset : offset + 4] = b"\x18\x18\x18\xff"
            elif along >= 4 and edge <= 34:
                pixels[offset : offset + 4] = b"\xff\xff\xff\xff"
    return bytes(pixels), size, size, size // 2


def _release_objc(value: ctypes.c_void_p) -> None:
    objc_send(
        obj=value,
        selector="release",
        restype=None,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )


__all__ = [
    "current_macos_pressed_pointer_buttons",
    "current_macos_window_cursor_point",
    "release_macos_web_cursor",
    "set_macos_web_cursor",
]
