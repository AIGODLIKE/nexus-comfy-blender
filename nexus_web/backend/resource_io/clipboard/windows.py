"""Windows clipboard bitmap reader with PNG-first and DIB fallback behavior."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from typing import Final

from ....contracts.dynlib import load_windll
from ....contracts.errors import ignore_exception
from .windows_memory import load_kernel32, read_global_handle_bytes

_DYLIB_DOMAIN = "web.backend"
_CF_DIB: Final = 8
_CF_PNG_FORMAT_NAME: Final = "PNG"


def read_clipboard_bitmap_png() -> bytes | None:
    user32 = _load_user32()
    kernel32 = load_kernel32()
    if user32 is None or kernel32 is None:
        return None
    try:
        if not bool(user32.OpenClipboard(None)):
            return None
        try:
            png_bytes = _read_direct_png_bytes(user32, kernel32)
            dib_bytes = None if png_bytes is not None else _read_cf_dib_bytes(user32, kernel32)
        finally:
            user32.CloseClipboard()
        if png_bytes is not None:
            return png_bytes
        if dib_bytes is None:
            return None
        from .windows_wic import dib_bytes_to_png

        return dib_bytes_to_png(dib_bytes)
    except (OSError, AttributeError, ValueError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to read Windows clipboard bitmap",
            throttle_key="NexusWebBackend:clipboard_windows_bitmap",
        )
        return None


def _read_direct_png_bytes(user32: ctypes.CDLL, kernel32: ctypes.CDLL) -> bytes | None:
    png_format = user32.RegisterClipboardFormatW(_CF_PNG_FORMAT_NAME)
    if not png_format or not bool(user32.IsClipboardFormatAvailable(png_format)):
        return None
    handle = user32.GetClipboardData(png_format)
    if not handle:
        return None
    return read_global_handle_bytes(kernel32, int(handle))


def _read_cf_dib_bytes(user32: ctypes.CDLL, kernel32: ctypes.CDLL) -> bytes | None:
    if not bool(user32.IsClipboardFormatAvailable(_CF_DIB)):
        return None
    handle = user32.GetClipboardData(_CF_DIB)
    if not handle:
        return None
    return read_global_handle_bytes(kernel32, int(handle))


def _load_user32() -> ctypes.CDLL | None:
    user32 = load_windll(
        "user32",
        required=False,
        tag="backend.resource_clipboard.user32",
        domain=_DYLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )
    if user32 is None:
        return None
    try:
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterClipboardFormatW.restype = wintypes.UINT
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows clipboard user32 APIs",
            throttle_key="NexusWebBackend:clipboard_resource_user32",
        )
        return None
    return user32


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(category, exc, message, throttle_key="NexusWebBackend:clipboard_resource:dylib")


__all__ = ["read_clipboard_bitmap_png"]
