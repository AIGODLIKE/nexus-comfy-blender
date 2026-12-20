"""IME input commands for Web sessions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ....contracts.codec import encode_base64_text


class WebIMEInputKind(StrEnum):
    """Helper-side IME command kind."""

    COMMIT = "ime_commit64"
    SET_COMPOSITION = "ime_set64"
    FINISH = "ime_finish"
    CANCEL = "ime_cancel"


class WebIMEViewportRectSource(StrEnum):
    """Origin of one helper-provided IME viewport rectangle."""

    # INTENTIONAL_KEEP: Older installed helper packages emit ``ime_rect``;
    # retain their untagged rectangle source until compatibility is explicitly dropped.
    LEGACY = "legacy"
    PROBE = "probe"
    COMPOSITION = "composition"


@dataclass(frozen=True, slots=True)
class WebIMEViewportRect:
    """Latest IME caret rectangle in CEF viewport coordinates."""

    sequence: int
    x: float
    y: float
    width: float
    height: float
    surface_id: str | None = None
    source: WebIMEViewportRectSource = WebIMEViewportRectSource.LEGACY


@dataclass(frozen=True, slots=True)
class WebIMECommand:
    """One helper-protocol IME command; selection offsets use UTF-16 code units."""

    kind: WebIMEInputKind
    text: str = ""
    selection_from: int | None = None
    selection_to: int | None = None

    @property
    def helper_kind(self) -> str:
        return self.kind.value

    @property
    def helper_payload(self) -> str:
        if self.kind in {WebIMEInputKind.COMMIT, WebIMEInputKind.SET_COMPOSITION}:
            return encode_base64_text(self.text)
        return ""


__all__ = [
    "WebIMECommand",
    "WebIMEInputKind",
    "WebIMEViewportRect",
    "WebIMEViewportRectSource",
]
