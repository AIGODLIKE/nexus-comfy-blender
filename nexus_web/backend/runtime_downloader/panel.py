"""Blender runtime downloader panel rendering and hit geometry."""

from __future__ import annotations

import importlib
import math
import os
import time
from pathlib import Path
from typing import cast

from ...runtime_downloader.controller import DownloaderController
from ...runtime_downloader.job_runtime import DownloaderPanelFrame
from ...runtime_downloader.panel import (
    BAR_HEIGHT,
    BAR_RADIUS,
    BUTTON_RADIUS,
    CARD_HEIGHT_MAX,
    CARD_WIDTH,
    COLOR_BACKGROUND,
    COLOR_BAR_TRACK,
    COLOR_BODY,
    COLOR_MUTED,
    COLOR_PRIMARY,
    COLOR_PRIMARY_HOVER,
    COLOR_PRIMARY_PRESSED,
    COLOR_SECONDARY,
    COLOR_SECONDARY_HOVER,
    COLOR_SECONDARY_PRESSED,
    COLOR_TITLE,
    CORNER_RADIUS,
    FONT_BODY,
    FONT_INFO,
    FONT_TITLE,
    GAP_LINE,
    MARGIN_BOTTOM,
    MARGIN_LEFT,
    PADDING,
    PanelModel,
    build_panel_model,
)
from .. import environment
from ..viewport.area import BlenderAreaCandidateSnapshot, find_bindable_area_by_key, snapshot_area_regions
from ..viewport.display import current_web_window_display_scale
from .blender import blender_locale

_MACOS_CHINESE_FONT_CANDIDATES = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
)
_SHIMMER_BLOCK_WIDTH = 64.0
_SHIMMER_SPEED = 120.0

_panel_font_cache: tuple[str, int, bool] | None = None


def _chinese_font_candidates() -> tuple[str, ...]:
    if os.name == "nt":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        return (str(Path(windir) / "Fonts" / "msyh.ttc"),)
    return _MACOS_CHINESE_FONT_CANDIDATES


def _blf_module() -> object | None:
    try:
        module = importlib.import_module("blf")
    except ImportError:
        return None
    return module


def _panel_font() -> tuple[int, bool]:
    """Return the (blf font id, chinese-capable) pair for the panel."""

    global _panel_font_cache
    locale = blender_locale().lower()
    if _panel_font_cache is not None and _panel_font_cache[0] == locale:
        return (_panel_font_cache[1], _panel_font_cache[2])
    blf = _blf_module()
    if blf is None:
        _panel_font_cache = (locale, 0, False)
        return (0, False)
    chinese = locale.startswith("zh")
    if chinese:
        load = getattr(blf, "load", None)
        for candidate in _chinese_font_candidates():
            if not Path(candidate).is_file() or not callable(load):
                continue
            font_id = load(candidate)
            if isinstance(font_id, int) and font_id >= 0:
                _panel_font_cache = (locale, font_id, True)
                return (font_id, True)
    _panel_font_cache = (locale, 0, False)
    return (0, False)


def _measure_text_width(font_id: int, text: str, size: int) -> float:
    blf = _blf_module()
    if blf is None:
        return float(len(text) * size)
    size_fn = getattr(blf, "size", None)
    dimensions = getattr(blf, "dimensions", None)
    if not callable(size_fn) or not callable(dimensions):
        return float(len(text) * size)
    size_fn(font_id, size)
    measured = dimensions(font_id, text)
    if not isinstance(measured, (tuple, list)) or not measured:
        return 0.0
    return float(cast("float", measured[0]))


def _rounded_rect_vertices(
    x: float, y: float, w: float, h: float, radius: float, *, segments: int = 4
) -> list[tuple[float, float]]:
    radius = min(radius, w / 2, h / 2)
    corners = (
        (x + radius, y + radius, math.pi),
        (x + w - radius, y + radius, -math.pi / 2),
        (x + w - radius, y + h - radius, 0.0),
        (x + radius, y + h - radius, math.pi / 2),
    )
    vertices: list[tuple[float, float]] = []
    for cx, cy, start_angle in corners:
        for index in range(segments + 1):
            angle = start_angle + (math.pi / 2) * (index / segments)
            vertices.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return vertices


def _uniform_color_shader() -> object | None:
    module = environment.load_gpu_module()
    if module is None:
        return None
    shader_module = getattr(module, "shader", None)
    from_builtin = getattr(shader_module, "from_builtin", None)
    if not callable(from_builtin):
        return None
    shader: object = from_builtin("UNIFORM_COLOR")
    return shader


def _draw_shader_batch(
    shader: object, draw_mode: str, positions: list[tuple[float, float]], color: tuple[float, float, float, float]
) -> None:
    batch_extras = _gpu_extras_batch_module()
    if batch_extras is None:
        return
    batch_for_shader = getattr(batch_extras, "batch_for_shader", None)
    uniform_float = getattr(shader, "uniform_float", None)
    if not callable(batch_for_shader) or not callable(uniform_float):
        return
    batch: object = batch_for_shader(shader, draw_mode, {"pos": positions})
    uniform_float("color", color)
    draw = getattr(batch, "draw", None)
    if callable(draw):
        draw(shader)


def _gpu_extras_batch_module() -> object | None:
    try:
        module = importlib.import_module("gpu_extras.batch")
    except ImportError:
        return None
    return module


def _fill_rounded_rect(
    shader: object, rect: tuple[float, float, float, float], radius: float, color: tuple[float, float, float, float]
) -> None:
    x, y, w, h = rect
    vertices = _rounded_rect_vertices(x, y, w, h, radius)
    fan_center = (x + w / 2, y + h / 2)
    fan: list[tuple[float, float]] = [fan_center, *vertices, vertices[0]]
    _draw_shader_batch(shader, "TRI_FAN", fan, color)


def _draw_text(
    font_id: int, text: str, size: int, position: tuple[float, float], color: tuple[float, float, float, float]
) -> None:
    blf = _blf_module()
    if blf is None:
        return
    size_fn = getattr(blf, "size", None)
    position_fn = getattr(blf, "position", None)
    color_fn = getattr(blf, "color", None)
    draw_fn = getattr(blf, "draw", None)
    if size_fn is None or position_fn is None or color_fn is None or draw_fn is None:
        return
    size_fn(font_id, size)
    position_fn(font_id, position[0], position[1], 0)
    color_fn(font_id, color[0], color[1], color[2], color[3])
    draw_fn(font_id, text)


def draw_downloader_card(*, area_key: object, downloader: DownloaderController) -> None:
    """Draw the fixed download card inside one bindable area."""

    from ...contracts.errors import ignore_exception
    from ..viewport.draw import run_with_alpha_blend

    view = downloader.panel_state()
    if view is None or not view.visible:
        return
    key_window = int(getattr(area_key, "window_pointer", 0) or 0)
    key_area = int(getattr(area_key, "area_pointer", 0) or 0)
    if (view.window_pointer, view.area_pointer) != (key_window, key_area):
        return
    bpy = environment.require_bpy_module()
    area = find_bindable_area_by_key(getattr(bpy, "context", None), window_pointer=key_window, area_pointer=key_area)
    if area is None:
        return
    scale = current_web_window_display_scale(window_pointer=key_window)
    frame = _panel_frame_for_area(area, scale=scale)
    if frame is None:
        return
    font_id, chinese = _panel_font()
    model = build_panel_model(
        view,
        scale=scale,
        offset_x=frame.offset_x,
        chinese=chinese,
        measure=lambda text, size: _measure_text_width(font_id, text, int(size * scale)),
    )
    try:
        run_with_alpha_blend(lambda: _draw_card_model(model, font_id, scale))
    except RuntimeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to draw the runtime downloader card",
            throttle_key="NexusWebBackend:downloader_card_draw",
        )


def _draw_card_model(model: PanelModel, font_id: int, scale: float) -> None:
    shader = _uniform_color_shader()
    if shader is None:
        return
    x, y, w, h = model.card_rect
    text_x = x + PADDING * scale
    title_y = y + h - (PADDING + FONT_TITLE) * scale
    status_y = title_y - (FONT_TITLE + GAP_LINE + FONT_BODY) * scale
    bar_y = status_y - len(model.status_lines) * (FONT_BODY + GAP_LINE) * scale - BAR_HEIGHT * scale
    bar_rect = (text_x, bar_y, w - 2 * PADDING * scale, BAR_HEIGHT * scale)

    # Draw every GPU shape before BLF text. BLF may alter blend state, while
    # the card relies on one exact alpha-blend scope for stable cross-platform colors.
    _fill_rounded_rect(shader, (x, y, w, h), CORNER_RADIUS * scale, COLOR_BACKGROUND)
    if model.progress is not None or model.indeterminate:
        _fill_rounded_rect(shader, bar_rect, BAR_RADIUS * scale, COLOR_BAR_TRACK)
        if model.progress is not None and model.progress > 0.0:
            progress_w = min(bar_rect[2], max(BAR_RADIUS * 2 * scale, bar_rect[2] * model.progress))
            _fill_rounded_rect(
                shader, (bar_rect[0], bar_rect[1], progress_w, bar_rect[3]), BAR_RADIUS * scale, model.accent
            )
        elif model.indeterminate:
            block = _SHIMMER_BLOCK_WIDTH * scale
            offset = (time.monotonic() * _SHIMMER_SPEED * scale) % (bar_rect[2] + block) - block
            shimmer_x = max(bar_rect[0], bar_rect[0] + offset)
            shimmer_w = min(block, bar_rect[0] + bar_rect[2] - shimmer_x)
            if shimmer_w > 0:
                _fill_rounded_rect(
                    shader,
                    (shimmer_x, bar_rect[1], shimmer_w, bar_rect[3]),
                    BAR_RADIUS * scale,
                    model.accent,
                )
    _draw_card_button_backgrounds(shader, model, scale)
    _draw_card_close_button(shader, model, scale)

    _draw_text(font_id, model.title, int(FONT_TITLE * scale), (text_x, title_y), COLOR_TITLE)
    status_step = (FONT_BODY + GAP_LINE) * scale
    for index, line in enumerate(model.status_lines):
        position = (text_x, status_y - index * status_step)
        _draw_text(font_id, line, int(FONT_BODY * scale), position, model.accent)
    info_y = bar_y - (GAP_LINE + FONT_INFO) * scale
    info_step = (FONT_INFO + GAP_LINE) * scale
    for index, line in enumerate(model.info_lines):
        position = (text_x, info_y - index * info_step)
        _draw_text(font_id, line, int(FONT_INFO * scale), position, COLOR_BODY)
    for button in model.buttons:
        label_w = _measure_text_width(font_id, button.label, int(FONT_BODY * scale))
        label_x = button.rect[0] + (button.rect[2] - label_w) / 2
        label_y = button.rect[1] + (button.rect[3] - FONT_BODY * scale) / 2
        _draw_text(font_id, button.label, int(FONT_BODY * scale), (label_x, label_y), COLOR_TITLE)


def _draw_card_button_backgrounds(shader: object, model: PanelModel, scale: float) -> None:
    for button in model.buttons:
        if model.pressed_button == button.key:
            color = COLOR_PRIMARY_PRESSED if button.primary else COLOR_SECONDARY_PRESSED
        elif model.hovered_button == button.key:
            color = COLOR_PRIMARY_HOVER if button.primary else COLOR_SECONDARY_HOVER
        else:
            color = COLOR_PRIMARY if button.primary else COLOR_SECONDARY
        _fill_rounded_rect(shader, button.rect, BUTTON_RADIUS * scale, color)


def _draw_card_close_button(shader: object, model: PanelModel, scale: float) -> None:
    close_x, close_y, close_w, close_h = model.close_rect
    if model.hovered_button == "close":
        _fill_rounded_rect(shader, model.close_rect, close_w / 2, COLOR_SECONDARY_HOVER)
    inset = close_w * 0.3
    lines = (
        (close_x + inset, close_y + inset),
        (close_x + close_w - inset, close_y + close_h - inset),
        (close_x + inset, close_y + close_h - inset),
        (close_x + close_w - inset, close_y + inset),
    )
    _draw_shader_batch(shader, "LINES", list(lines), COLOR_MUTED)


def panel_frame_for_downloader(window_pointer: int, area_pointer: int) -> DownloaderPanelFrame | None:
    bpy = environment.load_bpy_module()
    area = find_bindable_area_by_key(
        getattr(bpy, "context", None),
        window_pointer=window_pointer,
        area_pointer=area_pointer,
    )
    if area is None:
        return None
    scale = current_web_window_display_scale(window_pointer=window_pointer)
    return _panel_frame_for_area(area, scale=scale)


def panel_candidate_fits(candidate: BlenderAreaCandidateSnapshot) -> bool:
    return panel_frame_for_downloader(candidate.window_pointer, candidate.area_pointer) is not None


def _panel_frame_for_area(area: object, *, scale: float) -> DownloaderPanelFrame | None:
    regions = snapshot_area_regions(area)
    window = next((region for region in regions if region.region_type == "WINDOW"), None)
    if window is None:
        return None
    left, right = window.x, window.x + window.width
    for region in regions:
        if region.region_type not in {"TOOLS", "UI"} or region.width <= 1 or region.height <= 1:
            continue
        if region.x <= window.x < region.x + region.width:
            left = max(left, region.x + region.width)
        elif region.x < window.x + window.width <= region.x + region.width:
            right = min(right, region.x)
    if not _panel_size_fits(width=right - left, height=window.height, scale=scale):
        return None
    return DownloaderPanelFrame(scale=scale, offset_x=float(left - window.x))


def _panel_size_fits(*, width: int, height: int, scale: float) -> bool:
    return width >= (MARGIN_LEFT + CARD_WIDTH) * scale and height >= (MARGIN_BOTTOM + CARD_HEIGHT_MAX) * scale
