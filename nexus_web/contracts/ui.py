"""User-facing UI notice contracts for Web runtime messages."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

WebUINoticeSeverity: TypeAlias = Literal["info", "warning", "error"]


@dataclass(frozen=True, slots=True)
class WebUINotice:
    """A compact, user-facing notice suitable for Blender panel rendering."""

    code: str
    severity: WebUINoticeSeverity
    message: str
    title: str = ""
    retryable: bool = False


__all__ = [
    "WebUINotice",
    "WebUINoticeSeverity",
]
