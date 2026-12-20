"""Platform-neutral Blender display queries."""

from .common import normalize_display_refresh_hz, web_frame_rate_for_refresh_hz
from .metrics import (
    current_display_refresh_hz,
    current_ui_scale,
    current_web_frame_rate,
    current_web_window_display_scale,
    highest_display_refresh_hz,
)

__all__ = [
    "current_display_refresh_hz",
    "current_ui_scale",
    "current_web_frame_rate",
    "current_web_window_display_scale",
    "highest_display_refresh_hz",
    "normalize_display_refresh_hz",
    "web_frame_rate_for_refresh_hz",
]
