"""Blender pointer-event facts and host sampling policy."""

from __future__ import annotations

import math
from dataclasses import dataclass
from time import monotonic
from typing import Protocol

from ....runtime.input.protocol import (
    WEB_POINTER_BUTTON_LEFT,
    WEB_POINTER_BUTTON_MIDDLE,
    WEB_POINTER_BUTTON_NONE,
    WEB_POINTER_BUTTON_RIGHT,
    WEB_POINTER_MODIFIER_ALT,
    WEB_POINTER_MODIFIER_CTRL,
    WEB_POINTER_MODIFIER_META,
    WEB_POINTER_MODIFIER_NONE,
    WEB_POINTER_MODIFIER_SHIFT,
)
from ...window.registry import WebHostAreaKey
from .coalescing import pending_web_pointer_move
from .types import (
    PointerDragPhase,
    PointerSequenceOwnerKind,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerState,
)

POINTER_MOVE_TYPES = frozenset({"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"})
POINTER_BUTTON_TYPES = frozenset({"LEFTMOUSE", "RIGHTMOUSE", "MIDDLEMOUSE"})
WHEEL_TYPES = frozenset({"WHEELUPMOUSE", "WHEELDOWNMOUSE", "TRACKPADPAN"})
DEFAULT_DOUBLE_CLICK_SETTINGS = (350.0, 3.0)


@dataclass(frozen=True, slots=True)
class WebHostEventAreaPoint:
    """One Blender event point resolved to a bindable editor Area."""

    area_key: WebHostAreaKey | None
    x: float
    y: float
    over_blocking_panel: bool = False
    previous_area_key: WebHostAreaKey | None = None
    previous_over_blocking_panel: bool = False
    window_x: float | None = None
    window_y: float | None = None
    region_pointer: int | None = None


class PointerAreaSamplingBackend(Protocol):
    def current_cursor_area_point(self, context: object) -> WebHostEventAreaPoint | None: ...


def captured_release_area_point(
    context: object,
    backend: PointerAreaSamplingBackend,
    area_point: WebHostEventAreaPoint | None,
    event_kind: WebHostPointerEventKind,
    state: WebHostPointerState,
) -> WebHostEventAreaPoint | None:
    owner = state.active_owner
    if (
        event_kind != WebHostPointerEventKind.UP
        or owner is None
        or owner.kind
        not in {
            PointerSequenceOwnerKind.WEB,
            PointerSequenceOwnerKind.WINDOW_DRAG,
            PointerSequenceOwnerKind.WINDOW_RESIZE,
        }
    ):
        return area_point
    sampled = backend.current_cursor_area_point(context)
    if sampled is not None:
        return sampled
    pending = pending_web_pointer_move(state)
    if pending is not None:
        # Keep window coordinates until the release is projected into its owner's Area.
        return WebHostEventAreaPoint(
            area_key=None,
            x=pending.window_x,
            y=pending.window_y,
            window_x=pending.window_x,
            window_y=pending.window_y,
        )
    return remembered_pointer_area_point(state) or area_point


def fallback_pointer_area_point(
    event: object,
    *,
    event_kind: WebHostPointerEventKind,
    state: WebHostPointerState,
) -> WebHostEventAreaPoint | None:
    region_x = numeric_event_attr(event, "mouse_region_x")
    region_y = numeric_event_attr(event, "mouse_region_y")
    if region_x is not None and region_y is not None:
        return WebHostEventAreaPoint(
            area_key=None,
            x=region_x,
            y=region_y,
            window_x=numeric_event_attr(event, "mouse_x"),
            window_y=numeric_event_attr(event, "mouse_y"),
        )
    if event_kind != WebHostPointerEventKind.UP or state.active_owner is None:
        return None
    return remembered_pointer_area_point(state)


def remembered_pointer_area_point(state: WebHostPointerState) -> WebHostEventAreaPoint | None:
    if state.last_area_key is None and (state.last_window_x is None or state.last_window_y is None):
        return None
    return WebHostEventAreaPoint(
        area_key=state.last_area_key,
        x=state.last_x,
        y=state.last_y,
        window_x=state.last_window_x,
        window_y=state.last_window_y,
    )


def blender_pointer_event(
    context: object,
    event: object,
    *,
    event_kind: WebHostPointerEventKind,
    event_type: str,
    event_value: str,
    point: WebHostEventAreaPoint,
    owner_point: tuple[float, float] | None,
) -> WebHostPointerEvent:
    delta_x, delta_y = wheel_delta(event_type, event)
    double_click_time_ms, double_click_distance = (
        double_click_settings(context)
        if event_kind in {WebHostPointerEventKind.DOWN, WebHostPointerEventKind.UP}
        else DEFAULT_DOUBLE_CLICK_SETTINGS
    )
    return WebHostPointerEvent(
        kind=event_kind,
        area_key=point.area_key,
        x=point.x,
        y=point.y,
        button=pointer_button(event_type),
        modifiers=pointer_modifiers(event),
        delta_x=delta_x,
        delta_y=delta_y,
        click_count=click_count(event_value),
        over_blocking_panel=point.over_blocking_panel,
        window_x=point.window_x,
        window_y=point.window_y,
        owner_x=None if owner_point is None else owner_point[0],
        owner_y=None if owner_point is None else owner_point[1],
        event_time_ms=monotonic() * 1000.0 if event_kind == WebHostPointerEventKind.DOWN else None,
        double_click_time_ms=double_click_time_ms,
        double_click_distance=double_click_distance,
    )


def pointer_kind(event_type: str, event_value: str) -> WebHostPointerEventKind | None:
    if event_type in POINTER_MOVE_TYPES:
        return WebHostPointerEventKind.MOVE
    if event_type in WHEEL_TYPES:
        return WebHostPointerEventKind.WHEEL
    if event_type in POINTER_BUTTON_TYPES and event_value in {"PRESS", "DOUBLE_CLICK"}:
        return WebHostPointerEventKind.DOWN
    if event_type in POINTER_BUTTON_TYPES and event_value == "RELEASE":
        return WebHostPointerEventKind.UP
    return None


def pointer_button(event_type: str) -> int:
    if event_type == "LEFTMOUSE":
        return WEB_POINTER_BUTTON_LEFT
    if event_type == "RIGHTMOUSE":
        return WEB_POINTER_BUTTON_RIGHT
    if event_type == "MIDDLEMOUSE":
        return WEB_POINTER_BUTTON_MIDDLE
    return WEB_POINTER_BUTTON_NONE


def pointer_modifiers(event: object) -> int:
    modifiers = WEB_POINTER_MODIFIER_NONE
    if bool(getattr(event, "shift", False)):
        modifiers |= WEB_POINTER_MODIFIER_SHIFT
    if bool(getattr(event, "ctrl", False)):
        modifiers |= WEB_POINTER_MODIFIER_CTRL
    if bool(getattr(event, "alt", False)):
        modifiers |= WEB_POINTER_MODIFIER_ALT
    if bool(getattr(event, "oskey", False)):
        modifiers |= WEB_POINTER_MODIFIER_META
    return modifiers


def wheel_delta(event_type: str, event: object) -> tuple[int, int]:
    if event_type == "WHEELUPMOUSE":
        return (0, 120)
    if event_type == "WHEELDOWNMOUSE":
        return (0, -120)
    previous_x = numeric_event_attr(event, "mouse_prev_x")
    previous_y = numeric_event_attr(event, "mouse_prev_y")
    current_x = numeric_event_attr(event, "mouse_x")
    current_y = numeric_event_attr(event, "mouse_y")
    if previous_x is None or previous_y is None or current_x is None or current_y is None:
        return (0, 0)
    return (int(round(current_x - previous_x)), int(round(current_y - previous_y)))


def click_count(event_value: str) -> int:
    """Return Blender's explicit count when the modal boundary preserves it."""

    return 2 if event_value == "DOUBLE_CLICK" else 1


def double_click_settings(context: object) -> tuple[float, float]:
    """Read Blender's own mouse double-click time and movement threshold."""

    preferences = getattr(context, "preferences", None)
    inputs = getattr(preferences, "inputs", None)
    system = getattr(preferences, "system", None)
    default_time_ms, default_distance = DEFAULT_DOUBLE_CLICK_SETTINGS
    time_ms = _positive_numeric_attr(inputs, "mouse_double_click_time", default_time_ms)
    distance = _positive_numeric_attr(inputs, "drag_threshold_mouse", default_distance)
    distance *= _positive_numeric_attr(system, "ui_scale", 1.0)
    return (time_ms, distance)


def _positive_numeric_attr(value: object, name: str, fallback: float) -> float:
    raw = getattr(value, name, None)
    if isinstance(raw, int | float) and not isinstance(raw, bool) and raw > 0:
        return float(raw)
    return fallback


def numeric_event_attr(event: object, name: str) -> float | None:
    value = getattr(event, name, None)
    if isinstance(value, int | float) and not isinstance(value, bool):
        normalized = float(value)
        if math.isfinite(normalized):
            return normalized
    return None


def pointer_sampling_active(state: WebHostPointerState) -> bool:
    owner = state.active_owner
    if owner is None:
        return False
    if owner.kind == PointerSequenceOwnerKind.WEB:
        return state.web_buttons != WEB_POINTER_BUTTON_NONE
    return owner.kind in {
        PointerSequenceOwnerKind.WINDOW_DRAG,
        PointerSequenceOwnerKind.WINDOW_RESIZE,
    } and state.drag_phase in {
        PointerDragPhase.ARMED,
        PointerDragPhase.DRAGGING,
    }


def track_blender_ui_exit(
    *,
    event_type: str,
    point: WebHostEventAreaPoint,
    state: WebHostPointerState,
    web_handled: bool,
) -> bool:
    """Carry a coalesced Blender-UI exit to the next ordinary mouse move."""

    if event_type not in POINTER_MOVE_TYPES:
        return False
    if not web_handled:
        state.pending_blender_ui_exit_area_key = None
        return False
    if state.active_owner is not None or state.physical_buttons != WEB_POINTER_BUTTON_NONE:
        # A click may start capture before Blender receives the final ordinary
        # move. Preserve an already pending exit until that sequence ends.
        return False

    crossed_from_blender_ui = (
        not point.over_blocking_panel
        and point.area_key is not None
        and point.area_key == point.previous_area_key
        and point.previous_over_blocking_panel
    )
    if crossed_from_blender_ui:
        state.pending_blender_ui_exit_area_key = point.area_key

    pending_area_key = state.pending_blender_ui_exit_area_key
    if pending_area_key is None:
        return False
    if point.area_key != pending_area_key or point.over_blocking_panel:
        state.pending_blender_ui_exit_area_key = None
        return False
    if event_type != "MOUSEMOVE":
        return False

    state.pending_blender_ui_exit_area_key = None
    return True


def same_pointer_sample(state: WebHostPointerState, area_point: WebHostEventAreaPoint) -> bool:
    return (
        area_point.area_key == state.last_area_key
        and abs(float(area_point.x) - float(state.last_x)) < 0.001
        and abs(float(area_point.y) - float(state.last_y)) < 0.001
    )


def timer_pointer_modifiers(event: object, state: WebHostPointerState) -> int:
    if any(hasattr(event, name) for name in ("shift", "ctrl", "alt", "oskey")):
        return pointer_modifiers(event)
    return state.last_modifiers


def pointer_sample_session_ids(state: WebHostPointerState) -> tuple[str, ...]:
    owner = state.active_owner
    if owner is None or owner.session_id is None:
        return ()
    if owner.kind not in {
        PointerSequenceOwnerKind.WEB,
        PointerSequenceOwnerKind.WINDOW_DRAG,
        PointerSequenceOwnerKind.WINDOW_RESIZE,
    }:
        return ()
    return (owner.session_id,)


__all__ = [
    "DEFAULT_DOUBLE_CLICK_SETTINGS",
    "PointerAreaSamplingBackend",
    "WebHostEventAreaPoint",
    "blender_pointer_event",
    "captured_release_area_point",
    "click_count",
    "double_click_settings",
    "fallback_pointer_area_point",
    "numeric_event_attr",
    "pointer_button",
    "pointer_kind",
    "pointer_modifiers",
    "pointer_sample_session_ids",
    "pointer_sampling_active",
    "remembered_pointer_area_point",
    "same_pointer_sample",
    "timer_pointer_modifiers",
    "track_blender_ui_exit",
    "wheel_delta",
]
