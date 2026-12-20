"""Session, slot, and draw-diagnostics contracts for Web."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from .errors import WebSessionErrorCode
from .window import WebBackingPixelSize, WebInteractionPolicy, WebViewportSize, WebWindowRect

if TYPE_CHECKING:
    from .interaction import WebDocumentMetrics, WebDragSnapshot, WebHitSnapshot, WebTextFocusSnapshot
    from .source import WebSourceInfo


class WebSessionStatus(StrEnum):
    """Machine-readable Web session lifecycle state."""

    NEW = "new"
    # availability check before we even start the helper -- not a CEF-side check
    CHECKING = "checking"
    STARTING_HELPER = "starting_helper"
    STARTING_SLOT = "starting_slot"
    # create request sent to the helper, waiting for its ack -- not DOM-ready
    WAITING_CREATE_ACK = "waiting_create_ack"
    # helper acked the session but no pixels yet; last hop before RUNNING
    WAITING_FIRST_FRAME = "waiting_first_frame"
    RUNNING = "running"
    # still alive (helper still running) but the draw loop is paused -- no frames, no input
    HIDDEN = "hidden"
    CLOSING = "closing"
    CLOSED = "closed"
    ERROR = "error"


# Internal, deliberately not exported via __all__: shared single-source status
# sets so host/runtime modules stop re-declaring the same frozensets. They live
# next to WebSessionStatus because that is the only layer both host and runtime
# already depend on.
#
# A session whose input/draw routing should be treated as inactive: it is either
# tearing down, gone, faulted, or intentionally paused.
_INACTIVE_SESSION_STATUSES: frozenset[WebSessionStatus] = frozenset(
    {
        WebSessionStatus.CLOSING,
        WebSessionStatus.CLOSED,
        WebSessionStatus.ERROR,
        WebSessionStatus.HIDDEN,
    }
)
# A session that has reached a terminal lifecycle state and will not run again.
_TERMINAL_SESSION_STATUSES: frozenset[WebSessionStatus] = frozenset(
    {
        WebSessionStatus.CLOSED,
        WebSessionStatus.ERROR,
    }
)


class WebSlotStatus(StrEnum):
    """Machine-readable bridge slot reservation state."""

    EMPTY = "empty"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAULTED = "faulted"


@dataclass(frozen=True, slots=True)
class WebSessionRequest:
    """Inputs needed to create a Web session.

    ``window_key`` is the plugin-local key passed to
    the Web window host; it is independent of the host-side
    ``session_id`` / ``surface_id`` / ``document_id`` so that the same
    window can keep its identity across reloads, while the session and
    document identities rotate.
    """

    plugin_id: str
    client_key: str
    source: WebSourceInfo
    browser_state_key: str | None = None
    window_key: str | None = None
    rect: WebWindowRect = WebWindowRect(x=0, y=0, width=16, height=16)
    css_viewport_size: WebViewportSize = WebViewportSize(width=16, height=16)
    pixel_size: WebBackingPixelSize = WebBackingPixelSize(width=16, height=16)
    scale_factor: float = 1.0
    interaction: WebInteractionPolicy = WebInteractionPolicy()
    debug_name: str | None = None
    display_refresh_hz: float | None = None
    cef_target_fps: int = 120


@dataclass(frozen=True, slots=True)
class WebSlotInfo:
    """A reserved bridge slot and its current state."""

    # 0-based fixed index into the bridge slot table, not a dynamic id; None means
    # this session holds no slot (e.g. it failed before reserving one).
    slot_id: int | None
    status: WebSlotStatus
    message: str


@dataclass(frozen=True, slots=True)
class WebSessionInfo:
    """Internal Web session diagnostics, not the ordinary plugin facade."""

    session_id: str
    plugin_id: str
    client_key: str
    helper_key: str
    browser_state_key: str
    surface_id: str
    source: WebSourceInfo
    status: WebSessionStatus
    slot: WebSlotInfo
    rect: WebWindowRect
    css_viewport_size: WebViewportSize
    pixel_size: WebBackingPixelSize
    scale_factor: float
    browser_id: int | None
    document_id: str | None
    current_url: str | None
    title: str | None
    can_go_back: bool
    can_go_forward: bool
    loading: bool
    hidden: bool
    debug_name: str | None
    created_at_monotonic: float
    updated_at_monotonic: float
    error_code: WebSessionErrorCode | None
    message: str
    window_key: str | None = None
    interaction: WebInteractionPolicy = WebInteractionPolicy()
    document_metrics: WebDocumentMetrics | None = None
    hit_snapshot: WebHitSnapshot | None = None
    drag_snapshot: WebDragSnapshot | None = None
    text_focus: WebTextFocusSnapshot | None = None
    connection_epoch: int = 1
    popup_rect: WebWindowRect | None = None
    display_refresh_hz: float | None = None
    cef_target_fps: int = 120


@dataclass(frozen=True, slots=True)
class WebSessionSummary:
    """Process-wide session and slot occupancy diagnostics."""

    sessions: tuple[WebSessionInfo, ...]
    max_slots: int
    active_count: int
    occupied_slots: int
    message: str


@dataclass(frozen=True, slots=True)
class WebSessionDrawDiagnostics:
    """Per-session Web native draw diagnostics."""

    session_id: str
    fps: float | None
    frame_count: int
    failure_count: int
    p95_frame_interval_ms: float | None
    max_frame_interval_ms: float | None
    display_refresh_hz: float | None
    last_surface_size: tuple[int, int] | None
    last_texture_size: tuple[int, int] | None
    last_draw_rect: tuple[int, int, int, int] | None
    last_viewport: tuple[int, int, int, int] | None
    last_frame_at: float | None
    stale: bool
    last_failure_status: int | None = None
    last_failure_receive_status: int | None = None
    last_failure_import_status: int | None = None
    last_failure_draw_status: int | None = None
    last_failure_category: str | None = None
    last_failure_message: str | None = None
    fresh_frame_fps: float | None = None
    fresh_frame_count: int = 0
    fresh_p95_frame_interval_ms: float | None = None
    fresh_max_frame_interval_ms: float | None = None
    last_fresh_frame_at: float | None = None
    cef_target_fps: int | None = None
    sequence_gap_count: int = 0
    coalesced_frame_count: int = 0
    last_frame_sequence: int | None = None
    last_paint_count: int | None = None
    last_queue_depth_at_start: int = 0
    last_received_frame_count: int = 0


@dataclass(frozen=True, slots=True)
class WebDrawDiagnosticsSnapshot:
    """Process-wide Web draw diagnostics snapshot."""

    sessions: tuple[WebSessionDrawDiagnostics, ...]
    latest_session_id: str | None


@dataclass(frozen=True, slots=True)
class WebFrameDrawResult:
    """Frame receive/import/draw diagnostics for one visible-session draw call."""

    ok: bool
    status: int
    receive_status: int
    import_status: int
    draw_status: int
    native_surface_id: int
    surface_width: int
    surface_height: int
    texture_ptr: int
    metal_texture_ptr: int
    viewport: tuple[int, int, int, int]
    message: str
    bytes_per_row: int = 0
    pixel_format: int = 0
    old_scissor: tuple[int, int, int, int] = (0, 0, 0, 0)
    draw_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    texture_size: tuple[int, int] = (0, 0)
    fresh_frame: bool = False
    frame_sequence: int = 0
    paint_count: int = 0
    queue_depth_at_start: int = 0
    received_frame_count: int = 0
