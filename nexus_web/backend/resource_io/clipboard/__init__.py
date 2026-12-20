"""Platform-neutral clipboard bitmap reader."""

from __future__ import annotations

from ....contracts.platform import is_macos, is_windows


def read_clipboard_bitmap_png() -> bytes | None:
    if is_macos():
        from .macos import read_clipboard_bitmap_png as read_macos_clipboard_bitmap_png

        return read_macos_clipboard_bitmap_png()
    if is_windows():
        from .windows import read_clipboard_bitmap_png as read_windows_clipboard_bitmap_png

        return read_windows_clipboard_bitmap_png()
    return None


__all__ = ["read_clipboard_bitmap_png"]
