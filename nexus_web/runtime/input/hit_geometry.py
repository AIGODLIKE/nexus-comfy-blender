"""Web pointer hit-test geometry helpers."""

from __future__ import annotations

import math

from ...contracts.interaction import WebDragRect, WebHitShape, WebHitShapeKind, WebHitSnapshot


def closed_rect_contains_point(
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    point_x: float,
    point_y: float,
) -> bool:
    """Return whether a point is inside a Web hit rectangle, including edges."""

    return x <= point_x <= x + width and y <= point_y <= y + height


def hit_snapshot_contains(snapshot: WebHitSnapshot, css_x: float, css_y: float) -> bool:
    for shape in snapshot.shapes:
        if _shape_contains(shape, css_x, css_y):
            return True
    return False


def _shape_contains(shape: WebHitShape, css_x: float, css_y: float) -> bool:
    if shape.width <= 0.0 or shape.height <= 0.0:
        return False
    if not closed_rect_contains_point(
        x=shape.x,
        y=shape.y,
        width=shape.width,
        height=shape.height,
        point_x=css_x,
        point_y=css_y,
    ):
        return False
    if shape.kind == WebHitShapeKind.RECT:
        return True
    if shape.kind == WebHitShapeKind.ROUNDED:
        return _rounded_rect_contains(shape, css_x, css_y)
    if shape.kind == WebHitShapeKind.CIRCLE:
        return _ellipse_contains(shape.x, shape.y, shape.width, shape.height, css_x, css_y, force_circle=True)
    if shape.kind == WebHitShapeKind.ELLIPSE:
        return _ellipse_contains(shape.x, shape.y, shape.width, shape.height, css_x, css_y, force_circle=False)
    if shape.kind == WebHitShapeKind.PATH:
        return _path_contains(shape, css_x, css_y)
    return False


def drag_rects_contain(rects: tuple[WebDragRect, ...], css_x: float, css_y: float) -> bool:
    for rect in rects:
        if closed_rect_contains_point(
            x=rect.x,
            y=rect.y,
            width=rect.width,
            height=rect.height,
            point_x=css_x,
            point_y=css_y,
        ):
            return True
    return False


def _rounded_rect_contains(shape: WebHitShape, css_x: float, css_y: float) -> bool:
    radius_x = min(max(0.0, shape.radius_x), shape.width * 0.5)
    radius_y = min(max(0.0, shape.radius_y), shape.height * 0.5)
    if radius_x <= 0.0 or radius_y <= 0.0:
        return True
    inner_left = shape.x + radius_x
    inner_right = shape.x + shape.width - radius_x
    inner_top = shape.y + radius_y
    inner_bottom = shape.y + shape.height - radius_y
    if inner_left <= css_x <= inner_right or inner_top <= css_y <= inner_bottom:
        return True
    corner_x = inner_left if css_x < inner_left else inner_right
    corner_y = inner_top if css_y < inner_top else inner_bottom
    dx = (css_x - corner_x) / radius_x
    dy = (css_y - corner_y) / radius_y
    return dx * dx + dy * dy <= 1.0


def _ellipse_contains(
    x: float,
    y: float,
    width: float,
    height: float,
    point_x: float,
    point_y: float,
    *,
    force_circle: bool,
) -> bool:
    diameter = min(width, height) if force_circle else 0.0
    rx = (diameter if force_circle else width) * 0.5
    ry = (diameter if force_circle else height) * 0.5
    if rx <= 0.0 or ry <= 0.0:
        return False
    cx = x + width * 0.5
    cy = y + height * 0.5
    dx = (point_x - cx) / rx
    dy = (point_y - cy) / ry
    return dx * dx + dy * dy <= 1.0


def _path_contains(shape: WebHitShape, css_x: float, css_y: float) -> bool:
    if len(shape.points) < 3:
        return False
    local_x = (css_x - shape.x) / shape.width
    local_y = (css_y - shape.y) / shape.height
    inside = False
    previous_x, previous_y = shape.points[-1]
    for current_x, current_y in shape.points:
        crosses = (current_y > local_y) != (previous_y > local_y)
        if crosses:
            denominator = previous_y - current_y
            if not math.isclose(denominator, 0.0):
                edge_x = (previous_x - current_x) * (local_y - current_y) / denominator + current_x
                if local_x < edge_x:
                    inside = not inside
        previous_x, previous_y = current_x, current_y
    return inside


__all__ = [
    "closed_rect_contains_point",
    "drag_rects_contain",
    "hit_snapshot_contains",
]
