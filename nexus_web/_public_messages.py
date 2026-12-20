"""Public-safe message helpers for the Nexus Web facade."""

from __future__ import annotations

import re
from typing import Final

from .public import WebErrorKind

_PUBLIC_ERROR_MESSAGES: dict[WebErrorKind, str] = {
    WebErrorKind.INVALID_INPUT: "Web facade input is invalid.",
    WebErrorKind.PERMISSION_DENIED: "Web operation is not permitted.",
    WebErrorKind.NOT_FOUND: "Web target was not found.",
    WebErrorKind.ALREADY_EXISTS: "Web target already exists.",
    WebErrorKind.RESOURCE_EXHAUSTED: "Web runtime is busy or out of available window capacity.",
    WebErrorKind.RUNTIME_MISSING: "Nexus Web runtime is missing.",
    WebErrorKind.RUNTIME_INCOMPATIBLE: "Nexus Web runtime is not compatible with this Blender environment.",
    WebErrorKind.HELPER_FAILED: "Nexus Web helper failed to complete the operation.",
    WebErrorKind.RENDER_FAILED: "Nexus Web window rendering failed.",
    WebErrorKind.NAVIGATION_BLOCKED: "Web navigation was blocked.",
    WebErrorKind.INTERNAL_ERROR: "Nexus Web operation failed.",
}
_PUBLIC_RUNTIME_REASONS: dict[str, str] = {
    "available": "Nexus UI Web is available.",
    "preparing": "Nexus UI Web is preparing. Try again shortly.",
    "missing": "Nexus UI Web runtime is missing.",
    "unsupported": "Nexus UI Web is not available on this platform.",
    "unavailable": "Nexus UI Web runtime is unavailable.",
}
_GENERIC_MESSAGE_KINDS: Final[frozenset[WebErrorKind]] = frozenset(
    {
        WebErrorKind.RUNTIME_MISSING,
        WebErrorKind.RUNTIME_INCOMPATIBLE,
        WebErrorKind.HELPER_FAILED,
        WebErrorKind.RENDER_FAILED,
        WebErrorKind.INTERNAL_ERROR,
    }
)
_SENSITIVE_TEXT_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\bses_[A-Za-z0-9_.:-]+\b"),
    re.compile(r"\bsession-[A-Za-z0-9_.:-]+\b"),
    re.compile(r"\bsurface-[A-Za-z0-9_.:-]+\b"),
    re.compile(r"\bdoc_[A-Za-z0-9_.:-]+\b"),
    re.compile(r"\bdocument-[A-Za-z0-9_.:-]+\b"),
    re.compile(r"\b[A-Za-z]:\\[^\s]+"),
    re.compile(r"(?<!\w)/(?:[^\s:]+/)+[^\s]+"),
)
_SENSITIVE_TEXT_MARKERS: Final[tuple[str, ...]] = (
    "session_id",
    "surface_id",
    "document_id",
    "browser_id",
    "helper_key",
    "slot_id",
    "websessionerrorcode",
    "webuierrorcode",
    "traceback",
    "exception",
    " stack ",
    "event log",
    " helper ",
    " helpers ",
    " native ",
    " surface ",
    " surfaces ",
    " document ",
    " documents ",
    "create_surface",
    "close_surface",
    "surface_geometry",
    "runtime package candidate",
    "native bridge",
    "native draw",
    "native bridge library",
    "symbol resolver",
    "helper process",
    "helper pid",
    "fifo",
    ".dylib",
    ".dll",
    ".so",
)


def public_window_message(*, status: str, error: WebErrorKind | None, message: str) -> str:
    if error is not None:
        return public_error_message(error, message)
    return public_success_message(message, fallback=_public_status_message(status))


def public_success_message(message: str, *, fallback: str) -> str:
    if not message.strip() or _has_sensitive_public_detail(message):
        return fallback
    return message


def public_error_message(kind: WebErrorKind, message: str) -> str:
    if not message.strip() or kind in _GENERIC_MESSAGE_KINDS or _has_sensitive_public_detail(message):
        return _PUBLIC_ERROR_MESSAGES[kind]
    return message


def public_runtime_reason(status: str) -> str:
    return _PUBLIC_RUNTIME_REASONS.get(status, _PUBLIC_RUNTIME_REASONS["unavailable"])


def _public_status_message(status: str) -> str:
    if status == "opening":
        return "Web window is opening."
    if status == "running":
        return "Web window is running."
    if status == "hidden":
        return "Web window is hidden."
    if status == "closing":
        return "Web window is closing."
    if status == "closed":
        return "Web window is closed."
    if status == "error":
        return "Web window has an error."
    return "Web window state is unknown."


def _has_sensitive_public_detail(message: str) -> bool:
    if not message:
        return False
    normalized = f" {message.lower()} "
    if any(marker in normalized for marker in _SENSITIVE_TEXT_MARKERS):
        return True
    if re.search(r"\bsessions?\b", normalized):
        return True
    if re.search(r"\bslots?\b", normalized):
        return True
    return any(pattern.search(message) for pattern in _SENSITIVE_TEXT_PATTERNS)
