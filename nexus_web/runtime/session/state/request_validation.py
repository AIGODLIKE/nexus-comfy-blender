"""Web session request validation helpers."""

from __future__ import annotations

import math
from typing import cast

from ....cef.protocol import validate_control_token
from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.session import WebSessionRequest
from ...geometry import WebSessionGeometry, validate_web_session_geometry
from ...window_target import normalize_window_key


def browser_state_key(request: WebSessionRequest) -> str:
    key = request.browser_state_key or _plugin_scope_key(request.plugin_id)
    try:
        return validate_control_token(key, label="browser_state_key")
    except ValueError as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_BROWSER_STATE_KEY, str(exc)) from exc


def validate_session_request(request: WebSessionRequest) -> None:
    if not request.plugin_id:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web session requires a plugin_id.")
    if not request.client_key:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web session requires a client_key.")
    if not request.source.value:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web session requires a source.")
    display_refresh_hz = cast(object, request.display_refresh_hz)
    if display_refresh_hz is not None and (
        isinstance(display_refresh_hz, bool)
        or not isinstance(display_refresh_hz, (int, float))
        or not math.isfinite(display_refresh_hz)
        or display_refresh_hz <= 1.0
        or display_refresh_hz > 1000.0
    ):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web session display_refresh_hz must be a valid refresh rate.",
        )
    cef_target_fps = cast(object, request.cef_target_fps)
    if isinstance(cef_target_fps, bool) or not isinstance(cef_target_fps, int) or not 30 <= cef_target_fps <= 144:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web session cef_target_fps must be an integer between 30 and 144.",
        )
    validate_web_session_geometry(
        WebSessionGeometry(
            rect=request.rect,
            css_viewport_size=request.css_viewport_size,
            pixel_size=request.pixel_size,
            scale_factor=request.scale_factor,
        )
    )


def _plugin_scope_key(plugin_id: str) -> str:
    return f"plugin/{plugin_id}"


__all__ = ["browser_state_key", "normalize_window_key", "validate_session_request"]
