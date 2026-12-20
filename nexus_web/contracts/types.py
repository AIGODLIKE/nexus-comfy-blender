"""Nexus Web owned host, input, and presentation base types."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, TypeAlias


class WebKeyModifier(StrEnum):
    """Keyboard modifier names normalized by Nexus Web."""

    SHIFT = "shift"
    CTRL = "ctrl"
    ALT = "alt"
    # OSKEY is blender's name for the macOS Command key, META is the web/CEF name
    # for it. prefer META in plugin code -- it matches both.
    OSKEY = "oskey"
    META = "meta"


class WebKeyModifierToken(Protocol):
    """Structural modifier token accepted from host event adapters."""

    @property
    def name(self) -> str: ...

    @property
    def value(self) -> str | int: ...


WebKeyModifierValue: TypeAlias = WebKeyModifier | WebKeyModifierToken | str
WebKeyModifiers: TypeAlias = Iterable[WebKeyModifierValue]


class WebInputEvent(Protocol):
    """Structural input event facts consumed by Web input adapters."""

    raw_type: str
    raw_value: str
    key: str
    unicode: str
    modifiers: WebKeyModifiers
    is_key_press: bool
    has_shift: bool
    has_ctrl: bool
    has_alt: bool
    has_primary_shortcut_modifier: bool


@dataclass(frozen=True, slots=True)
class Point:
    """Two-dimensional host point."""

    x: float
    y: float


@dataclass(frozen=True, slots=True)
class WebSurfaceScreenGeometry:
    """Per-surface OS screen geometry shared by host, runtime, and helper control."""

    geometry_sequence: int
    screen_left_px: int
    screen_top_px: int
    screen_right_px: int
    screen_bottom_px: int
    view_width_dip: int
    view_height_dip: int
    scale_factor: float


WebWindowLocalPoint: TypeAlias = Point
CefViewportPoint: TypeAlias = Point
CssPoint: TypeAlias = Point
DevicePoint: TypeAlias = Point


def web_key_modifier_present(modifiers: WebKeyModifiers, target: WebKeyModifier) -> bool:
    """Return whether a modifier collection contains a normalized Web key."""

    target_names = {target.name.upper(), target.value.lower()}
    if target == WebKeyModifier.META:
        target_names.add(WebKeyModifier.OSKEY.name.upper())
        target_names.add(WebKeyModifier.OSKEY.value.lower())
    for modifier in modifiers:
        if modifier == target:
            return True
        if isinstance(modifier, str):
            normalized = modifier.strip()
            if normalized.upper() in target_names or normalized.lower() in target_names:
                return True
            continue
        name = modifier.name.strip()
        value = str(modifier.value).strip()
        if name.upper() in target_names or value.lower() in target_names:
            return True
    return False


__all__ = [
    "CefViewportPoint",
    "CssPoint",
    "DevicePoint",
    "Point",
    "WebInputEvent",
    "WebKeyModifier",
    "WebKeyModifierToken",
    "WebKeyModifierValue",
    "WebKeyModifiers",
    "WebWindowLocalPoint",
    "web_key_modifier_present",
]
