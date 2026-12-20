"""Web IME candidate-rectangle readback and projection."""

from __future__ import annotations

from dataclasses import dataclass

from ....contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ....contracts.errors import WebSessionError, ignore_exception
from ....contracts.session import WebSessionInfo
from ....runtime.geometry import clamp
from ....runtime.input.ime.commands import WebIMECommand, WebIMEInputKind, WebIMEViewportRect, WebIMEViewportRectSource
from ...window.registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry
from ...window.surface_geometry import sync_helper_surface_geometry
from ..pointer import WebHostPointerState, get_web_host_pointer_state
from .contracts import _NO_HELPER_RESULT, WebHostIMECandidateRect, WebHostIMEPort, WebHostIMEProbeResult
from .port import GatewayWebHostIMEPort
from .target import ime_or_focused_target

COMPOSITION_RECT_SOURCES: tuple[WebIMEViewportRectSource, ...] = (
    WebIMEViewportRectSource.COMPOSITION,
    WebIMEViewportRectSource.LEGACY,
)
IDLE_PROBE_RECT_SOURCES: tuple[WebIMEViewportRectSource, ...] = (
    WebIMEViewportRectSource.PROBE,
    WebIMEViewportRectSource.LEGACY,
)
PROBE_RECT_SOURCES: tuple[WebIMEViewportRectSource, ...] = IDLE_PROBE_RECT_SOURCES
COMPOSITION_SEED_RECT_SOURCES: tuple[WebIMEViewportRectSource, ...] = (WebIMEViewportRectSource.PROBE,)


@dataclass(frozen=True, slots=True)
class _IMEViewportRead:
    rect: WebIMEViewportRect | None
    failed: bool


def composition_pre_dispatch_rect(
    command: WebIMECommand,
    *,
    refresh_candidate_rect: bool,
    runtime: WebHostIMEPort,
    session_id: str,
) -> _IMEViewportRead | None:
    if command.kind != WebIMEInputKind.SET_COMPOSITION or not refresh_candidate_rect:
        return None
    return _read_viewport_rect(runtime, session_id, source_preference=COMPOSITION_RECT_SOURCES)


def refresh_composition_candidate_rect(
    *,
    refresh_candidate_rect: bool,
    pre_dispatch_rect: _IMEViewportRead | None,
    registry: WebWindowRegistry,
    runtime: WebHostIMEPort,
    state: WebHostPointerState,
) -> WebHostIMEProbeResult | None:
    if not refresh_candidate_rect:
        return None
    state.ime_rect_min_sequence = (
        None if pre_dispatch_rect is None or pre_dispatch_rect.rect is None else pre_dispatch_rect.rect.sequence + 1
    )
    return refresh_web_host_ime_candidate_rect(
        registry=registry,
        runtime=runtime,
        state=state,
        request_probe=False,
        source_preference=COMPOSITION_RECT_SOURCES,
    )


def refresh_web_host_ime_candidate_rect(
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostIMEPort | None = None,
    state: WebHostPointerState | None = None,
    request_probe: bool = True,
    source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    consume_sequence_gate: bool = True,
) -> WebHostIMEProbeResult:
    """Request and read the focused Web IME candidate rectangle."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostIMEPort() if runtime is None else runtime
    active_state = get_web_host_pointer_state() if state is None else state
    focus = ime_or_focused_target(registry=active_registry, runtime=active_runtime, state=active_state)
    if focus is None:
        return WebHostIMEProbeResult()
    record, session = focus
    sync_helper_surface_geometry(active_runtime, record, owner_label="WebHostIME")
    request_result = _NO_HELPER_RESULT
    if request_probe:
        viewport_read, request_result, request_failed = _request_probe_with_sequence_gate(
            runtime=active_runtime,
            session_id=session.session_id,
            state=active_state,
            source_preference=source_preference,
        )
        if viewport_read.failed:
            return WebHostIMEProbeResult(focused_record=record, session=session, failed=True)
        if request_failed:
            return WebHostIMEProbeResult(
                focused_record=record,
                session=session,
                helper_result=request_result,
                request_sent=True,
                failed=True,
            )
    else:
        viewport_read = _read_viewport_rect(
            active_runtime,
            session.session_id,
            source_preference=source_preference,
        )
    if viewport_read.failed:
        return WebHostIMEProbeResult(
            focused_record=record,
            session=session,
            helper_result=request_result,
            request_sent=request_probe,
            failed=True,
        )
    candidate = _candidate_rect_from_viewport(
        record,
        session,
        viewport_read.rect,
        state=active_state,
        consume_sequence_gate=consume_sequence_gate,
    )
    return WebHostIMEProbeResult(
        focused_record=record,
        session=session,
        helper_result=request_result,
        viewport_rect=viewport_read.rect,
        candidate_rect=candidate,
        request_sent=request_probe,
        failed=False,
    )


def _request_probe_with_sequence_gate(
    *,
    runtime: WebHostIMEPort,
    session_id: str,
    state: WebHostPointerState,
    source_preference: tuple[WebIMEViewportRectSource, ...],
) -> tuple[_IMEViewportRead, WebHelperProcessInfo, bool]:
    read_sources = source_preference or PROBE_RECT_SOURCES
    current = _read_viewport_rect(runtime, session_id, source_preference=read_sources)
    if current.failed:
        return current, _NO_HELPER_RESULT, False
    # Remember the sequence seen before the probe so candidate projection can
    # reject stale rects that arrived before the helper responded.
    state.ime_rect_min_sequence = None if current.rect is None else current.rect.sequence + 1
    request_result = _request_viewport_rect_probe(runtime, session_id)
    return current, request_result, request_result.status != WebHelperStatus.RUNNING


def _read_viewport_rect(
    runtime: WebHostIMEPort,
    session_id: str,
    *,
    source_preference: tuple[WebIMEViewportRectSource, ...] = (),
) -> _IMEViewportRead:
    try:
        return _IMEViewportRead(
            rect=runtime.read_ime_viewport_rect(session_id, source_preference=source_preference),
            failed=False,
        )
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostIME",
            exc,
            "failed to read Web host IME viewport rect",
            throttle_key=f"WebHostIME:read_rect:{session_id}",
        )
        return _IMEViewportRead(rect=None, failed=True)


def _request_viewport_rect_probe(runtime: WebHostIMEPort, session_id: str) -> WebHelperProcessInfo:
    try:
        return runtime.request_ime_viewport_rect_probe(session_id)
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostIME",
            exc,
            "failed to request Web host IME caret probe",
            throttle_key=f"WebHostIME:probe:{session_id}",
        )
        return _NO_HELPER_RESULT


def _candidate_rect_from_viewport(
    record: WebWindowRecord,
    session: WebSessionInfo,
    viewport_rect: WebIMEViewportRect | None,
    *,
    state: WebHostPointerState,
    consume_sequence_gate: bool = True,
) -> WebHostIMECandidateRect | None:
    if viewport_rect is None:
        return None
    min_sequence = state.ime_rect_min_sequence
    if min_sequence is not None and viewport_rect.sequence < min_sequence:
        return None
    if consume_sequence_gate:
        state.ime_rect_min_sequence = None
    # The CSS-px -> draw-px scale and the region offset must come from one
    # consistent geometry source. record is the live registry geometry the
    # focus path maintains; session geometry is synced separately and can lag.
    draw_width = max(1.0, float(record.rect.width))
    draw_height = max(1.0, float(record.rect.height))
    css_width = max(1.0, float(record.viewport.width))
    css_height = max(1.0, float(record.viewport.height))
    scale_x = draw_width / css_width
    scale_y = draw_height / css_height
    local_x = clamp(float(viewport_rect.x) * scale_x, 0.0, draw_width - 1.0)
    local_height = max(1.0, float(viewport_rect.height) * scale_y)
    # CEF's y=0 is top-left; blender area y=0 is bottom-left -- flip the axis.
    local_y = draw_height - (float(viewport_rect.y) * scale_y) - local_height
    clamped_y = clamp(local_y, 0.0, draw_height - 1.0)
    cand_x = float(record.rect.x) + local_x
    cand_y = float(record.rect.y) + clamped_y
    region_x, region_y = _window_region_origin(record)
    return WebHostIMECandidateRect(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        session_id=session.session_id,
        area_key=record.area_key,
        x=cand_x,
        y=cand_y,
        width=max(1.0, float(viewport_rect.width) * scale_x),
        height=local_height,
        viewport_rect=viewport_rect,
        surface_x=float(record.rect.x),
        surface_y=float(record.rect.y),
        surface_width=draw_width,
        surface_height=draw_height,
        region_x=region_x,
        region_y=region_y,
    )


def _window_region_origin(record: WebWindowRecord) -> tuple[int, int]:
    area_key = record.area_key
    if area_key is None:
        return 0, 0
    from ....backend import current_window_region_rect_for_area

    region = current_window_region_rect_for_area(
        window_pointer=area_key.window_pointer,
        area_pointer=area_key.area_pointer,
    )
    if region is None:
        return 0, 0
    return region.x, region.y


__all__ = [
    "COMPOSITION_RECT_SOURCES",
    "COMPOSITION_SEED_RECT_SOURCES",
    "IDLE_PROBE_RECT_SOURCES",
    "PROBE_RECT_SOURCES",
    "composition_pre_dispatch_rect",
    "refresh_composition_candidate_rect",
    "refresh_web_host_ime_candidate_rect",
]
