# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Lightweight UI helpers for showing Nexus Web runtime notices."""

from __future__ import annotations

import unicodedata

from .contracts.ui import (
    WebUINotice,
    WebUINoticeSeverity,
)
from .public import WebRuntimeStatus

_DEFAULT_WRAP_WIDTH = 72
_MIN_WRAP_WIDTH = 12
_NOTICE_ICONS: dict[WebUINoticeSeverity, str] = {
    "info": "INFO",
    "warning": "INFO",
    "error": "ERROR",
}
_BREAK_AFTER_CHARS = frozenset(",.;:!?/\\，。；：！？、）】》]})")


def web_runtime_notice(status: WebRuntimeStatus | None = None) -> WebUINotice | None:
    """Return the current runtime notice, or ``None`` when Web is available."""

    current = _current_status(status)
    if current.available:
        return None
    preparing = current.status == "preparing"
    message = current.reason
    if current.hint:
        message = f"{message} {current.hint}"
    return WebUINotice(
        code=current.status,
        severity="info" if preparing else "error",
        title=(
            "Web 运行时正在准备 / Web runtime is preparing"
            if preparing
            else "Web 运行时暂不可用 / Web runtime unavailable"
        ),
        message=message,
        retryable=current.can_retry,
    )


def ui_notice(
    message: str,
    *,
    code: str = "ui_notice",
    severity: WebUINoticeSeverity = "info",
    title: str = "",
    retryable: bool = False,
) -> WebUINotice:
    """Create a user-facing notice without importing Blender APIs."""

    return WebUINotice(
        code=code,
        severity=_checked_severity(severity),
        title=" ".join(title.split()),
        message=" ".join(message.split()),
        retryable=retryable,
    )


def wrap_ui_text(
    text: str,
    *,
    width: int = _DEFAULT_WRAP_WIDTH,
    max_lines: int | None = None,
    placeholder: str = "...",
) -> tuple[str, ...]:
    """Wrap panel text for Blender labels, including Chinese/English mixed text."""

    checked_width = _checked_width(width)
    if max_lines is not None and max_lines <= 0:
        raise ValueError("max_lines must be positive when provided.")
    paragraphs = tuple(_normalize_paragraph(line) for line in text.splitlines()) or ("",)
    lines: list[str] = []
    for paragraph in paragraphs:
        lines.extend(_wrap_paragraph(paragraph, width=checked_width))
    wrapped = tuple(line for line in lines if line)
    if max_lines is None or len(wrapped) <= max_lines:
        return wrapped
    return _truncate_lines(wrapped, width=checked_width, max_lines=max_lines, placeholder=placeholder)


def draw_ui_message(
    layout: object,
    message: str,
    *,
    code: str = "ui_message",
    severity: WebUINoticeSeverity = "info",
    title: str = "",
    width: int = _DEFAULT_WRAP_WIDTH,
    max_lines: int | None = None,
    boxed: bool = True,
) -> bool:
    """Draw a wrapped message in a Blender-like layout."""

    notice = ui_notice(message, code=code, severity=severity, title=title)
    return draw_ui_notice(layout, notice, width=width, max_lines=max_lines, boxed=boxed)


def draw_ui_notice(
    layout: object,
    notice: WebUINotice,
    *,
    width: int = _DEFAULT_WRAP_WIDTH,
    max_lines: int | None = None,
    boxed: bool = True,
) -> bool:
    """Draw a wrapped notice in a Blender-like layout."""

    lines = _notice_lines(notice, width=width, max_lines=max_lines)
    if not lines:
        return False
    target = _layout_box(layout) if boxed else layout
    icon = _NOTICE_ICONS[_checked_severity(notice.severity)]
    for index, line in enumerate(lines):
        _layout_label(target, text=line, icon=icon if index == 0 else "NONE")
    return True


def draw_web_runtime_notice(
    layout: object,
    status: WebRuntimeStatus | None = None,
    *,
    width: int = _DEFAULT_WRAP_WIDTH,
    max_lines: int | None = None,
    boxed: bool = True,
) -> bool:
    """Draw the current Web runtime notice in a Blender-like layout."""

    notice = web_runtime_notice(status)
    if notice is None:
        return False
    return draw_ui_notice(layout, notice, width=width, max_lines=max_lines, boxed=boxed)


def _current_status(status: WebRuntimeStatus | None) -> WebRuntimeStatus:
    if status is not None:
        return status
    from . import probe_web_runtime_availability

    return probe_web_runtime_availability()


def _notice_lines(notice: WebUINotice, *, width: int, max_lines: int | None) -> tuple[str, ...]:
    parts = tuple(part for part in (notice.title, notice.message) if part)
    if not parts:
        return ()
    return wrap_ui_text("\n".join(parts), width=width, max_lines=max_lines)


def _checked_width(width: int) -> int:
    if width < _MIN_WRAP_WIDTH:
        raise ValueError(f"width must be at least {_MIN_WRAP_WIDTH}.")
    return width


def _checked_severity(severity: str) -> WebUINoticeSeverity:
    if severity not in _NOTICE_ICONS:
        raise ValueError("severity must be one of: info, warning, error.")
    if severity == "info":
        return "info"
    if severity == "warning":
        return "warning"
    if severity == "error":
        return "error"
    raise AssertionError("unreachable WebUINoticeSeverity")


def _normalize_paragraph(text: str) -> str:
    return " ".join(text.split())


def _wrap_paragraph(text: str, *, width: int) -> tuple[str, ...]:
    remaining = text
    lines: list[str] = []
    while _display_width(remaining) > width:
        limit = _fit_index(remaining, width)
        split_at = _preferred_split(remaining, limit, width)
        line = remaining[:split_at].rstrip()
        if line:
            lines.append(line)
        remaining = remaining[split_at:].lstrip()
    if remaining:
        lines.append(remaining)
    return tuple(lines)


def _display_width(text: str) -> int:
    width = 0
    for char in text:
        width += 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
    return width


def _fit_index(text: str, width: int) -> int:
    used = 0
    for index, char in enumerate(text):
        used += 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
        if used > width:
            return max(1, index)
    return len(text)


def _preferred_split(text: str, limit: int, width: int) -> int:
    candidate = 0
    for index, char in enumerate(text[:limit]):
        if char.isspace():
            candidate = index
        elif char in _BREAK_AFTER_CHARS:
            candidate = index + 1
    if candidate > 0 and _display_width(text[:candidate].rstrip()) >= width // 2:
        return candidate
    return max(1, limit)


def _truncate_lines(
    lines: tuple[str, ...],
    *,
    width: int,
    max_lines: int,
    placeholder: str,
) -> tuple[str, ...]:
    kept = list(lines[:max_lines])
    kept[-1] = _truncate_line(kept[-1], width=width, placeholder=placeholder)
    return tuple(kept)


def _truncate_line(line: str, *, width: int, placeholder: str) -> str:
    suffix = _fit_placeholder(placeholder, width)
    budget = max(0, width - _display_width(suffix))
    trimmed = line.rstrip()
    while trimmed and _display_width(trimmed) > budget:
        trimmed = trimmed[:-1].rstrip()
    return f"{trimmed}{suffix}"


def _fit_placeholder(placeholder: str, width: int) -> str:
    if _display_width(placeholder) <= width:
        return placeholder
    end = _fit_index(placeholder, width)
    return placeholder[:end]


def _layout_box(layout: object) -> object:
    box = getattr(layout, "box", None)
    if not callable(box):
        raise TypeError("layout must provide box().")
    return box()


def _layout_label(layout: object, *, text: str, icon: str) -> None:
    label = getattr(layout, "label", None)
    if not callable(label):
        raise TypeError("layout must provide label(text=..., icon=...).")
    label(text=text, icon=icon)


__all__ = [
    "WebUINotice",
    "WebUINoticeSeverity",
    "draw_ui_message",
    "draw_ui_notice",
    "draw_web_runtime_notice",
    "ui_notice",
    "web_runtime_notice",
    "wrap_ui_text",
]
