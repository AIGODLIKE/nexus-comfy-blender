"""Per-session Web draw diagnostics owned by the runtime."""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field

from ....contracts.errors import WebSessionErrorCode
from ....contracts.session import WebDrawDiagnosticsSnapshot, WebFrameDrawResult, WebSessionDrawDiagnostics
from ....contracts.thread_affinity import assert_main_thread
from ....native.bridge_contract import RouteAReceiveStatus, RouteAStatus, WindowsImportStatus

_DEFAULT_MAX_INTERVALS = 240
_STALE_AFTER_SECONDS = 2.0
# clamp to a ceiling so timestamp jitter on a near-idle session can't spike the
# reported fps to something absurd.
_MAX_DIAGNOSTIC_FPS = 144.0

ROUTE_A_STATUS_CODE_CATEGORY: dict[RouteAStatus, WebSessionErrorCode] = {
    RouteAStatus.STALE_BRIDGE_SYMBOLS: WebSessionErrorCode.STALE_BRIDGE_SYMBOLS,
    RouteAStatus.NO_GPU_CONTEXT: WebSessionErrorCode.NO_GPU_CONTEXT,
    RouteAStatus.NO_FRAMEBUFFER: WebSessionErrorCode.NO_FRAMEBUFFER,
    RouteAStatus.INVALID_DRAW_RECT: WebSessionErrorCode.INVALID_DRAW_RECT,
    RouteAStatus.FIRST_FRAME_PENDING: WebSessionErrorCode.FIRST_FRAME_PENDING,
    RouteAStatus.DRAW_RESOURCE_SETUP_FAILED: WebSessionErrorCode.GPU_DRAW_FAILED,
    RouteAStatus.SLOT_INDEX_INVALID: WebSessionErrorCode.SLOT_INDEX_INVALID,
}
ROUTE_A_RECEIVE_STATUS_CODE_CATEGORY: dict[RouteAReceiveStatus, WebSessionErrorCode] = {
    RouteAReceiveStatus.UNAVAILABLE: WebSessionErrorCode.FRAME_RECEIVE_UNAVAILABLE,
    RouteAReceiveStatus.FIRST_FRAME_PENDING: WebSessionErrorCode.FIRST_FRAME_PENDING,
    RouteAReceiveStatus.MACH_RECEIVE_FAILED: WebSessionErrorCode.FRAME_RECEIVE_FAILED,
    RouteAReceiveStatus.INVALID_MESSAGE: WebSessionErrorCode.FRAME_RECEIVE_INVALID,
    RouteAReceiveStatus.SURFACE_LOOKUP_FAILED: WebSessionErrorCode.FRAME_SURFACE_UNAVAILABLE,
    RouteAReceiveStatus.GPU_IMPORT_FAILED: WebSessionErrorCode.GPU_IMPORT_FAILED,
}
_STATUS_CODE_CATEGORY: dict[int, WebSessionErrorCode] = {
    int(status): category for status, category in ROUTE_A_STATUS_CODE_CATEGORY.items()
}
_RECEIVE_STATUS_CODE_CATEGORY: dict[int, WebSessionErrorCode] = {
    int(status): category for status, category in ROUTE_A_RECEIVE_STATUS_CODE_CATEGORY.items()
}
_MESSAGE_CATEGORY_MARKERS: tuple[tuple[str, WebSessionErrorCode], ...] = (
    ("waiting_for_first", WebSessionErrorCode.FIRST_FRAME_PENDING),
    ("frame descriptor unavailable", WebSessionErrorCode.FRAME_FILE_UNAVAILABLE),
    ("frame unavailable", WebSessionErrorCode.FRAME_FILE_UNAVAILABLE),
    ("vulkan texture format unsupported", WebSessionErrorCode.TEXTURE_FORMAT_UNSUPPORTED),
    ("gpu copy into blender texture failed", WebSessionErrorCode.GPU_COPY_FAILED),
)
_STALE_BRIDGE_SYMBOL_MARKERS = (
    "symbol config",
    "blender symbols",
    "internal gpu symbols unavailable",
    "symbol entry",
    "pdb",
    "target set",
    "required set hash",
)


def classify_draw_failure_code(result: WebFrameDrawResult) -> WebSessionErrorCode | None:
    """Return the authoritative session error code for one native draw failure."""

    if result.ok:
        return None
    message = result.message.lower()
    receive_category = _RECEIVE_STATUS_CODE_CATEGORY.get(result.receive_status)
    if receive_category is not None:
        return receive_category
    if result.status == int(WindowsImportStatus.GPU_COPY_PENDING):
        return WebSessionErrorCode.FIRST_FRAME_PENDING
    # Windows uses the shared unsupported code (2) for a missing startup frame.
    # That collides with macOS' status=2 stale-symbol code, so keep this narrow.
    if result.status == int(RouteAStatus.STALE_BRIDGE_SYMBOLS) and _is_windows_frame_descriptor_unavailable(message):
        return WebSessionErrorCode.FRAME_FILE_UNAVAILABLE
    code_category = _STATUS_CODE_CATEGORY.get(result.status)
    if code_category is not None:
        return code_category
    receive_category = _RECEIVE_STATUS_CODE_CATEGORY.get(result.status)
    if receive_category is not None:
        return receive_category
    return _message_failure_code(result, message)


def _message_failure_code(result: WebFrameDrawResult, message: str) -> WebSessionErrorCode:
    for marker, category in _MESSAGE_CATEGORY_MARKERS:
        if marker in message:
            return category
    if _has_stale_bridge_symbol_marker(message):
        return WebSessionErrorCode.STALE_BRIDGE_SYMBOLS
    if result.import_status != 0 or "vkallocatememory" in message or "import" in message:
        return WebSessionErrorCode.GPU_IMPORT_FAILED
    return WebSessionErrorCode.UNKNOWN_DRAW_FAILURE


def _has_stale_bridge_symbol_marker(message: str) -> bool:
    return any(marker in message for marker in _STALE_BRIDGE_SYMBOL_MARKERS)


def classify_draw_failure(result: WebFrameDrawResult) -> str | None:
    """Return a stable string category for one native draw failure."""

    code = classify_draw_failure_code(result)
    return None if code is None else str(code)


def _is_windows_frame_descriptor_unavailable(message: str) -> bool:
    return "windows gl frame descriptor unavailable" in message or "windows cef frame descriptor unavailable" in message


def _percentile(values: tuple[float, ...], p: float) -> float | None:
    if not values:
        return None
    if p <= 0.0:
        return min(values)
    if p >= 100.0:
        return max(values)
    sorted_values = sorted(values)
    rank = int(math.ceil((p / 100.0) * len(sorted_values))) - 1
    rank = max(0, min(rank, len(sorted_values) - 1))
    return float(sorted_values[rank])


def _valid_refresh_hz(value: float | None) -> float | None:
    if value is None or value <= 0.0:
        return None
    return float(value)


def _current_fps(intervals_ms: tuple[float, ...], *, display_refresh_hz: float | None) -> float | None:
    if not intervals_ms:
        return None
    latest_interval_ms = intervals_ms[-1]
    if latest_interval_ms <= 0.0:
        return None
    fps = 1000.0 / latest_interval_ms
    refresh_hz = _valid_refresh_hz(display_refresh_hz)
    if refresh_hz is None:
        return min(fps, _MAX_DIAGNOSTIC_FPS)
    return min(fps, refresh_hz, _MAX_DIAGNOSTIC_FPS)


def _new_meter_dict() -> dict[str, _SessionDrawMeter]:
    return {}


@dataclass(slots=True)
class _SessionDrawMeter:
    session_id: str
    intervals_ms: deque[float]
    fresh_intervals_ms: deque[float]
    frame_count: int = 0
    fresh_frame_count: int = 0
    failure_count: int = 0
    last_frame_at: float | None = None
    last_fresh_frame_at: float | None = None
    last_surface_size: tuple[int, int] | None = None
    last_texture_size: tuple[int, int] | None = None
    last_draw_rect: tuple[int, int, int, int] | None = None
    last_viewport: tuple[int, int, int, int] | None = None
    display_refresh_hz: float | None = None
    cef_target_fps: int | None = None
    sequence_gap_count: int = 0
    coalesced_frame_count: int = 0
    last_frame_sequence: int | None = None
    last_paint_count: int | None = None
    last_queue_depth_at_start: int = 0
    last_received_frame_count: int = 0
    last_failure_status: int | None = None
    last_failure_receive_status: int | None = None
    last_failure_import_status: int | None = None
    last_failure_draw_status: int | None = None
    last_failure_category: str | None = None
    last_failure_message: str | None = None

    def _clear_last_failure(self) -> None:
        self.last_failure_status = None
        self.last_failure_receive_status = None
        self.last_failure_import_status = None
        self.last_failure_draw_status = None
        self.last_failure_category = None
        self.last_failure_message = None

    def record_success(
        self,
        result: WebFrameDrawResult,
        *,
        now: float,
        display_refresh_hz: float | None,
        cef_target_fps: int | None,
    ) -> None:
        if self.last_frame_at is not None and now >= self.last_frame_at:
            self.intervals_ms.append((now - self.last_frame_at) * 1000.0)
        self.last_frame_at = now
        self.frame_count += 1
        if result.fresh_frame:
            if self.last_fresh_frame_at is not None and now >= self.last_fresh_frame_at:
                self.fresh_intervals_ms.append((now - self.last_fresh_frame_at) * 1000.0)
            self.last_fresh_frame_at = now
            self.fresh_frame_count += 1
            if self.last_frame_sequence is not None:
                sequence_delta = (result.frame_sequence - self.last_frame_sequence) & 0xFFFFFFFF
                if sequence_delta > 1:
                    self.sequence_gap_count += sequence_delta - 1
            self.last_frame_sequence = result.frame_sequence
            self.last_paint_count = result.paint_count
        self.coalesced_frame_count += max(0, result.received_frame_count - 1)
        self.last_queue_depth_at_start = result.queue_depth_at_start
        self.last_received_frame_count = result.received_frame_count
        self.last_surface_size = (result.surface_width, result.surface_height)
        self.last_texture_size = result.texture_size
        self.last_draw_rect = result.draw_rect
        self.last_viewport = result.viewport
        self._clear_last_failure()
        refresh_hz = _valid_refresh_hz(display_refresh_hz)
        if refresh_hz is not None:
            self.display_refresh_hz = refresh_hz
        if cef_target_fps is not None:
            self.cef_target_fps = cef_target_fps

    def record_failure(self, result: WebFrameDrawResult) -> None:
        self.failure_count += 1
        self.last_failure_status = result.status
        self.last_failure_receive_status = result.receive_status
        self.last_failure_import_status = result.import_status
        self.last_failure_draw_status = result.draw_status
        self.last_failure_category = classify_draw_failure(result)
        self.last_failure_message = result.message

    def snapshot(self, *, now: float) -> WebSessionDrawDiagnostics:
        intervals = tuple(value for value in self.intervals_ms if value >= 0.0)
        stale = self.last_frame_at is None or (now - self.last_frame_at) >= _STALE_AFTER_SECONDS
        fps = None if stale else _current_fps(intervals, display_refresh_hz=self.display_refresh_hz)
        fresh_intervals = tuple(value for value in self.fresh_intervals_ms if value >= 0.0)
        fresh_stale = self.last_fresh_frame_at is None or (now - self.last_fresh_frame_at) >= _STALE_AFTER_SECONDS
        fresh_frame_fps = (
            None
            if fresh_stale
            else _current_fps(
                fresh_intervals,
                display_refresh_hz=None if self.cef_target_fps is None else float(self.cef_target_fps),
            )
        )
        return WebSessionDrawDiagnostics(
            session_id=self.session_id,
            fps=fps,
            frame_count=self.frame_count,
            failure_count=self.failure_count,
            p95_frame_interval_ms=_percentile(intervals, 95.0),
            max_frame_interval_ms=max(intervals) if intervals else None,
            display_refresh_hz=self.display_refresh_hz,
            last_surface_size=self.last_surface_size,
            last_texture_size=self.last_texture_size,
            last_draw_rect=self.last_draw_rect,
            last_viewport=self.last_viewport,
            last_frame_at=self.last_frame_at,
            last_failure_status=self.last_failure_status,
            last_failure_receive_status=self.last_failure_receive_status,
            last_failure_import_status=self.last_failure_import_status,
            last_failure_draw_status=self.last_failure_draw_status,
            last_failure_category=self.last_failure_category,
            last_failure_message=self.last_failure_message,
            stale=stale,
            fresh_frame_fps=fresh_frame_fps,
            fresh_frame_count=self.fresh_frame_count,
            fresh_p95_frame_interval_ms=_percentile(fresh_intervals, 95.0),
            fresh_max_frame_interval_ms=max(fresh_intervals) if fresh_intervals else None,
            last_fresh_frame_at=self.last_fresh_frame_at,
            cef_target_fps=self.cef_target_fps,
            sequence_gap_count=self.sequence_gap_count,
            coalesced_frame_count=self.coalesced_frame_count,
            last_frame_sequence=self.last_frame_sequence,
            last_paint_count=self.last_paint_count,
            last_queue_depth_at_start=self.last_queue_depth_at_start,
            last_received_frame_count=self.last_received_frame_count,
        )


@dataclass(slots=True)
class WebDrawDiagnosticsStore:
    """Mutable Web draw diagnostics store scoped to one runtime."""

    _max_intervals: int = _DEFAULT_MAX_INTERVALS
    _meters: dict[str, _SessionDrawMeter] = field(default_factory=_new_meter_dict)
    _latest_session_id: str | None = None

    def record_session_draw_result(
        self,
        session_id: str,
        result: WebFrameDrawResult,
        *,
        now: float | None = None,
        display_refresh_hz: float | None = None,
        cef_target_fps: int | None = None,
    ) -> None:
        assert_main_thread("WebDrawDiagnosticsStore", "record_session_draw_result")
        meter = self._meters.get(session_id)
        if meter is None:
            meter = _SessionDrawMeter(
                session_id=session_id,
                intervals_ms=deque(maxlen=self._max_intervals),
                fresh_intervals_ms=deque(maxlen=self._max_intervals),
            )
            self._meters[session_id] = meter
        if result.ok:
            now_value = time.monotonic() if now is None else float(now)
            meter.record_success(
                result,
                now=now_value,
                display_refresh_hz=display_refresh_hz,
                cef_target_fps=cef_target_fps,
            )
            self._latest_session_id = session_id
        else:
            meter.record_failure(result)

    def snapshot(self, *, now: float | None = None) -> WebDrawDiagnosticsSnapshot:
        assert_main_thread("WebDrawDiagnosticsStore", "snapshot")
        now_value = time.monotonic() if now is None else float(now)
        sessions = tuple(meter.snapshot(now=now_value) for meter in self._meters.values())
        return WebDrawDiagnosticsSnapshot(
            sessions=sessions,
            latest_session_id=self._latest_session_id,
        )

    def reset(self, session_id: str | None = None) -> None:
        assert_main_thread("WebDrawDiagnosticsStore", "reset")
        if session_id is None:
            self._meters.clear()
            self._latest_session_id = None
            return
        self._meters.pop(session_id, None)
        if self._latest_session_id == session_id:
            self._latest_session_id = None


__all__ = [
    "ROUTE_A_RECEIVE_STATUS_CODE_CATEGORY",
    "ROUTE_A_STATUS_CODE_CATEGORY",
    "WebDrawDiagnosticsStore",
    "classify_draw_failure",
    "classify_draw_failure_code",
]
