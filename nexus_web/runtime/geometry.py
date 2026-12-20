"""Shared Web geometry validation and pixel-size helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..contracts.errors import WebSessionError, WebSessionErrorCode
from ..contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect


@dataclass(frozen=True, slots=True)
class WebSessionGeometry:
    """Internal geometry facts for one Web session."""

    rect: WebWindowRect
    css_viewport_size: WebViewportSize
    pixel_size: WebBackingPixelSize
    scale_factor: float


def web_window_pixel_dimension(css_dimension: int, scale_factor: float) -> int:
    """Return the backing pixel dimension for one CSS viewport axis."""

    return max(1, int(round(float(css_dimension) * scale_factor)))


def expected_web_window_pixel_size(
    css_viewport_size: WebViewportSize,
    scale_factor: float,
) -> WebBackingPixelSize:
    """Return the backing pixel size implied by CSS viewport and scale."""

    return WebBackingPixelSize(
        width=web_window_pixel_dimension(css_viewport_size.width, scale_factor),
        height=web_window_pixel_dimension(css_viewport_size.height, scale_factor),
    )


def validate_web_window_geometry(
    *,
    rect: WebWindowRect,
    css_viewport_size: WebViewportSize,
    pixel_size: WebBackingPixelSize,
    scale_factor: float,
) -> None:
    """Validate a Web session's draw, CSS viewport, and backing size."""

    validate_web_session_geometry(
        WebSessionGeometry(
            rect=rect,
            css_viewport_size=css_viewport_size,
            pixel_size=pixel_size,
            scale_factor=scale_factor,
        )
    )


def _validate_positive_geometry(geometry: WebSessionGeometry) -> None:
    rect = geometry.rect
    css_viewport_size = geometry.css_viewport_size
    pixel_size = geometry.pixel_size
    if rect.width <= 0 or rect.height <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web session rect must be positive.")
    if css_viewport_size.width <= 0 or css_viewport_size.height <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web session CSS viewport size must be positive."
        )
    if pixel_size.width <= 0 or pixel_size.height <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web session pixel size must be positive.")


def _validate_scale_factor(scale_factor: float) -> None:
    if not math.isfinite(scale_factor) or scale_factor <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web session scale factor must be positive.")


def _validate_backing_pixel_size(geometry: WebSessionGeometry) -> None:
    expected_size = expected_web_window_pixel_size(geometry.css_viewport_size, geometry.scale_factor)
    if geometry.pixel_size.width != expected_size.width or geometry.pixel_size.height != expected_size.height:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web session pixel size must match CSS viewport size and scale factor.",
        )


def _validate_draw_rect_size(geometry: WebSessionGeometry) -> None:
    if geometry.rect.width != geometry.pixel_size.width or geometry.rect.height != geometry.pixel_size.height:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web session draw rect size must equal the backing pixel size.",
        )


def validate_web_session_geometry(geometry: WebSessionGeometry) -> None:
    """Validate a Web session's draw, CSS viewport, and backing size."""

    _validate_positive_geometry(geometry)
    _validate_scale_factor(geometry.scale_factor)
    _validate_backing_pixel_size(geometry)
    _validate_draw_rect_size(geometry)


def clamp(value: float, lower: float, upper: float) -> float:
    """Clamp ``value`` into the inclusive ``[lower, upper]`` range."""

    if value < lower:
        return lower
    if value > upper:
        return upper
    return value


__all__ = [
    "WebSessionGeometry",
    "clamp",
    "expected_web_window_pixel_size",
    "validate_web_session_geometry",
    "validate_web_window_geometry",
    "web_window_pixel_dimension",
]
