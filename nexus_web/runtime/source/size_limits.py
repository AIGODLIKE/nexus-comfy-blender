"""Shared Web logical size limits."""

from __future__ import annotations

# 4096px: the largest power-of-two GPU texture that is universally supported
# across the GPU families Blender targets; going higher risks allocation failure
# on integrated graphics or older drivers.
MAX_WEB_WINDOW_DIMENSION = 4096
MAX_WEB_WINDOW_AREA = MAX_WEB_WINDOW_DIMENSION * MAX_WEB_WINDOW_DIMENSION

__all__ = ["MAX_WEB_WINDOW_AREA", "MAX_WEB_WINDOW_DIMENSION"]
