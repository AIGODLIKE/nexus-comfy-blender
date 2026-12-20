"""Interaction protocol helpers for trusted WebUI documents."""

from __future__ import annotations

from dataclasses import dataclass

from ....contracts.interaction import (
    WebDocumentMetrics,
    WebDragRect,
    WebDragSnapshot,
    WebHitShape,
    WebHitShapeKind,
    WebHitSnapshot,
)
from ....contracts.window import WebViewportSize
from ...web_limits import (
    WEBUI_DRAG_RECT_MAX_COUNT,
    WEBUI_HIT_SHAPE_MAX_COUNT,
    WEBUI_PATH_POINT_MAX_COUNT,
)
from ..protocol_base import (
    WEBUI_PROTOCOL_VERSION,
    JSONValue,
    WebUIErrorCode,
    WebUIProtocolError,
    json_number,
    optional_float_field,
    require_float_field,
    require_int_field,
    require_object_field,
    require_string_field,
)


@dataclass(frozen=True, slots=True)
class WebInteractionUpdate:
    """Validated hit/drag declaration sent by a trusted Web document."""

    session_id: str
    document_id: str
    layout_generation: int
    document_metrics: WebDocumentMetrics
    hit_snapshot: WebHitSnapshot
    drag_snapshot: WebDragSnapshot


def parse_interaction_update(value: JSONValue) -> WebInteractionUpdate:
    """Validate a decoded Web hit/drag snapshot update."""

    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web interaction update must be an object.")
    protocol_version = value.get("protocolVersion")
    message_type = value.get("messageType")
    channel = value.get("channel")
    method = value.get("method")
    session_id = require_string_field(value, "sessionId")
    document_id = require_string_field(value, "documentId")
    if protocol_version != WEBUI_PROTOCOL_VERSION:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI protocol version.")
    if message_type != "event" or channel != "interaction" or method != "interaction.update":
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported Web interaction method.")

    metrics = _parse_document_metrics(require_object_field(value, "documentMetrics"))
    hit_snapshot = _parse_hit_snapshot(require_object_field(value, "hitSnapshot"))
    drag_snapshot = _parse_drag_snapshot(require_object_field(value, "dragSnapshot"))
    _validate_snapshot_size(hit_snapshot.surface_size, metrics)
    _validate_snapshot_size(drag_snapshot.surface_size, metrics)
    if metrics.viewport_version != hit_snapshot.version or metrics.viewport_version != drag_snapshot.version:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web snapshot versions do not match.")
    return WebInteractionUpdate(
        session_id=session_id,
        document_id=document_id,
        layout_generation=require_int_field(value, "layoutGeneration", lower=0),
        document_metrics=metrics,
        hit_snapshot=hit_snapshot,
        drag_snapshot=drag_snapshot,
    )


def _parse_document_metrics(value: dict[str, JSONValue]) -> WebDocumentMetrics:
    return WebDocumentMetrics(
        css_width=require_int_field(value, "cssWidth", lower=1),
        css_height=require_int_field(value, "cssHeight", lower=1),
        device_scale_factor=require_float_field(value, "deviceScaleFactor", lower=0.0001),
        viewport_version=require_int_field(value, "viewportVersion", lower=1),
    )


def _parse_viewport_size(value: dict[str, JSONValue]) -> WebViewportSize:
    return WebViewportSize(
        width=require_int_field(value, "width", lower=1),
        height=require_int_field(value, "height", lower=1),
    )


def _parse_hit_snapshot(value: dict[str, JSONValue]) -> WebHitSnapshot:
    raw_shapes = value.get("shapes")
    if not isinstance(raw_shapes, list):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web hit snapshot shapes must be an array.")
    if len(raw_shapes) > WEBUI_HIT_SHAPE_MAX_COUNT:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "Web hit snapshot contains too many shapes.")
    shapes = tuple(_parse_hit_shape(item) for item in raw_shapes)
    return WebHitSnapshot(
        version=require_int_field(value, "version", lower=1),
        surface_size=_parse_viewport_size(require_object_field(value, "surfaceSize")),
        shapes=shapes,
    )


def _parse_hit_shape(value: JSONValue) -> WebHitShape:
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web hit shape must be an object.")
    raw_kind = require_string_field(value, "kind")
    try:
        kind = WebHitShapeKind(raw_kind)
    except ValueError as exc:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported Web hit shape kind.") from exc
    x = require_float_field(value, "x")
    y = require_float_field(value, "y")
    width = require_float_field(value, "width", lower=0.0001)
    height = require_float_field(value, "height", lower=0.0001)
    points = _parse_shape_points(value.get("points")) if kind == WebHitShapeKind.PATH else ()
    return WebHitShape(
        kind=kind,
        x=x,
        y=y,
        width=width,
        height=height,
        radius_x=optional_float_field(value, "radiusX"),
        radius_y=optional_float_field(value, "radiusY"),
        points=points,
    )


def _parse_shape_points(value: JSONValue) -> tuple[tuple[float, float], ...]:
    if not isinstance(value, list) or len(value) < 3:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web path hit shape requires at least three points.")
    if len(value) > WEBUI_PATH_POINT_MAX_COUNT:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "Web path hit shape contains too many points.")
    points: list[tuple[float, float]] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web path point must be a coordinate pair.")
        point_x = json_number(item[0], label="path point x")
        point_y = json_number(item[1], label="path point y")
        # points are normalized to [0,1] relative to the shape's bounding box,
        # not absolute CSS pixels -- the host scales them during hit-testing.
        if point_x < 0.0 or point_x > 1.0 or point_y < 0.0 or point_y > 1.0:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web path point is out of range.")
        points.append((point_x, point_y))
    return tuple(points)


def _parse_drag_snapshot(value: dict[str, JSONValue]) -> WebDragSnapshot:
    drag_rects = _parse_drag_rects(value.get("dragRects"), label="dragRects")
    no_drag_rects = _parse_drag_rects(value.get("noDragRects"), label="noDragRects")
    if len(drag_rects) + len(no_drag_rects) > WEBUI_DRAG_RECT_MAX_COUNT:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "Web drag snapshot contains too many rectangles.")
    return WebDragSnapshot(
        version=require_int_field(value, "version", lower=1),
        surface_size=_parse_viewport_size(require_object_field(value, "surfaceSize")),
        drag_rects=drag_rects,
        no_drag_rects=no_drag_rects,
    )


def _parse_drag_rects(value: JSONValue, *, label: str) -> tuple[WebDragRect, ...]:
    if not isinstance(value, list):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, f"Web {label} must be an array.")
    return tuple(_parse_drag_rect(item) for item in value)


def _parse_drag_rect(value: JSONValue) -> WebDragRect:
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web drag rect must be an object.")
    return WebDragRect(
        x=require_float_field(value, "x"),
        y=require_float_field(value, "y"),
        width=require_float_field(value, "width", lower=0.0001),
        height=require_float_field(value, "height", lower=0.0001),
    )


def _validate_snapshot_size(size: WebViewportSize, metrics: WebDocumentMetrics) -> None:
    if size.width != metrics.css_width or size.height != metrics.css_height:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Web snapshot size does not match document metrics.")


__all__ = [
    "WebInteractionUpdate",
    "parse_interaction_update",
]
