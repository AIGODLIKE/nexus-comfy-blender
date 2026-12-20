"""Single source for native bridge constants shared with C/C++ code."""

from __future__ import annotations

from enum import IntEnum
from typing import Final

WINDOWS_SHARED_FRAME_CHANNEL_PREFIX: Final = "windows-shm:"
WINDOWS_FRAME_SLOT_FALLBACK: Final = "web_slot"


class RouteAStatus(IntEnum):
    """macOS Route A top-level draw status values carried through the C ABI."""

    OK = 0
    STALE_BRIDGE_SYMBOLS = 2
    NO_GPU_CONTEXT = 3
    NO_FRAMEBUFFER = 4
    INVALID_DRAW_RECT = 5
    FIRST_FRAME_PENDING = 30
    DRAW_RESOURCE_SETUP_FAILED = 31
    SLOT_INDEX_INVALID = 40


class RouteAReceiveStatus(IntEnum):
    """macOS Route A frame receive status values carried through the C ABI."""

    OK = 0
    UNAVAILABLE = 15
    FIRST_FRAME_PENDING = 16
    MACH_RECEIVE_FAILED = 17
    INVALID_MESSAGE = 18
    SURFACE_LOOKUP_FAILED = 19
    GPU_IMPORT_FAILED = 20


class RouteAImportStatus(IntEnum):
    """macOS Route A IOSurface import status values carried through the C ABI."""

    OK = 0
    NULL_IOSURFACE = 1
    INVALID_IOSURFACE_SIZE = 2
    BOOTSTRAP_DEVICE_MISSING = 3
    UNSUPPORTED_PIXEL_FORMAT = 4
    METAL_TEXTURE_IMPORT_FAILED = 5
    WRAPPED_TEXTURE_STORAGE_ALLOC_FAILED = 6
    WRAPPED_TEXTURE_SENTINEL_CORRUPTED = 7
    WRAPPED_TEXTURE_HANDLE_MISMATCH = 8
    FIRST_FRAME_PENDING = 16


class WindowsImportStatus(IntEnum):
    """Windows-only GPU import statuses carried through the shared frame result."""

    SOURCE_TOKEN_TERMINAL = 1001
    GPU_COPY_PENDING = 1002


__all__ = [
    "RouteAImportStatus",
    "RouteAReceiveStatus",
    "RouteAStatus",
    "WindowsImportStatus",
    "WINDOWS_FRAME_SLOT_FALLBACK",
    "WINDOWS_SHARED_FRAME_CHANNEL_PREFIX",
]
