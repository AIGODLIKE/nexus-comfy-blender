"""System clipboard file-list readers for external Web file paste."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from pathlib import Path

from ...contracts.dynlib import load_windll
from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...contracts.platform import is_macos, is_windows

CF_HDROP = 15
_DYLIB_DOMAIN = "web.backend"


def current_clipboard_file_paths() -> tuple[Path, ...]:
    """Return file paths currently copied in Finder / Explorer."""

    if is_macos():
        return _macos_clipboard_file_paths()
    if is_windows():
        return _windows_clipboard_file_paths()
    return ()


def _macos_clipboard_file_paths() -> tuple[Path, ...]:
    try:
        from ...runtime.input.ime.platform.macos._objc_runtime import (
            cls,
            msg0,
            msg0_c_char_p,
            msg0_ulong,
            msg0_void,
            msg1_ulong,
            objc_send,
        )

        # Blender's main thread is not a Cocoa event loop, so no autorelease
        # pool can be assumed: own one for the whole read, and release the one
        # +1 object (the classes array) as soon as the pasteboard read returns.
        pool = msg0(msg0(cls("NSAutoreleasePool"), "alloc"), "init")
        if not pool:
            return ()
        try:
            pasteboard = msg0(cls("NSPasteboard"), "generalPasteboard")
            if not pasteboard:
                return ()
            nsurl_class = cls("NSURL")
            nsarray_class = cls("NSArray")
            class_values = (ctypes.c_void_p * 1)(nsurl_class)
            class_array = objc_send(
                obj=nsarray_class,
                selector="alloc",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p],
            )
            if not class_array:
                return ()
            classes = objc_send(
                obj=_void_p(class_array),
                selector="initWithObjects:count:",
                restype=ctypes.c_void_p,
                argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong],
                args=(ctypes.cast(class_values, ctypes.c_void_p), 1),
            )
            if not classes:
                return ()
            try:
                urls = objc_send(
                    obj=pasteboard,
                    selector="readObjectsForClasses:options:",
                    restype=ctypes.c_void_p,
                    argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
                    args=(_void_p(classes), ctypes.c_void_p(0)),
                )
            finally:
                msg0_void(_void_p(classes), "release")
            if not urls:
                return ()
            paths: list[Path] = []
            count = msg0_ulong(_void_p(urls), "count")
            for index in range(count):
                url = msg1_ulong(_void_p(urls), "objectAtIndex:", index)
                path_string = msg0(url, "path")
                if not path_string:
                    continue
                raw = msg0_c_char_p(path_string, "UTF8String")
                if raw:
                    paths.append(Path(raw.decode("utf-8")))
            return tuple(paths)
        finally:
            msg0_void(pool, "drain")
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to read macOS clipboard file paths",
            throttle_key="NexusWebBackend:clipboard_macos",
        )
        return ()


def _windows_clipboard_file_paths() -> tuple[Path, ...]:
    user32 = _load_user32()
    shell32 = _load_shell32()
    if user32 is None or shell32 is None:
        return ()
    try:
        if not bool(user32.IsClipboardFormatAvailable(CF_HDROP)):
            return ()
        if not bool(user32.OpenClipboard(None)):
            return ()
        try:
            handle = user32.GetClipboardData(CF_HDROP)
            if not handle:
                return ()
            count = int(shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0))
            paths: list[Path] = []
            for index in range(count):
                length = int(shell32.DragQueryFileW(handle, index, None, 0))
                if length <= 0:
                    continue
                buffer = ctypes.create_unicode_buffer(length + 1)
                copied = int(shell32.DragQueryFileW(handle, index, buffer, length + 1))
                if copied > 0:
                    paths.append(Path(buffer.value))
            return tuple(paths)
        finally:
            user32.CloseClipboard()
    except (OSError, AttributeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to read Windows clipboard file paths",
            throttle_key="NexusWebBackend:clipboard_windows",
        )
        return ()


def _load_user32() -> ctypes.CDLL | None:
    user32 = load_windll(
        "user32",
        required=False,
        tag="backend.clipboard.user32",
        domain=_DYLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )
    if user32 is None:
        return None
    try:
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows clipboard APIs",
            throttle_key="NexusWebBackend:clipboard_user32",
        )
        return None
    return user32


def _load_shell32() -> ctypes.CDLL | None:
    shell32 = load_windll(
        "shell32",
        required=False,
        tag="backend.clipboard.shell32",
        domain=_DYLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )
    if shell32 is None:
        return None
    try:
        shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        shell32.DragQueryFileW.restype = wintypes.UINT
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows HDROP APIs",
            throttle_key="NexusWebBackend:clipboard_shell32",
        )
        return None
    return shell32


def _void_p(value: object) -> ctypes.c_void_p:
    raw = getattr(value, "value", value)
    return ctypes.c_void_p(int(raw)) if isinstance(raw, int) and raw > 0 else ctypes.c_void_p(0)


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(
        category,
        exc,
        message,
        throttle_key="NexusWebBackend:clipboard:dylib",
    )


__all__ = ["current_clipboard_file_paths"]
