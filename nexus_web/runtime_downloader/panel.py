"""Fixed download-card layout, copy table, draw model, and hit computation.

This module is pure geometry and text selection: it never touches GPU, blf,
or Blender.  The backend scales these logical pixels exactly once, and event
hit testing reuses the same computed values as the draw model.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final

from .model import ErrorCode, JobSource, TaskStatus, WorkStage
from .panel_copy import _COPY

CARD_WIDTH: Final = 352.0
CARD_HEIGHT: Final = 132.0
CARD_HEIGHT_PROGRESS: Final = 152.0
CARD_HEIGHT_ACTION_GRID: Final = 176.0
CARD_HEIGHT_TALL: Final = 192.0
CARD_HEIGHT_TALL_ACTION_GRID: Final = 248.0
CARD_HEIGHT_MAX: Final = CARD_HEIGHT_TALL_ACTION_GRID
MARGIN_LEFT: Final = 16.0
MARGIN_BOTTOM: Final = 16.0
PADDING: Final = 16.0
GAP_LINE: Final = 7.0
CORNER_RADIUS: Final = 12.0
FONT_TITLE: Final = 16
FONT_BODY: Final = 13
FONT_INFO: Final = 12
BAR_HEIGHT: Final = 6.0
BAR_RADIUS: Final = 3.0
BUTTON_HEIGHT: Final = 30.0
BUTTON_PAD_X: Final = 14.0
BUTTON_RADIUS: Final = 8.0
BUTTON_GAP: Final = 8.0
CLOSE_BUTTON_SIZE: Final = 20.0
INDETERMINATE_REDRAW_INTERVAL_SECONDS: Final = 1.0 / 60.0

COLOR_BACKGROUND: Final = (0.075, 0.094, 0.129, 0.97)
COLOR_TITLE: Final = (0.957, 0.965, 0.980, 1.0)
COLOR_BODY: Final = (0.761, 0.792, 0.839, 1.0)
COLOR_MUTED: Final = (0.553, 0.596, 0.667, 1.0)
COLOR_ACTIVE: Final = (0.431, 0.659, 1.0, 1.0)
COLOR_PRIMARY: Final = (0.145, 0.388, 0.922, 1.0)
COLOR_PRIMARY_HOVER: Final = (0.114, 0.306, 0.847, 1.0)
COLOR_PRIMARY_PRESSED: Final = (0.118, 0.251, 0.686, 1.0)
COLOR_BAR_TRACK: Final = (0.188, 0.220, 0.275, 1.0)
COLOR_SUCCESS: Final = (0.290, 0.871, 0.502, 1.0)
COLOR_WAITING: Final = (0.961, 0.725, 0.259, 1.0)
COLOR_ERROR: Final = (1.0, 0.420, 0.420, 1.0)
COLOR_SECONDARY: Final = (0.149, 0.176, 0.220, 1.0)
COLOR_SECONDARY_HOVER: Final = (0.188, 0.220, 0.275, 1.0)
COLOR_SECONDARY_PRESSED: Final = (0.118, 0.141, 0.180, 1.0)


_ETA_LESS_THAN_MINUTE: Final = ("不到 1 分钟", "less than 1 minute")
_ETA_MINUTES: Final = ("{minutes} 分钟", "{minutes} minutes")

Rect = tuple[float, float, float, float]
Color = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class PanelState:
    """Everything the fixed card needs to present one downloader task."""

    status: TaskStatus
    stage: WorkStage
    error_code: ErrorCode | None
    error_message: str | None
    source: JobSource | None
    downloaded_bytes: int
    total_bytes: int | None
    speed_bytes_per_second: float
    eta_seconds: float | None
    offline_override: bool
    download_cache_present: bool
    visible: bool
    window_pointer: int
    area_pointer: int
    hovered_button: str | None
    pressed_button: str | None
    update_version_unknown: bool = False
    current_runtime_version: str | None = None
    target_runtime_version: str | None = None
    macos_approval_pending: bool = False
    frame_confirmation_pending: bool = False
    failure_reason: str | None = None
    failure_location: str | None = None
    failure_remaining: int | None = None


@dataclass(frozen=True, slots=True)
class PanelButton:
    """One clickable action area inside the card."""

    key: str
    label: str
    rect: Rect
    primary: bool


@dataclass(frozen=True, slots=True)
class PanelModel:
    """Scaled draw and hit model for one frame of the card."""

    card_rect: Rect
    title: str
    status_lines: tuple[str, ...]
    progress: float | None
    indeterminate: bool
    info_lines: tuple[str, ...]
    accent: Color
    buttons: tuple[PanelButton, ...]
    close_rect: Rect
    hovered_button: str | None
    pressed_button: str | None


def copy_text(key: str, *, chinese: bool) -> str:
    """Return the fixed copy for one key in the selected language."""

    zh, en = _COPY[key]
    return zh if chinese else en


def build_panel_model(
    state: PanelState,
    *,
    scale: float,
    chinese: bool,
    measure: Callable[[str, int], float],
    offset_x: float = 0.0,
) -> PanelModel:
    """Compute the scaled card model shared by drawing and hit testing."""

    content_width = (CARD_WIDTH - 2 * PADDING) * scale
    paragraphs = _status_copy(state, chinese=chinese).splitlines()
    status_lines = _wrap_lines(paragraphs, content_width, FONT_BODY, measure)
    info_lines = _wrap_lines(_split_info_lines(state, chinese=chinese), content_width, FONT_INFO, measure)
    button_specs = _button_specs(state, chinese=chinese)
    progress = _progress_value(state)
    indeterminate = _is_indeterminate(state)
    card_w = CARD_WIDTH * scale
    if state.macos_approval_pending:
        card_height = CARD_HEIGHT_TALL
    elif _uses_action_grid(button_specs):
        card_height = CARD_HEIGHT_TALL_ACTION_GRID if info_lines else CARD_HEIGHT_ACTION_GRID
    elif info_lines:
        card_height = CARD_HEIGHT_TALL + max(0, len(info_lines) - 2) * (FONT_INFO + GAP_LINE)
    elif (progress is not None or indeterminate) and button_specs:
        card_height = CARD_HEIGHT_PROGRESS
    else:
        card_height = CARD_HEIGHT
    card_height += (len(status_lines) - len(paragraphs)) * (FONT_BODY + GAP_LINE)
    card_h = card_height * scale
    x = offset_x + MARGIN_LEFT * scale
    y = MARGIN_BOTTOM * scale
    buttons = _layout_buttons(button_specs, scale=scale, card_x=x, card_y=y, card_w=card_w, measure=measure)
    close_rect = (
        x + card_w - (PADDING + CLOSE_BUTTON_SIZE) * scale,
        y + card_h - (PADDING + CLOSE_BUTTON_SIZE) * scale,
        CLOSE_BUTTON_SIZE * scale,
        CLOSE_BUTTON_SIZE * scale,
    )
    return PanelModel(
        card_rect=(x, y, card_w, card_h),
        title=copy_text("title", chinese=chinese),
        status_lines=status_lines,
        progress=progress,
        indeterminate=indeterminate,
        info_lines=info_lines,
        accent=_accent_color(state),
        buttons=buttons,
        close_rect=close_rect,
        hovered_button=state.hovered_button,
        pressed_button=state.pressed_button,
    )


def panel_contains(model: PanelModel, x: float, y: float) -> bool:
    """Return whether the point lies inside the card rectangle."""

    return _rect_contains(model.card_rect, x, y)


def panel_hit_button(model: PanelModel, x: float, y: float) -> str | None:
    """Return the button key under the point, or the close key, or None."""

    if _rect_contains(model.close_rect, x, y):
        return "close"
    for button in model.buttons:
        if _rect_contains(button.rect, x, y):
            return button.key
    return None


def _rect_contains(rect: Rect, x: float, y: float) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x <= rx + rw and ry <= y <= ry + rh


def _wrap_lines(
    paragraphs: Iterable[str], width: float, size: int, measure: Callable[[str, int], float]
) -> tuple[str, ...]:
    lines: list[str] = []
    for paragraph in paragraphs:
        remaining = paragraph
        while measure(remaining, size) > width and len(remaining) > 1:
            # BLF measures the selected font at the same device scale as the draw call.
            fit = bisect_right(range(len(remaining) + 1), width, key=lambda end: measure(remaining[:end], size)) - 1
            end = remaining.rfind(" ", 1, fit + 1)
            if end < 1:
                end = max(1, fit)
            lines.append(remaining[:end].rstrip())
            remaining = remaining[end:].lstrip()
        lines.append(remaining)
    return tuple(lines)


def _measure(measure: Callable[[str, int], float], text: str, size: int) -> float:
    return float(measure(text, size))


def _status_copy(state: PanelState, *, chinese: bool) -> str:
    error_key = _error_copy_key(state)
    if error_key is not None:
        return copy_text(error_key, chinese=chinese)
    if state.frame_confirmation_pending:
        return copy_text("frame_confirmation", chinese=chinese)
    if state.status is TaskStatus.UPDATE_AVAILABLE and state.update_version_unknown:
        return copy_text("install_available", chinese=chinese)
    status_key = {
        TaskStatus.PROMPT: "prompt",
        TaskStatus.UPDATE_AVAILABLE: "update_available",
        TaskStatus.PAUSED: "paused",
        TaskStatus.DONE: "done",
    }.get(state.status)
    if status_key is not None:
        return copy_text(status_key, chinese=chinese)
    if state.status is TaskStatus.WAITING and state.stage is WorkStage.NONE:
        key = "waiting_for_use" if state.error_code is ErrorCode.IN_USE else "preparing_install"
        return copy_text(key, chinese=chinese)
    if state.stage.value in _COPY:
        return copy_text(state.stage.value, chinese=chinese)
    return copy_text("install", chinese=chinese)


def _error_copy_key(state: PanelState) -> str | None:
    if state.status is TaskStatus.UPDATE_AVAILABLE:
        if state.error_code is ErrorCode.OFFLINE:
            return "update_offline_forced" if state.offline_override else "offline"
        if state.error_code is ErrorCode.NO_PACKAGE:
            return "update_source_unavailable"
    return _install_error_copy_key(state)


def _install_error_copy_key(state: PanelState) -> str | None:
    if state.error_code is None or state.status not in (
        TaskStatus.ERROR,
        TaskStatus.PROMPT,
        TaskStatus.UPDATE_AVAILABLE,
    ):
        return None
    if state.error_code is ErrorCode.OFFLINE and state.offline_override:
        return "offline_forced"
    if (
        state.failure_reason not in (None, "install")
        and state.failure_reason in _COPY
        and not state.macos_approval_pending
    ):
        return state.failure_reason
    if state.error_code is ErrorCode.INSTALL:
        return "install_error"
    if state.error_code is ErrorCode.START:
        return "macos_approval" if state.macos_approval_pending else "start_error"
    return state.error_code.value


def _progress_value(state: PanelState) -> float | None:
    if state.status is TaskStatus.DONE:
        return 1.0
    if state.stage is not WorkStage.DOWNLOAD or state.total_bytes in (None, 0):
        return None
    return min(1.0, state.downloaded_bytes / (state.total_bytes or 1))


def _is_indeterminate(state: PanelState) -> bool:
    return indeterminate_progress_active(
        status=state.status,
        stage=state.stage,
        total_bytes=state.total_bytes,
    )


def indeterminate_progress_active(
    *,
    status: TaskStatus,
    stage: WorkStage,
    total_bytes: int | None,
) -> bool:
    """Return whether the task needs a continuously animated progress track."""

    return status in (TaskStatus.RUNNING, TaskStatus.WAITING) and (
        stage
        in (
            WorkStage.FETCH,
            WorkStage.VERIFY,
            WorkStage.EXTRACT,
            WorkStage.INSTALL,
            WorkStage.START,
        )
        or (stage is WorkStage.DOWNLOAD and not total_bytes)
    )


def panel_refresh_interval_seconds(
    *,
    drawing: bool,
    worker_alive: bool,
    status: TaskStatus,
    stage: WorkStage,
    total_bytes: int | None,
) -> float:
    """Return the redraw cadence needed by the current visible task."""

    live_progress = worker_alive or (status is TaskStatus.WAITING and stage is WorkStage.START)
    if not drawing or not live_progress:
        return 0.5
    if indeterminate_progress_active(status=status, stage=stage, total_bytes=total_bytes):
        return INDETERMINATE_REDRAW_INTERVAL_SECONDS
    if status is TaskStatus.RUNNING and stage is WorkStage.DOWNLOAD:
        return 0.1
    return 0.5


def _split_info_lines(state: PanelState, *, chinese: bool) -> tuple[str, ...]:
    if state.failure_remaining is not None and state.status is TaskStatus.ERROR:
        return (
            (f"剩余待处理项：{state.failure_remaining}" if chinese else f"Remaining items: {state.failure_remaining}"),
        )
    if state.status is TaskStatus.UPDATE_AVAILABLE and state.total_bytes:
        unknown = copy_text("version_unknown", chinese=chinese)
        return (
            copy_text("current_version", chinese=chinese).format(version=state.current_runtime_version or unknown),
            copy_text("target_version", chinese=chinese).format(version=state.target_runtime_version or unknown),
            copy_text("update_size", chinese=chinese).format(size=_format_bytes(state.total_bytes)),
        )
    if state.stage is not WorkStage.DOWNLOAD or not state.total_bytes:
        return ()
    return _download_info_lines(state, total_bytes=state.total_bytes, chinese=chinese)


def _download_info_lines(state: PanelState, *, total_bytes: int, chinese: bool) -> tuple[str, ...]:
    downloaded = _format_bytes(state.downloaded_bytes)
    total = _format_bytes(total_bytes)
    percent = int(state.downloaded_bytes * 100 / max(1, total_bytes))
    speed = f"{_format_bytes(int(state.speed_bytes_per_second))}/s"
    eta = _eta_copy(state, chinese=chinese)
    first = f"{downloaded} / {total} · {percent}%"
    if not eta:
        second = speed
    elif chinese:
        second = f"{speed} · 预计剩余 {eta}"
    else:
        second = f"{speed} · {eta} remaining"
    return (first, second)


def _eta_copy(state: PanelState, *, chinese: bool) -> str:
    if state.eta_seconds is None or state.eta_seconds <= 0:
        return ""
    if state.eta_seconds < 60:
        zh, en = _ETA_LESS_THAN_MINUTE
        return zh if chinese else en
    minutes = int(-(-state.eta_seconds // 60))
    zh, en = _ETA_MINUTES
    if chinese:
        return zh.format(minutes=minutes)
    if minutes == 1:
        return "1 minute"
    return en.format(minutes=minutes)


def _format_bytes(value: int) -> str:
    mib = value / (1024 * 1024)
    if mib >= 1:
        text = f"{mib:.1f}"
        return f"{text.removesuffix('.0')} MiB"
    kib = value / 1024
    if kib >= 1:
        return f"{kib:.0f} KiB"
    return f"{value} B"


def _accent_color(state: PanelState) -> Color:
    if _error_copy_key(state) is not None:
        return COLOR_ERROR
    if state.status is TaskStatus.DONE:
        return COLOR_SUCCESS
    if state.status is TaskStatus.PAUSED or (
        state.status is TaskStatus.WAITING and state.error_code is ErrorCode.IN_USE
    ):
        return COLOR_WAITING
    return COLOR_ACTIVE


def _button_specs(state: PanelState, *, chinese: bool) -> tuple[tuple[str, str, bool], ...]:
    specs = _base_button_specs(state, chinese=chinese)
    if state.macos_approval_pending and state.failure_location is not None:
        return (_action_spec("open_location_action", chinese=chinese), *specs)
    if _error_copy_key(state) is not None and state.failure_reason is not None:
        extra: tuple[tuple[str, str, bool], ...] = (_action_spec("details_action", chinese=chinese),)
        if state.failure_location is not None:
            extra = (_action_spec("open_location_action", chinese=chinese), *extra)
        specs = (*extra, *specs)
    if (
        state.download_cache_present
        and state.status in (TaskStatus.PROMPT, TaskStatus.PAUSED, TaskStatus.ERROR)
        and state.error_code in (None, ErrorCode.INVALID_PACKAGE, ErrorCode.SPACE)
    ):
        return (_action_spec("clear_cache_action", chinese=chinese), *specs)
    return specs


def _base_button_specs(state: PanelState, *, chinese: bool) -> tuple[tuple[str, str, bool], ...]:
    if state.status is TaskStatus.PROMPT:
        if state.error_code is ErrorCode.OFFLINE and state.offline_override:
            return (_action_spec("local_action", chinese=chinese, primary=True),)
        next_action = "retry_action" if state.error_code is not None else "download_action"
        return (
            _action_spec("local_action", chinese=chinese),
            _action_spec(next_action, chinese=chinese, primary=True),
        )
    if state.status is TaskStatus.UPDATE_AVAILABLE:
        label_key = "install_server_action" if state.update_version_unknown else "update_action"
        return (
            _action_spec("later_action", chinese=chinese),
            ("update_action", copy_text(label_key, chinese=chinese), True),
        )
    if state.status is TaskStatus.RUNNING and state.stage is WorkStage.DOWNLOAD:
        return (_action_spec("pause_action", chinese=chinese),)
    if state.status is TaskStatus.PAUSED:
        return (
            _action_spec("local_action", chinese=chinese),
            _action_spec("resume_action", chinese=chinese, primary=True),
        )
    if state.status is TaskStatus.ERROR:
        return _error_buttons(state, chinese=chinese)
    return ()


def _action_spec(key: str, *, chinese: bool, primary: bool = False) -> tuple[str, str, bool]:
    return (key, copy_text(key, chinese=chinese), primary)


def _error_buttons(
    state: PanelState,
    *,
    chinese: bool,
) -> tuple[tuple[str, str, bool], ...]:
    def action(key: str, primary: bool) -> tuple[str, str, bool]:
        return _action_spec(key, chinese=chinese, primary=primary)

    code = state.error_code
    if code is ErrorCode.TARGET_CHANGED and state.source is JobSource.LOCAL:
        return (action("reselect_action", True),)
    if code in (
        ErrorCode.OFFLINE,
        ErrorCode.NETWORK,
        ErrorCode.NO_PACKAGE,
        ErrorCode.INVALID_MANIFEST,
        ErrorCode.INCOMPATIBLE,
    ):
        return (action("local_action", False), action("retry_action", True))
    if code is ErrorCode.INVALID_PACKAGE:
        if state.source is JobSource.LOCAL:
            return (action("retry_action", False), action("reselect_action", True))
        return (action("local_action", False), action("retry_action", True))
    if code is ErrorCode.SPACE:
        if state.failure_reason == "space_cache":
            return (action("local_action", False), action("retry_action", True))
        return (action("retry_action", True),)
    if code in (ErrorCode.IN_USE, ErrorCode.INSTALL, ErrorCode.START, ErrorCode.WORKER):
        return (action("retry_action", True),)
    return ()


def _layout_buttons(
    specs: tuple[tuple[str, str, bool], ...],
    *,
    scale: float,
    card_x: float,
    card_y: float,
    card_w: float,
    measure: Callable[[str, int], float],
) -> tuple[PanelButton, ...]:
    if not specs:
        return ()
    if _uses_action_grid(specs):
        secondary = tuple(spec for spec in specs if not spec[2])
        primary = tuple(spec for spec in specs if spec[2])
        return (
            *_layout_button_row(
                secondary,
                row=1,
                fill=True,
                scale=scale,
                card_x=card_x,
                card_y=card_y,
                card_w=card_w,
                measure=measure,
            ),
            *_layout_button_row(
                primary,
                row=0,
                fill=True,
                scale=scale,
                card_x=card_x,
                card_y=card_y,
                card_w=card_w,
                measure=measure,
            ),
        )
    fill = any(key == "clear_cache_action" for key, _label, _primary in specs)
    return _layout_button_row(
        specs,
        row=0,
        fill=fill,
        scale=scale,
        card_x=card_x,
        card_y=card_y,
        card_w=card_w,
        measure=measure,
    )


def _uses_action_grid(specs: tuple[tuple[str, str, bool], ...]) -> bool:
    return (
        len(specs) >= 3
        and any(primary for _key, _label, primary in specs)
        and any(not primary for _key, _label, primary in specs)
    )


def _layout_button_row(
    specs: tuple[tuple[str, str, bool], ...],
    *,
    row: int,
    fill: bool,
    scale: float,
    card_x: float,
    card_y: float,
    card_w: float,
    measure: Callable[[str, int], float],
) -> tuple[PanelButton, ...]:
    if not specs:
        return ()
    height = BUTTON_HEIGHT * scale
    gap = BUTTON_GAP * scale
    available = card_w - 2 * PADDING * scale
    if fill:
        width = (available - gap * (len(specs) - 1)) / len(specs)
        widths = [width] * len(specs)
        x = card_x + PADDING * scale
    else:
        widths = [_measure(measure, label, FONT_BODY) + 2 * BUTTON_PAD_X * scale for _key, label, _primary in specs]
        total = sum(widths) + gap * (len(specs) - 1)
        x = card_x + card_w - PADDING * scale - total
    y = card_y + (PADDING + row * (BUTTON_HEIGHT + BUTTON_GAP)) * scale
    buttons: list[PanelButton] = []
    for (key, label, primary), width in zip(specs, widths, strict=True):
        buttons.append(PanelButton(key=key, label=label, rect=(x, y, width, height), primary=primary))
        x += width + gap
    return tuple(buttons)


def panel_event_kind(event_type: str, event_value: str) -> str | None:
    """Map one Blender event type/value pair to a panel event kind."""

    if event_type == "MOUSEMOVE":
        return "move"
    if event_type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
        return "wheel"
    if event_type == "LEFTMOUSE" and event_value == "PRESS":
        return "press"
    if event_type == "LEFTMOUSE" and event_value == "RELEASE":
        return "release"
    if event_type.endswith("MOUSE") and event_value in {"PRESS", "RELEASE"}:
        return "consume"
    return None


__all__ = [
    "BAR_HEIGHT",
    "BAR_RADIUS",
    "BUTTON_GAP",
    "BUTTON_HEIGHT",
    "BUTTON_PAD_X",
    "BUTTON_RADIUS",
    "CARD_HEIGHT",
    "CARD_HEIGHT_ACTION_GRID",
    "CARD_HEIGHT_MAX",
    "CARD_HEIGHT_PROGRESS",
    "CARD_HEIGHT_TALL",
    "CARD_HEIGHT_TALL_ACTION_GRID",
    "CARD_WIDTH",
    "COLOR_ACTIVE",
    "COLOR_BACKGROUND",
    "COLOR_BODY",
    "COLOR_BAR_TRACK",
    "COLOR_ERROR",
    "COLOR_MUTED",
    "COLOR_PRIMARY",
    "COLOR_PRIMARY_HOVER",
    "COLOR_PRIMARY_PRESSED",
    "COLOR_SECONDARY",
    "COLOR_SECONDARY_HOVER",
    "COLOR_SECONDARY_PRESSED",
    "COLOR_SUCCESS",
    "COLOR_TITLE",
    "COLOR_WAITING",
    "CORNER_RADIUS",
    "FONT_BODY",
    "FONT_INFO",
    "FONT_TITLE",
    "INDETERMINATE_REDRAW_INTERVAL_SECONDS",
    "PanelButton",
    "PanelModel",
    "PanelState",
    "build_panel_model",
    "copy_text",
    "indeterminate_progress_active",
    "panel_refresh_interval_seconds",
    "panel_event_kind",
    "panel_contains",
    "panel_hit_button",
]
