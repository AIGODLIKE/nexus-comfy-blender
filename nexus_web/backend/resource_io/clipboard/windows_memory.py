"""Shared Windows global-memory bindings for clipboard and WIC adapters."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes

from ....contracts.dynlib import load_windll
from ....contracts.errors import ignore_exception

_DYLIB_DOMAIN = "web.backend"


def read_global_handle_bytes(kernel32: ctypes.CDLL, handle: int) -> bytes | None:
    if not handle:
        return None
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        return None
    try:
        size = int(kernel32.GlobalSize(handle))
        if size <= 0:
            return None
        return ctypes.string_at(pointer, size)
    finally:
        kernel32.GlobalUnlock(handle)


def load_kernel32() -> ctypes.CDLL | None:
    kernel32 = load_windll(
        "kernel32",
        required=False,
        tag="backend.resource_clipboard.kernel32",
        domain=_DYLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )
    if kernel32 is None:
        return None
    try:
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalSize.restype = ctypes.c_size_t
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows clipboard kernel32 APIs",
            throttle_key="NexusWebBackend:clipboard_resource_kernel32",
        )
        return None
    return kernel32


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(category, exc, message, throttle_key="NexusWebBackend:clipboard_resource:dylib")


__all__ = ["load_kernel32", "read_global_handle_bytes"]
