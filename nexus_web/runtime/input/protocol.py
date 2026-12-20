"""Python-side pointer protocol facts shared with the CEF helper."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from ...contracts.types import CefViewportPoint, CssPoint, DevicePoint, WebWindowLocalPoint

WEB_POINTER_BUTTON_NONE: Final = 0
WEB_POINTER_BUTTON_LEFT: Final = 1 << 0
WEB_POINTER_BUTTON_RIGHT: Final = 1 << 1
WEB_POINTER_BUTTON_MIDDLE: Final = 1 << 2

WEB_POINTER_MODIFIER_NONE: Final = 0
WEB_POINTER_MODIFIER_SHIFT: Final = 1 << 0
WEB_POINTER_MODIFIER_CTRL: Final = 1 << 1
WEB_POINTER_MODIFIER_ALT: Final = 1 << 2
WEB_POINTER_MODIFIER_META: Final = 1 << 3


class WebPointerInputKind(StrEnum):
    """Helper-side pointer command kind."""

    MOVE = "move"
    DOWN = "down"
    UP = "up"
    CLICK = "click"
    WHEEL = "wheel"
    LEAVE = "leave"


@dataclass(frozen=True, slots=True)
class WebPointerInputCoordinates:
    """Coordinate tuple at each Web input layer."""

    local: WebWindowLocalPoint
    cef: CefViewportPoint
    css: CssPoint
    device: DevicePoint


@dataclass(frozen=True, slots=True)
class WebPointerInputCommand:
    """One pointer command ready for the helper control protocol."""

    kind: WebPointerInputKind
    coordinates: WebPointerInputCoordinates
    delta_x: int = 0
    delta_y: int = 0
    button: int = WEB_POINTER_BUTTON_NONE
    buttons: int = WEB_POINTER_BUTTON_NONE
    modifiers: int = WEB_POINTER_MODIFIER_NONE
    click_count: int = 1
    delivery_barrier: bool = False

    @property
    def helper_kind(self) -> str:
        return self.kind.value

    @property
    def helper_x(self) -> int:
        return int(round(self.cef_x))

    @property
    def helper_y(self) -> int:
        return int(round(self.cef_y))

    @property
    def cef_x(self) -> float:
        return self.coordinates.cef.x

    @property
    def cef_y(self) -> float:
        return self.coordinates.cef.y


__all__ = [
    "WEB_POINTER_BUTTON_LEFT",
    "WEB_POINTER_BUTTON_MIDDLE",
    "WEB_POINTER_BUTTON_NONE",
    "WEB_POINTER_BUTTON_RIGHT",
    "WEB_POINTER_MODIFIER_ALT",
    "WEB_POINTER_MODIFIER_CTRL",
    "WEB_POINTER_MODIFIER_META",
    "WEB_POINTER_MODIFIER_NONE",
    "WEB_POINTER_MODIFIER_SHIFT",
    "WebPointerInputCommand",
    "WebPointerInputCoordinates",
    "WebPointerInputKind",
]
