"""Pure Web host placement resolver for independent Web windows."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Protocol

from ...contracts.window import WebViewportSize, WebWindowRect, WebWindowSize
from ...runtime.geometry import expected_web_window_pixel_size, web_window_pixel_dimension
from ...runtime.source.size_limits import MAX_WEB_WINDOW_DIMENSION
from .registry import WebWindowRecord
from .titlebar_recovery import (
    RESIZE_CORNER_BAND,
    TITLEBAR_RECOVERY_TOP_CLEARANCE,
    WebTitlebarContainerRectLike,
    record_recovery_padding,
    recover_resizable_window,
    recover_web_window_titlebar,
)

WebWindowPlacementReason = Literal["exact", "placement", "shifted", "oversized"]


class WebWindowPlacementLike(Protocol):
    """Small placement shape consumed by the Web host resolver."""

    @property
    def mode(self) -> str: ...

    @property
    def placement(self) -> str | None: ...

    @property
    def position(self) -> tuple[float, float] | None: ...

    @property
    def margin(self) -> tuple[float, float]: ...

    @property
    def offset(self) -> tuple[float, float]: ...

    @property
    def padding(self) -> float: ...

    @property
    def overflow(self) -> str: ...

    @property
    def stick(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class WebHostPlacementRect:
    """Container rectangle in host-local coordinates."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class WebWindowPlacementResult:
    """Resolved first rectangle for a host-owned Web window."""

    x: float
    y: float
    width: int
    height: int
    adjusted: bool
    reason: WebWindowPlacementReason
    manual_position: tuple[float, float] | None
    stick: bool

    @property
    def rect(self) -> WebWindowRect:
        return WebWindowRect(x=_round_to_int(self.x), y=_round_to_int(self.y), width=self.width, height=self.height)


def resolve_web_window_placement(
    *,
    container_rect: WebTitlebarContainerRectLike,
    window_size: tuple[float, float],
    placement: WebWindowPlacementLike,
) -> WebWindowPlacementResult:
    """Resolve one WebWindow placement declaration in host-local coordinates."""

    window_width = _positive_finite(window_size[0], fallback=1.0)
    window_height = _positive_finite(window_size[1], fallback=1.0)
    base_x, base_y, base_reason = _base_position(
        container_rect=container_rect,
        window_width=window_width,
        window_height=window_height,
        placement=placement,
    )
    x = base_x + float(placement.offset[0])
    y = base_y + float(placement.offset[1])
    if placement.overflow == "none":
        return WebWindowPlacementResult(
            x=x,
            y=y,
            width=_positive_int(window_width),
            height=_positive_int(window_height),
            adjusted=False,
            reason=base_reason,
            manual_position=_manual_position(placement),
            stick=bool(placement.stick),
        )

    shifted_x, x_oversized = _shift_axis(
        value=x,
        container_start=float(container_rect.x),
        container_length=float(container_rect.width),
        window_length=window_width,
        padding=float(placement.padding),
    )
    shifted_y, y_oversized = _shift_axis(
        value=y,
        container_start=float(container_rect.y),
        container_length=float(container_rect.height),
        window_length=window_height,
        padding=float(placement.padding),
    )
    titlebar_recovered = False
    if y_oversized:
        shifted_rect = WebWindowRect(
            x=_round_to_int(shifted_x),
            y=_round_to_int(shifted_y),
            width=_positive_int(window_width),
            height=_positive_int(window_height),
        )
        recovered_rect = recover_web_window_titlebar(
            shifted_rect,
            container_rect=container_rect,
            padding=float(placement.padding),
        )
        titlebar_recovered = recovered_rect.y != shifted_rect.y
        shifted_y = float(recovered_rect.y)
    adjusted = not math.isclose(x, shifted_x) or not math.isclose(y, shifted_y)
    if x_oversized or y_oversized:
        reason: WebWindowPlacementReason = "oversized"
    elif adjusted:
        reason = "shifted"
    else:
        reason = base_reason
    return WebWindowPlacementResult(
        x=shifted_x,
        y=shifted_y,
        width=_positive_int(window_width),
        height=_positive_int(window_height),
        adjusted=adjusted,
        reason=reason,
        manual_position=_resolved_manual_position(
            placement,
            x=shifted_x,
            y=shifted_y,
            titlebar_recovered=titlebar_recovered,
        ),
        stick=bool(placement.stick),
    )


def _base_position(
    *,
    container_rect: WebTitlebarContainerRectLike,
    window_width: float,
    window_height: float,
    placement: WebWindowPlacementLike,
) -> tuple[float, float, WebWindowPlacementReason]:
    if placement.mode == "position":
        position = placement.position
        if position is None:
            return (float(container_rect.x), float(container_rect.y), "exact")
        return (float(position[0]), float(position[1]), "exact")

    name = placement.placement or "center"
    margin_x, margin_y = placement.margin
    x = _horizontal_position(
        name,
        container_rect=container_rect,
        window_width=window_width,
        margin_x=float(margin_x),
    )
    y = _vertical_position(
        name,
        container_rect=container_rect,
        window_height=window_height,
        margin_y=float(margin_y),
    )
    return (x, y, "placement")


def _horizontal_position(
    name: str,
    *,
    container_rect: WebTitlebarContainerRectLike,
    window_width: float,
    margin_x: float,
) -> float:
    if name in {"top_left", "left", "bottom_left"}:
        return float(container_rect.x) + margin_x
    if name in {"top_right", "right", "bottom_right"}:
        return float(container_rect.x) + float(container_rect.width) - window_width - margin_x
    return float(container_rect.x) + (float(container_rect.width) - window_width) / 2.0


def _vertical_position(
    name: str,
    *,
    container_rect: WebTitlebarContainerRectLike,
    window_height: float,
    margin_y: float,
) -> float:
    if name in {"top_left", "top", "top_right"}:
        return float(container_rect.y) + float(container_rect.height) - window_height - margin_y
    if name in {"bottom_left", "bottom", "bottom_right"}:
        return float(container_rect.y) + margin_y
    return float(container_rect.y) + (float(container_rect.height) - window_height) / 2.0


def _shift_axis(
    *,
    value: float,
    container_start: float,
    container_length: float,
    window_length: float,
    padding: float,
) -> tuple[float, bool]:
    if container_length <= 0.0:
        return (container_start, True)
    safe_padding = max(0.0, padding)
    min_value = container_start + safe_padding
    max_value = container_start + container_length - window_length - safe_padding
    if max_value < min_value:
        fallback = container_start if safe_padding >= container_length else min_value
        return (fallback, True)
    return (min(max(value, min_value), max_value), False)


def _manual_position(placement: WebWindowPlacementLike) -> tuple[float, float] | None:
    if placement.mode != "position" or placement.position is None:
        return None
    return (float(placement.position[0]), float(placement.position[1]))


def _resolved_manual_position(
    placement: WebWindowPlacementLike,
    *,
    x: float,
    y: float,
    titlebar_recovered: bool,
) -> tuple[float, float] | None:
    manual_position = _manual_position(placement)
    if manual_position is None or not titlebar_recovered:
        return manual_position
    return (x, y)


def _positive_finite(value: float, *, fallback: float) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        return fallback
    return number


def _positive_int(value: float) -> int:
    return max(1, _round_to_int(value))


def _round_to_int(value: float) -> int:
    return int(round(float(value)))


__all__ = [
    "WebHostPlacementRect",
    "WebWindowPlacementLike",
    "WebWindowPlacementReason",
    "WebWindowPlacementResult",
    "resolve_web_window_placement",
]


def fit_window_geometry(
    record: WebWindowRecord,
    policy: WebWindowSize,
    preferred: WebViewportSize,
    *,
    scale_factor: float,
    container: WebTitlebarContainerRectLike | None,
) -> tuple[WebWindowRect, WebViewportSize] | None:
    """Fit each axis independently, retaining declared minima in tiny Areas."""

    if (
        container is None
        or not all(math.isfinite(value) for value in (container.x, container.y, container.width, container.height))
        or container.width <= 0
        or container.height <= 0
    ):
        return None
    clearance = math.ceil(max(record_recovery_padding(record), RESIZE_CORNER_BAND * scale_factor))
    minimum = policy.minimum or (1, 1)
    maximum = policy.maximum or (MAX_WEB_WINDOW_DIMENSION, MAX_WEB_WINDOW_DIMENSION)
    width = _fit_axis(preferred.width, minimum[0], maximum[0], container.width - 2 * clearance, scale_factor)
    height = _fit_axis(
        preferred.height,
        minimum[1],
        maximum[1],
        container.height - TITLEBAR_RECOVERY_TOP_CLEARANCE - 2 * clearance,
        scale_factor,
    )
    viewport = WebViewportSize(width, height)
    pixels = expected_web_window_pixel_size(viewport, scale_factor)
    # Preserve the title's vertical position while the viewport grows downwards.
    rect = WebWindowRect(record.rect.x, record.rect.y + record.rect.height - pixels.height, pixels.width, pixels.height)
    return (
        recover_resizable_window(
            rect,
            container_rect=container,
            scale_factor=scale_factor,
            padding=record_recovery_padding(record),
        ),
        viewport,
    )


def _fit_axis(preferred: int, minimum: int, maximum: int, capacity: float, scale: float) -> int:
    pixels = max(1, math.floor(capacity))
    limit = math.floor((pixels + 0.5) / scale)
    if web_window_pixel_dimension(max(1, limit), scale) > pixels:
        limit -= 1
    return max(minimum, min(preferred, maximum, max(1, limit)))
