"""Keyboard input conversion for Web sessions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from ...contracts.codec import encode_base64_text
from ...contracts.types import WebInputEvent, WebKeyModifier, web_key_modifier_present
from .protocol import (
    WEB_POINTER_MODIFIER_ALT,
    WEB_POINTER_MODIFIER_CTRL,
    WEB_POINTER_MODIFIER_META,
    WEB_POINTER_MODIFIER_NONE,
    WEB_POINTER_MODIFIER_SHIFT,
)

# Blender event.key -> protocol key name, for every key routed on the key channel
# except single ASCII letters (handled separately by lowercase_single_alpha_key_name).
# This table is the single source of truth for host-side naming; the helper key
# code tables on both platforms must recognize every value below.
_NAMED_KEY_NAMES: Final[dict[str, str]] = {
    # navigation / editing
    "BACK_SPACE": "backspace",
    "TAB": "tab",
    "RET": "enter",
    "SPACE": "space",
    "ESC": "escape",
    "DEL": "delete",
    "INSERT": "insert",
    "LEFT_ARROW": "left",
    "RIGHT_ARROW": "right",
    "UP_ARROW": "up",
    "DOWN_ARROW": "down",
    "HOME": "home",
    "END": "end",
    "PAGE_UP": "page_up",
    "PAGE_DOWN": "page_down",
    # digits
    "ZERO": "0",
    "ONE": "1",
    "TWO": "2",
    "THREE": "3",
    "FOUR": "4",
    "FIVE": "5",
    "SIX": "6",
    "SEVEN": "7",
    "EIGHT": "8",
    "NINE": "9",
    # numpad
    "NUMPAD_0": "numpad_0",
    "NUMPAD_1": "numpad_1",
    "NUMPAD_2": "numpad_2",
    "NUMPAD_3": "numpad_3",
    "NUMPAD_4": "numpad_4",
    "NUMPAD_5": "numpad_5",
    "NUMPAD_6": "numpad_6",
    "NUMPAD_7": "numpad_7",
    "NUMPAD_8": "numpad_8",
    "NUMPAD_9": "numpad_9",
    "NUMPAD_ENTER": "numpad_enter",
    "NUMPAD_PERIOD": "numpad_period",
    "NUMPAD_SLASH": "numpad_slash",
    "NUMPAD_ASTERIX": "numpad_asterix",
    "NUMPAD_MINUS": "numpad_minus",
    "NUMPAD_PLUS": "numpad_plus",
    # punctuation (US/ANSI layout)
    "COMMA": "comma",
    "PERIOD": "period",
    "SEMI_COLON": "semi_colon",
    "QUOTE": "quote",
    "ACCENT_GRAVE": "accent_grave",
    "MINUS": "minus",
    "EQUAL": "equal",
    "LEFT_BRACKET": "left_bracket",
    "RIGHT_BRACKET": "right_bracket",
    "BACK_SLASH": "back_slash",
    "SLASH": "slash",
    # function keys
    "F1": "f1",
    "F2": "f2",
    "F3": "f3",
    "F4": "f4",
    "F5": "f5",
    "F6": "f6",
    "F7": "f7",
    "F8": "f8",
    "F9": "f9",
    "F10": "f10",
    "F11": "f11",
    "F12": "f12",
    # standalone modifiers (x11-style naming so left/right stay distinct on the wire)
    "LEFT_SHIFT": "shift_l",
    "RIGHT_SHIFT": "shift_r",
    "LEFT_CTRL": "ctrl_l",
    "RIGHT_CTRL": "ctrl_r",
    "LEFT_ALT": "alt_l",
    "RIGHT_ALT": "alt_r",
    "OSKEY": "meta",
}

# Named keys whose character the helper supplies itself via a CHAR event on
# key_down (see the helper CEF input dispatcher); the text channel must never also send
# these, or the page would type the character twice.
_HELPER_SUPPLIED_CHAR_KEYS: Final[frozenset[str]] = frozenset({"space", "enter", "numpad_enter"})

# the standard cut/copy/paste/select-all/undo/redo keys that browsers and
# native editors share; only these participate in the Ctrl-to-Meta mapping.
BROWSER_EDITOR_SHORTCUT_KEYS: Final[frozenset[str]] = frozenset({"a", "c", "v", "x", "y", "z"})


class WebKeyboardInputKind(StrEnum):
    """Helper-side keyboard command kind."""

    TEXT = "text64"
    KEY_DOWN = "key_down"
    KEY_UP = "key_up"


@dataclass(frozen=True, slots=True)
class WebKeyboardCommand:
    """One keyboard command ready for the helper control protocol."""

    kind: WebKeyboardInputKind
    payload: str
    modifiers: int = WEB_POINTER_MODIFIER_NONE

    @property
    def helper_kind(self) -> str:
        return self.kind.value

    @property
    def helper_payload(self) -> str:
        if self.kind == WebKeyboardInputKind.TEXT:
            return encode_base64_text(self.payload)
        return self.payload


def key_name_for_event(event: WebInputEvent) -> str | None:
    """Return the protocol key name for one event's key, or ``None`` if unmapped."""

    named = _NAMED_KEY_NAMES.get(event.key)
    if named is not None:
        return named
    return lowercase_single_alpha_key_name(event)


def build_keyboard_key_command(event: WebInputEvent) -> WebKeyboardCommand | None:
    """Build a ``key_down``/``key_up`` command from one press or release event.

    Independent of the text channel: any mappable key produces a key command
    regardless of whether it also carries a character, so page-side key
    shortcuts (letters, digits, punctuation, function keys) always fire DOM
    key events. Returns ``None`` for ``TEXTINPUT`` events and for keys with no
    protocol mapping.
    """

    if event.raw_type == "TEXTINPUT":
        return None
    key_name = key_name_for_event(event)
    if key_name is None:
        return None
    kind = WebKeyboardInputKind.KEY_DOWN if event.is_key_press else WebKeyboardInputKind.KEY_UP
    return WebKeyboardCommand(kind=kind, payload=key_name, modifiers=web_keyboard_modifiers_for_event(event))


def build_keyboard_text_command(event: WebInputEvent) -> WebKeyboardCommand | None:
    """Build a ``text64`` command from one event, or ``None`` if it carries no text.

    A dedicated ``TEXTINPUT`` event routes first, and a plain key press that
    already carries a printable character falls back to the same channel.
    Actual platform IME commits use the separate ``ime_commit64`` command.
    Keys whose character the helper supplies itself on ``key_down`` (space,
    enter) are excluded here so the page never sees the character twice.
    """

    if event.raw_type == "TEXTINPUT" and event.unicode:
        return WebKeyboardCommand(kind=WebKeyboardInputKind.TEXT, payload=event.unicode)
    if not event.is_key_press:
        return None
    if key_name_for_event(event) in _HELPER_SUPPLIED_CHAR_KEYS:
        return None
    if not event.has_primary_shortcut_modifier and event.unicode and event.unicode.isprintable():
        return WebKeyboardCommand(kind=WebKeyboardInputKind.TEXT, payload=event.unicode)
    return None


def web_keyboard_modifiers_for_event(event: WebInputEvent) -> int:
    """Return helper key-modifier bits for one host keyboard event."""

    mask = WEB_POINTER_MODIFIER_NONE
    if event.has_shift:
        mask |= WEB_POINTER_MODIFIER_SHIFT
    has_meta = web_key_modifier_present(event.modifiers, WebKeyModifier.META)
    if _should_map_ctrl_editor_shortcut_to_command(event, has_meta=has_meta):
        mask |= WEB_POINTER_MODIFIER_META
    elif event.has_ctrl:
        mask |= WEB_POINTER_MODIFIER_CTRL
    if event.has_alt:
        mask |= WEB_POINTER_MODIFIER_ALT
    if has_meta:
        mask |= WEB_POINTER_MODIFIER_META
    return mask


def lowercase_single_alpha_key_name(event: WebInputEvent) -> str | None:
    """Return a single ASCII letter key lowercased, or ``None`` for other keys."""

    key = event.key
    if len(key) == 1 and key.isascii() and key.isalpha():
        return key.lower()
    return None


def _should_map_ctrl_editor_shortcut_to_command(event: WebInputEvent, *, has_meta: bool) -> bool:
    # The renderer receives editor commands as Meta on both platforms.
    if not event.has_ctrl or event.has_alt or has_meta:
        return False
    key_name = lowercase_single_alpha_key_name(event)
    if event.has_shift and key_name != "z":
        return False
    return key_name in BROWSER_EDITOR_SHORTCUT_KEYS


__all__ = [
    "BROWSER_EDITOR_SHORTCUT_KEYS",
    "WebKeyboardCommand",
    "WebKeyboardInputKind",
    "build_keyboard_key_command",
    "build_keyboard_text_command",
    "key_name_for_event",
    "lowercase_single_alpha_key_name",
    "web_keyboard_modifiers_for_event",
]
