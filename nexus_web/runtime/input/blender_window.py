"""Blender window identity projection shared by host input adapters."""

from __future__ import annotations


def context_window_pointer(context: object) -> int:
    """Return the current Blender window pointer or zero when unavailable."""

    window = getattr(context, "window", None)
    as_pointer = getattr(window, "as_pointer", None)
    if not callable(as_pointer):
        return 0
    value = as_pointer()
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


__all__ = ["context_window_pointer"]
