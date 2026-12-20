"""Hit-test, drag, and document interaction contracts for Web."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .window import WebViewportSize


class WebHitTestMode(StrEnum):
    """Host-side pointer hit-test modes for Web."""

    RECTANGLE = "rectangle"
    VISIBLE = "visible"
    ALPHA = "alpha"


class WebDragRegionMode(StrEnum):
    """Host-side drag declaration modes for Web."""

    NONE = "none"
    # drag regions declared via CSS app-region in the page, not by explicit rects
    CSS = "css"


class WebHitShapeKind(StrEnum):
    """Supported declarative hit shapes."""

    RECT = "rect"
    ROUNDED = "rounded"
    CIRCLE = "circle"
    ELLIPSE = "ellipse"
    PATH = "path"


@dataclass(frozen=True, slots=True)
class WebDocumentMetrics:
    """Document metrics captured by a trusted Web page."""

    css_width: int
    css_height: int
    device_scale_factor: float
    viewport_version: int


@dataclass(frozen=True, slots=True)
class WebHitShape:
    """One declarative host hit shape in CSS viewport coordinates."""

    kind: WebHitShapeKind
    x: float
    y: float
    width: float
    height: float
    # radius_* only matter for ROUNDED, points only for PATH -- ignored otherwise.
    radius_x: float = 0.0
    radius_y: float = 0.0
    points: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True, slots=True)
class WebDragRect:
    """One drag or no-drag rectangle in CSS viewport coordinates."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class WebTextFocusSnapshot:
    """Latest text-input focus state reported by the helper."""

    version: int
    focused: bool
    editable: bool
    element_tag: str


@dataclass(frozen=True, slots=True)
class WebHitSnapshot:
    """Versioned declarative hit-test snapshot."""

    version: int
    surface_size: WebViewportSize
    shapes: tuple[WebHitShape, ...]


@dataclass(frozen=True, slots=True)
class WebDragSnapshot:
    """Versioned drag/no-drag region snapshot."""

    version: int
    surface_size: WebViewportSize
    drag_rects: tuple[WebDragRect, ...]
    no_drag_rects: tuple[WebDragRect, ...]
