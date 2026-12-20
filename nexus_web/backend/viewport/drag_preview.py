"""Owned Blender image and GPU drawing for a cursor-following preview."""

from __future__ import annotations

from array import array
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from importlib import import_module
from typing import Protocol, cast

from ...contracts.drag import WebDragFeedback, WebDragPreview
from ..environment import load_gpu_module, require_bpy_module
from .display.metrics import current_web_window_display_scale
from .draw import run_with_alpha_blend


class _Pixels(Protocol):
    def __len__(self) -> int: ...
    def foreach_get(self, values: array[float]) -> None: ...
    def foreach_set(self, values: array[float]) -> None: ...


class _Image(Protocol):
    size: Sequence[int]
    pixels: _Pixels

    def update(self) -> None: ...


class _Images(Protocol):
    def load(self, filepath: str, *, check_existing: bool) -> _Image: ...
    def remove(self, image: _Image) -> None: ...


def current_context() -> object:
    return cast(object, require_bpy_module().context)


def current_region_pointer(context: object | None = None) -> int | None:
    active_context = current_context() if context is None else context
    pointer = getattr(getattr(active_context, "region", None), "as_pointer", None)
    value = pointer() if callable(pointer) else None
    return value if isinstance(value, int) else None


class DragPreview:
    """Keep only our own image; create the texture in a valid draw context."""

    def __init__(self, preview: WebDragPreview) -> None:
        self._images = cast(_Images, require_bpy_module().data.images)
        self._image: _Image | None = self._images.load(str(preview.path), check_existing=False)
        self._texture: object | None = None
        self._preview = preview
        with ExitStack() as rollback:
            rollback.callback(self.close)
            width, height = self._image.size
            if width <= 0 or height <= 0:
                raise ValueError("Drag preview image is empty.")
            pixels = array("f", [0.0]) * len(self._image.pixels)
            self._image.pixels.foreach_get(pixels)
            for index in range(3, len(pixels), 4):
                pixels[index] *= preview.opacity
            self._image.pixels.foreach_set(pixels)
            self._image.update()
            factor = min(preview.size[0] / width, preview.size[1] / height)
            self._size = (width * factor, height * factor)
            rollback.pop_all()

    def draw(self, x: float, y: float, window_pointer: int) -> None:
        if self._image is None:
            return
        gpu = load_gpu_module()
        if gpu is None:
            raise RuntimeError("Blender GPU is unavailable for the drag preview.")
        if self._texture is None:
            self._texture = cast(object, gpu.texture.from_image(self._image))
        draw_texture = cast(
            Callable[[object, tuple[float, float], float, float, bool], None],
            import_module("gpu_extras.presets").draw_texture_2d,
        )
        scale = current_web_window_display_scale(window_pointer=window_pointer)
        width, height = (value * scale for value in self._size)
        left = x + self._preview.offset[0] * scale
        bottom = y + self._preview.offset[1] * scale - height
        run_with_alpha_blend(lambda: draw_texture(self._texture, (left, bottom), width, height, True))

    def close(self) -> None:
        self._texture = None
        if self._image is not None:
            try:
                self._images.remove(self._image)
            except ReferenceError:
                pass  # Blender already removed the owned image.
            self._image = None


def cursor_over_header(event: object) -> bool:
    context = require_bpy_module().context
    x, y = getattr(event, "mouse_x", None), getattr(event, "mouse_y", None)
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return False
    return any(
        region.type == "HEADER" and region.x <= x < region.x + region.width and region.y <= y < region.y + region.height
        for area in context.screen.areas
        for region in area.regions
    )


def draw_feedback(feedback: WebDragFeedback, x: float, y: float, window_pointer: int) -> None:
    gpu = load_gpu_module()
    if gpu is None:
        raise RuntimeError("Blender GPU is unavailable for placement feedback.")
    blf = import_module("blf")
    scale = current_web_window_display_scale(window_pointer=window_pointer)
    color = (0.35, 1.0, 0.65, 1.0) if feedback.allowed else (1.0, 0.4, 0.3, 1.0)
    blf.size(0, max(11, int(13 * scale)))
    blf.color(0, *color)
    blf.position(0, x + 18 * scale, y + 20 * scale, 0)
    blf.draw(0, feedback.label)
    positions: list[tuple[float, float]] = []
    if feedback.marker is not None:
        mx, my = feedback.marker
        radius = 7 * scale
        positions.extend(((mx - radius, my), (mx + radius, my), (mx, my - radius), (mx, my + radius)))
    if feedback.bounds is not None:
        left, bottom, right, top = feedback.bounds
        positions.extend(
            (
                (left, bottom),
                (right, bottom),
                (right, bottom),
                (right, top),
                (right, top),
                (left, top),
                (left, top),
                (left, bottom),
            )
        )
    if positions:
        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        batch = import_module("gpu_extras.batch").batch_for_shader(shader, "LINES", {"pos": positions})
        shader.bind()
        shader.uniform_float("color", color)
        run_with_alpha_blend(lambda: batch.draw(shader))
