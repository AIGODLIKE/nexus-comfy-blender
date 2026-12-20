"""Declarations for a plugin-owned image drag inside one Blender window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal


@dataclass(frozen=True, slots=True)
class WebDragPreview:
    """An image copied at start; size and offset use CSS pixels."""

    path: Path | str
    size: tuple[float, float] = (180.0, 180.0)
    opacity: float = 0.65
    offset: tuple[float, float] = (18.0, -18.0)


@dataclass(frozen=True, slots=True)
class WebDragTarget:
    """An instantaneous area hit; native pointers must not be persisted."""

    window_pointer: int
    area_pointer: int
    area_type: str
    x: float
    y: float
    over_web: bool = False
    window_key: str | None = None
    web_x: float | None = None
    web_y: float | None = None
    region_pointer: int | None = field(default=None, metadata={"omit_if_none": True})


@dataclass(frozen=True, slots=True)
class WebDragState:
    """Drag progress only; accepting a target and copying data belong to the plugin."""

    drag_id: str
    phase: Literal["dragging", "dropped", "cancelled"]
    target: WebDragTarget | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class WebDragFeedback:
    """Synchronous target validation and region-pixel placement hints."""

    allowed: bool
    label: str = ""
    marker: tuple[float, float] | None = None
    bounds: tuple[float, float, float, float] | None = None


WebDragValidator = Callable[[WebDragTarget | None], WebDragFeedback]
