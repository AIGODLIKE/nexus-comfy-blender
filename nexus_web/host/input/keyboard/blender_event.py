"""Concrete Blender-adapter event for the structural Host input contract."""

from __future__ import annotations

from dataclasses import dataclass

from ....contracts.types import WebKeyModifiers


@dataclass(slots=True)
class HostKeyboardEvent:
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


__all__ = ["HostKeyboardEvent"]
