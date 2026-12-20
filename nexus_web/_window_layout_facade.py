"""Forward public live window-layout updates to the elected provider."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from . import _app_inputs
from ._public_conversion import raise_web_operation_error, web_window_state_from_session
from .contracts.errors import WebSessionError, WebSessionErrorCode
from .contracts.provider import (
    WINDOW_FILL_AREA_CAPABILITY,
    WINDOW_LAYOUT_UPDATE_CAPABILITY,
    WINDOW_SIDE_PANELS_CAPABILITY,
)
from .contracts.session import WebSessionInfo
from .contracts.window import WebWindowPlacement, WebWindowSize
from .public import WebWindowState
from .runtime.source.page_validation import (
    validate_auto_fit_placement,
    validate_window_placement,
    validate_window_size,
)
from .runtime.source.size_limits import MAX_WEB_WINDOW_AREA
from .runtime.source.value_validation import validate_integer_pair

if TYPE_CHECKING:
    from .app import WebPlugin


def set_window_layout(
    plugin: WebPlugin,
    window_key: str,
    *,
    size: WebWindowSize | tuple[int, int] | None = None,
    placement: WebWindowPlacement | None = None,
) -> WebWindowState:
    """Validate and forward a live layout update for an owned Web window."""

    try:
        normalized_window_key = _app_inputs.normalize_window_key(window_key)
        validated_size, validated_placement = _validate_layout_arguments(size=size, placement=placement)
        provider = plugin._provider_for_operation(operation=f"update Web window '{normalized_window_key}' layout")
        _require_layout_capabilities(provider.capability_set, size=validated_size)
        result = provider.call(
            "window_set_layout",
            {
                "plugin_id": plugin.plugin_id,
                "client_key": plugin.client_key,
                "window_key": normalized_window_key,
                "size": validated_size,
                "placement": validated_placement,
                "edge_resize": validated_size.resizable if isinstance(validated_size, WebWindowSize) else None,
            },
        )
        return web_window_state_from_session(cast(WebSessionInfo, result))
    except (RuntimeError, ValueError, TypeError) as exc:
        raise_web_operation_error(exc)


def _validate_layout_arguments(
    *,
    size: WebWindowSize | tuple[int, int] | None,
    placement: WebWindowPlacement | None,
) -> tuple[WebWindowSize | tuple[int, int] | None, WebWindowPlacement | None]:
    if size is None and placement is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "set_window_layout() requires size or placement.",
        )
    validated_placement = None if placement is None else validate_window_placement(placement)
    validated_size = _validate_layout_size(size)
    if isinstance(validated_size, WebWindowSize):
        validate_auto_fit_placement(validated_size, validated_placement)
    return validated_size, validated_placement


def _validate_layout_size(size: object) -> WebWindowSize | tuple[int, int] | None:
    if size is None:
        return None
    if isinstance(size, WebWindowSize):
        return validate_window_size(size)
    if isinstance(size, tuple):
        raw_pair = cast(tuple[object, ...], size)
        width, height = validate_integer_pair(raw_pair, label="set_window_layout.size", owner="WebWindow")
        if width * height > MAX_WEB_WINDOW_AREA:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SIZE,
                f"Web window area must be at most {MAX_WEB_WINDOW_AREA} pixels, got {width * height}.",
            )
        return (width, height)
    raise WebSessionError(
        WebSessionErrorCode.INVALID_SIZE,
        "set_window_layout() size must be web.window_size(...), web.window_fill(...), or a (width, height) tuple.",
    )


def _require_layout_capabilities(
    capabilities: tuple[str, ...],
    *,
    size: WebWindowSize | tuple[int, int] | None,
) -> None:
    if WINDOW_LAYOUT_UPDATE_CAPABILITY not in capabilities:
        raise WebSessionError(
            WebSessionErrorCode.UPGRADE_REQUIRED,
            "The active Nexus Web provider does not support set_window_layout().",
        )
    if isinstance(size, WebWindowSize):
        if size.avoid_side_panels is not None and WINDOW_SIDE_PANELS_CAPABILITY not in capabilities:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SIZE,
                "The active Nexus Web provider does not support avoid_side_panels.",
            )
        if size.fill_area is True and WINDOW_FILL_AREA_CAPABILITY not in capabilities:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SIZE,
                "The active Nexus Web provider does not support window_fill().",
            )


__all__ = ["set_window_layout"]
