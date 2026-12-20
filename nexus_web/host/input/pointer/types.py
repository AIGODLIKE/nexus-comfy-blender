"""Shared types for Web host pointer routing."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from ....contracts.availability import WebHelperProcessInfo
from ....contracts.session import WebSessionInfo
from ....contracts.types import WebSurfaceScreenGeometry
from ....contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect
from ....runtime.input.protocol import (
    WEB_POINTER_BUTTON_LEFT,
    WEB_POINTER_BUTTON_MIDDLE,
    WEB_POINTER_BUTTON_NONE,
    WEB_POINTER_BUTTON_RIGHT,
    WEB_POINTER_MODIFIER_NONE,
    WebPointerInputCommand,
)
from ....runtime.input.router import WebPointerDecision
from ...window.registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry
from ...window.surface_geometry import WebHostSurfaceGeometryScheduler


class WebHostPointerEventKind(StrEnum):
    """Pointer event kinds accepted by the formal Web host."""

    BLUR = "blur"
    MOVE = "move"
    DOWN = "down"
    UP = "up"
    WHEEL = "wheel"
    LEAVE = "leave"
    CAPTURE_RELEASE = "capture_release"


class PointerSequenceOwnerKind(StrEnum):
    """Stable owner of one physical pointer-button sequence."""

    WEB = "web"
    WINDOW_DRAG = "window_drag"
    WINDOW_RESIZE = "window_resize"
    BLENDER = "blender"
    CONSUMED = "consumed"


class PointerDragPhase(StrEnum):
    """Window-drag phase derived from the owning left-button press."""

    NONE = "none"
    ARMED = "armed"
    DRAGGING = "dragging"


@dataclass(frozen=True, slots=True)
class PointerSequenceOwner:
    """Owner selected by the first button press and retained to final release."""

    kind: PointerSequenceOwnerKind
    session_id: str | None = None
    window_key: tuple[str, str] | None = None
    area_key: WebHostAreaKey | None = None


@dataclass(frozen=True, slots=True)
class PointerPressTransaction:
    """Per-button facts that must survive until matching release."""

    click_count: int
    down_x: float
    down_y: float
    down_time_ms: float | None = None
    web_down_delivered: bool = False


@dataclass(frozen=True, slots=True)
class PointerClickCandidate:
    """One completed Web click that may pair with the next press."""

    button: int
    session_id: str
    window_key: tuple[str, str]
    down_x: float
    down_y: float
    down_time_ms: float


@dataclass(frozen=True, slots=True)
class PendingWebPointerMove:
    """Latest raw move retained for the active captured Web sequence."""

    generation: int
    owner: PointerSequenceOwner
    window_x: float
    window_y: float
    modifiers: int


class WebHostPointerPort(Protocol):
    """Runtime operations needed by formal Web host pointer forwarding."""

    def dispatch_pointer_input(
        self,
        session_id: str,
        command: WebPointerInputCommand,
    ) -> WebHelperProcessInfo: ...

    def update_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
    ) -> WebSessionInfo: ...

    def resize_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
        resize_direction: tuple[int, int] = (0, 0),
    ) -> WebSessionInfo: ...

    def visible_resize_pending(self, session_id: str) -> bool: ...

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo: ...

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


@dataclass(frozen=True, slots=True)
class WebHostPointerEvent:
    """One normalized pointer event with current- and owner-Area coordinates."""

    kind: WebHostPointerEventKind
    area_key: WebHostAreaKey | None
    x: float
    y: float
    button: int = WEB_POINTER_BUTTON_NONE
    delta_x: int = 0
    delta_y: int = 0
    modifiers: int = WEB_POINTER_MODIFIER_NONE
    click_count: int = 1
    over_blocking_panel: bool = False
    window_x: float | None = None
    window_y: float | None = None
    owner_x: float | None = None
    owner_y: float | None = None
    event_time_ms: float | None = None
    double_click_time_ms: float = 350.0
    double_click_distance: float = 3.0
    delivery_barrier: bool = False
    hit_tested: bool = False
    hit: WebHostPointerHit | None = None

    @property
    def is_middle_press(self) -> bool:
        return self.kind == WebHostPointerEventKind.DOWN and self.button == WEB_POINTER_BUTTON_MIDDLE


@dataclass(frozen=True, slots=True)
class WebHostPointerHit:
    """Result of hit-testing one pointer position against Web windows."""

    record: WebWindowRecord
    session: WebSessionInfo
    local_x: float
    local_y: float
    decision: WebPointerDecision
    resize_direction: tuple[int, int] = (0, 0)


@dataclass(frozen=True, slots=True)
class WebHostPointerDispatchResult:
    """Summary of one pointer dispatch pass."""

    event_kind: WebHostPointerEventKind
    target: WebHostPointerHit | None = None
    focused_record: WebWindowRecord | None = None
    dragged_record: WebWindowRecord | None = None
    geometry_session: WebSessionInfo | None = None
    commands: tuple[WebPointerInputCommand, ...] = ()
    helper_results: tuple[WebHelperProcessInfo, ...] = ()
    passed_through: bool = False
    captured_session_id: str | None = None
    hover_session_id: str | None = None
    focused_session_id: str | None = None
    dragging_session_id: str | None = None
    failed: bool = False


def _new_active_presses() -> dict[int, PointerPressTransaction]:
    return {}


@dataclass(frozen=True, slots=True)
class WindowResizeOrigin:
    direction: tuple[int, int]
    x: float
    y: float
    rect: WebWindowRect
    viewport: WebViewportSize
    scale_factor: float
    window_offset: tuple[float, float] | None


@dataclass(slots=True)
class WebHostPointerState:
    """Process-shared pointer ownership state for formal Web windows."""

    active_owner: PointerSequenceOwner | None = None
    active_presses: dict[int, PointerPressTransaction] = field(default_factory=_new_active_presses)
    click_candidate: PointerClickCandidate | None = None
    hover_session_id: str | None = None
    hover_window_key: tuple[str, str] | None = None
    focused_session_id: str | None = None
    focused_window_key: tuple[str, str] | None = None
    ime_session_id: str | None = None
    ime_window_key: tuple[str, str] | None = None
    ime_rect_min_sequence: int | None = None
    resize_origin: WindowResizeOrigin | None = None
    drag_phase: PointerDragPhase = PointerDragPhase.NONE
    drag_origin_x: float = 0.0
    drag_origin_y: float = 0.0
    drag_origin_rect_x: float = 0.0
    drag_origin_rect_y: float = 0.0
    pending_blender_ui_exit_area_key: WebHostAreaKey | None = None
    surface_geometry_scheduler: WebHostSurfaceGeometryScheduler = field(default_factory=WebHostSurfaceGeometryScheduler)
    last_area_key: WebHostAreaKey | None = None
    last_over_blocking_panel: bool = False
    last_event_monotonic: float | None = None
    last_x: float = 0.0
    last_y: float = 0.0
    last_window_x: float | None = None
    last_window_y: float | None = None
    last_modifiers: int = WEB_POINTER_MODIFIER_NONE
    last_delivered_web_local_x: float | None = None
    last_delivered_web_local_y: float | None = None
    input_generation: int = 0
    pending_web_move: PendingWebPointerMove | None = None
    pending_web_move_redraw_requested: bool = False
    last_raw_web_move_monotonic: float = 0.0
    next_web_move_dispatch_monotonic: float = 0.0
    web_move_dispatch_interval_seconds: float = 0.0

    @property
    def physical_buttons(self) -> int:
        buttons = WEB_POINTER_BUTTON_NONE
        for button in self.active_presses:
            buttons |= button
        return _known_pointer_buttons(buttons)

    @property
    def web_buttons(self) -> int:
        buttons = WEB_POINTER_BUTTON_NONE
        for button, transaction in self.active_presses.items():
            if transaction.web_down_delivered:
                buttons |= button
        return _known_pointer_buttons(buttons)

    @property
    def captured_session_id(self) -> str | None:
        owner = self.active_owner
        if owner is None or owner.kind != PointerSequenceOwnerKind.WEB:
            return None
        return owner.session_id

    @property
    def dragging_session_id(self) -> str | None:
        owner = self.active_owner
        if (
            owner is None
            or owner.kind not in {PointerSequenceOwnerKind.WINDOW_DRAG, PointerSequenceOwnerKind.WINDOW_RESIZE}
            or self.drag_phase != PointerDragPhase.DRAGGING
        ):
            return None
        return owner.session_id

    def remember_event(self, event: WebHostPointerEvent) -> None:
        self.last_area_key = event.area_key
        self.last_over_blocking_panel = event.over_blocking_panel
        self.last_event_monotonic = time.monotonic()
        self.last_x = float(event.x)
        self.last_y = float(event.y)
        self.last_window_x = event.window_x
        self.last_window_y = event.window_y
        self.last_modifiers = int(event.modifiers)

    def remember_delivered_web_point(self, *, local_x: float, local_y: float) -> None:
        """Keep the last coordinates that the active Web target actually saw."""

        self.last_delivered_web_local_x = float(local_x)
        self.last_delivered_web_local_y = float(local_y)

    def delivered_web_point(self) -> tuple[float, float] | None:
        """Return the last delivered point, falling back to a delivered press."""

        local_x = self.last_delivered_web_local_x
        local_y = self.last_delivered_web_local_y
        if local_x is not None and local_y is not None:
            return (local_x, local_y)
        for transaction in self.active_presses.values():
            if transaction.web_down_delivered:
                return (transaction.down_x, transaction.down_y)
        return None


def _known_pointer_buttons(buttons: int) -> int:
    return int(buttons) & (WEB_POINTER_BUTTON_LEFT | WEB_POINTER_BUTTON_RIGHT | WEB_POINTER_BUTTON_MIDDLE)


@dataclass(frozen=True, slots=True)
class PointerDispatchContext:
    """Dependencies threaded through one pointer dispatch pass."""

    registry: WebWindowRegistry
    runtime: WebHostPointerPort
    state: WebHostPointerState


@dataclass(frozen=True, slots=True)
class CommandDispatch:
    result: WebHelperProcessInfo
    failed: bool


@dataclass(frozen=True, slots=True)
class LeaveDispatch:
    commands: tuple[WebPointerInputCommand, ...]
    helper_results: tuple[WebHelperProcessInfo, ...]
    failed: bool


@dataclass(frozen=True, slots=True)
class GeometryUpdate:
    session: WebSessionInfo | None
    failed: bool


__all__ = [
    "PendingWebPointerMove",
    "PointerDragPhase",
    "PointerPressTransaction",
    "PointerSequenceOwner",
    "PointerSequenceOwnerKind",
    "WebHostPointerDispatchResult",
    "WebHostPointerEvent",
    "WebHostPointerEventKind",
    "WebHostPointerHit",
    "WebHostPointerPort",
    "WebHostPointerState",
]
