"""Pointer input conversion for Web sessions.

The host owns hit-testing and region/widget coordinates. This module only
converts a Web widget-local point into the CEF viewport protocol used by
the helper control FIFO.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ...contracts.interaction import WebDragRegionMode, WebHitTestMode
from ...contracts.session import WebSessionInfo
from ...contracts.types import (
    CefViewportPoint,
    CssPoint,
    DevicePoint,
    WebWindowLocalPoint,
)
from .hit_geometry import closed_rect_contains_point, drag_rects_contain, hit_snapshot_contains
from .protocol import (
    WEB_POINTER_BUTTON_LEFT,
    WEB_POINTER_BUTTON_MIDDLE,
    WEB_POINTER_BUTTON_NONE,
    WEB_POINTER_BUTTON_RIGHT,
    WebPointerInputCommand,
    WebPointerInputCoordinates,
    WebPointerInputKind,
)


class WebPointerOwner(StrEnum):
    """Owner chosen for a Web pointer sequence."""

    NONE = "none"
    WEB = "web"
    WINDOW_DRAG = "window_drag"
    PASS_THROUGH = "pass_through"


@dataclass(frozen=True, slots=True)
class WebPointerDecision:
    """Host-side decision for one Web pointer position."""

    owner: WebPointerOwner


def _positive_dimension(value: int) -> int:
    return max(1, int(value))


def _scaled_coordinate(value: float, *, source_size: int, target_size: int) -> float:
    return float(value) * float(_positive_dimension(target_size)) / float(_positive_dimension(source_size))


def web_window_local_to_pointer_coordinates(
    session: WebSessionInfo,
    local_x: float,
    local_y: float,
) -> WebPointerInputCoordinates:
    """Convert widget-local coordinates into CEF, CSS, and device points.

    Host widget coordinates are bottom-left oriented in region space. CEF
    viewport coordinates are top-left oriented DIP/CSS coordinates, so the y
    axis is flipped here. The helper currently receives CEF viewport coordinates
    and the device scale factor separately.
    """

    draw_width = _positive_dimension(session.rect.width)
    draw_height = _positive_dimension(session.rect.height)
    css_width = _positive_dimension(session.css_viewport_size.width)
    css_height = _positive_dimension(session.css_viewport_size.height)
    scale_factor = max(0.0001, float(session.scale_factor))

    # Deliberately unclamped: while a press is captured the pointer may travel
    # outside the window, and page-side pointer capture only keeps tracking if
    # it receives the true out-of-bounds coordinates (standard browser drag
    # semantics). Delivery gating stays with hit-testing and capture state.
    css_x = _scaled_coordinate(float(local_x), source_size=draw_width, target_size=css_width)
    flipped_y = float(draw_height) - float(local_y)
    css_y = _scaled_coordinate(flipped_y, source_size=draw_height, target_size=css_height)
    local = WebWindowLocalPoint(x=float(local_x), y=float(local_y))
    css = CssPoint(x=css_x, y=css_y)
    cef = CefViewportPoint(x=css_x, y=css_y)
    device = DevicePoint(x=css_x * scale_factor, y=css_y * scale_factor)
    return WebPointerInputCoordinates(local=local, cef=cef, css=css, device=device)


def web_pointer_hit_test_contains(
    session: WebSessionInfo,
    *,
    local_x: float,
    local_y: float,
    middle_press: bool = False,
    resize_pending: bool = False,
) -> bool:
    """Return whether host input should hit this Web."""

    policy = session.interaction
    if policy.hit_test == WebHitTestMode.RECTANGLE or not policy.transparent:
        return True
    if policy.hit_test == WebHitTestMode.ALPHA:
        return True
    coordinates = web_window_local_to_pointer_coordinates(session, local_x, local_y)
    if _popup_rect_contains(session, css_x=coordinates.css.x, css_y=coordinates.css.y):
        return True
    snapshot = session.hit_snapshot
    if snapshot is None or resize_pending:
        return not middle_press
    return hit_snapshot_contains(snapshot, coordinates.css.x, coordinates.css.y)


def decide_web_pointer_owner(
    session: WebSessionInfo,
    *,
    local_x: float,
    local_y: float,
    middle_press: bool = False,
    resize_pending: bool = False,
) -> WebPointerDecision:
    """Return the host owner for a pointer position inside a Web."""

    visible = web_pointer_hit_test_contains(
        session, local_x=local_x, local_y=local_y, middle_press=middle_press, resize_pending=resize_pending
    )
    if not visible:
        return WebPointerDecision(owner=WebPointerOwner.PASS_THROUGH)
    coordinates = web_window_local_to_pointer_coordinates(session, local_x, local_y)
    if _popup_rect_contains(session, css_x=coordinates.css.x, css_y=coordinates.css.y):
        return WebPointerDecision(owner=WebPointerOwner.WEB)
    policy = session.interaction
    if policy.drag_region != WebDragRegionMode.CSS:
        return WebPointerDecision(owner=WebPointerOwner.WEB)
    snapshot = session.drag_snapshot
    if snapshot is None:
        return WebPointerDecision(owner=WebPointerOwner.WEB)
    css_x = coordinates.css.x
    css_y = coordinates.css.y
    # no_drag wins over drag when rects overlap -- matches the CSS
    # -webkit-app-region behavior where a no-drag child beats a drag parent.
    in_no_drag = drag_rects_contain(snapshot.no_drag_rects, css_x, css_y)
    in_drag = False if in_no_drag else drag_rects_contain(snapshot.drag_rects, css_x, css_y)
    owner = WebPointerOwner.WINDOW_DRAG if in_drag else WebPointerOwner.WEB
    return WebPointerDecision(owner=owner)


def build_pointer_leave_command(session: WebSessionInfo) -> WebPointerInputCommand:
    """Build a best-effort helper leave command for hover cleanup."""

    scale_factor = max(0.0001, float(session.scale_factor))
    # (-1, -1) moves the CEF cursor well outside the viewport; CEF interprets
    # this as a pointer-leave rather than a click at an out-of-bounds position.
    local = WebWindowLocalPoint(x=-1.0, y=-1.0)
    css = CssPoint(x=-1.0, y=-1.0)
    cef = CefViewportPoint(x=-1.0, y=-1.0)
    device = DevicePoint(x=-1.0 * scale_factor, y=-1.0 * scale_factor)
    coordinates = WebPointerInputCoordinates(local=local, cef=cef, css=css, device=device)
    return WebPointerInputCommand(kind=WebPointerInputKind.LEAVE, coordinates=coordinates)


def _popup_rect_contains(session: WebSessionInfo, *, css_x: float, css_y: float) -> bool:
    rect = session.popup_rect
    if rect is None:
        return False
    return closed_rect_contains_point(
        x=rect.x,
        y=rect.y,
        width=rect.width,
        height=rect.height,
        point_x=css_x,
        point_y=css_y,
    )


def web_pointer_buttons_value(
    buttons: int | None,
    *,
    fallback: int = WEB_POINTER_BUTTON_NONE,
) -> int:
    """Normalize an optional Web pressed-button bitmask."""

    value = fallback if buttons is None else buttons
    allowed_buttons = WEB_POINTER_BUTTON_LEFT | WEB_POINTER_BUTTON_RIGHT | WEB_POINTER_BUTTON_MIDDLE
    return int(value) & allowed_buttons


__all__ = [
    "WebPointerDecision",
    "WebPointerOwner",
    "build_pointer_leave_command",
    "decide_web_pointer_owner",
    "web_pointer_hit_test_contains",
    "web_window_local_to_pointer_coordinates",
    "web_pointer_buttons_value",
]
