"""Runtime ticks for Web host drawing and event pumping."""

from __future__ import annotations

import time

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...contracts.session import WebFrameDrawResult, WebSessionStatus
from ...runtime.webui.action.builtins import flush_pending_builtin_actions
from ..window.display_refresh import web_host_display_refresh_hz
from ..window.registry import (
    WebHostAreaKey,
    WebWindowRecord,
    WebWindowRegistry,
    get_web_window_registry,
    registered_session_ids,
)
from . import scheduler as _pump_scheduler
from .animation_redraw import (
    WebHostAnimationRedrawLease,
)
from .animation_redraw import (
    animation_redraw_activity as _animation_redraw_activity,
)
from .animation_redraw import (
    clear_animation_redraw_lease as _clear_animation_redraw_lease,
)
from .animation_redraw import (
    request_animation_redraw_lease as _request_animation_redraw_lease,
)
from .backend import BlenderWebHostLoopBackend
from .downloader_events import dispatch_downloader_panel_event
from .event_pump import WebHostEventPumpPort, WebHostPumpResult
from .event_pump import frame_ready_for_sessions as _frame_ready_for_sessions
from .event_pump import pump_web_host_events as _pump_web_host_events
from .port import GatewayWebHostLoopPort
from .state import WebHostDrawLoopState, clear_loop_fields, get_web_host_draw_loop_state
from .types import WebHostDrawLoopTick, WebHostLoopBackend, WebHostLoopPort

_PUMP_INTERVAL_SECONDS = 0.05
_INTERACTIVE_PUMP_BOOST_SECONDS = _pump_scheduler.INTERACTIVE_PUMP_BOOST_SECONDS
_INTERACTIVE_PUMP_INTERVAL_SECONDS = _pump_scheduler.INTERACTIVE_PUMP_INTERVAL_SECONDS
_INTERACTIVE_REDRAW_INTERVAL_SECONDS = _pump_scheduler.INTERACTIVE_REDRAW_INTERVAL_SECONDS


def boost_web_host_event_pump(
    *,
    duration_seconds: float = _INTERACTIVE_PUMP_BOOST_SECONDS,
    state: WebHostDrawLoopState | None = None,
    now: float | None = None,
) -> WebHostDrawLoopState:
    """Keep the host event pump briefly responsive after direct user input."""

    active_state = get_web_host_draw_loop_state() if state is None else state
    current_time = time.monotonic() if now is None else now
    _pump_scheduler.extend_interactive_pump(active_state, now=current_time, duration_seconds=duration_seconds)
    _ensure_pump_kick_timer(active_state)
    return active_state


def request_web_host_animation_redraw_lease(
    *,
    session_id: str,
    ttl_seconds: float | None = None,
    fps: float | None = None,
    state: WebHostDrawLoopState | None = None,
    now: float | None = None,
) -> WebHostAnimationRedrawLease | None:
    """Request a short high-frequency redraw lease for a page-internal animation."""

    active_state = get_web_host_draw_loop_state() if state is None else state
    return _request_animation_redraw_lease(
        active_state,
        session_id=session_id,
        ttl_seconds=ttl_seconds,
        fps=fps,
        now=now,
    )


def clear_web_host_animation_redraw_lease(
    *,
    session_id: str,
    state: WebHostDrawLoopState | None = None,
) -> None:
    """Drop one session's page-animation redraw lease, if present."""

    active_state = get_web_host_draw_loop_state() if state is None else state
    _clear_animation_redraw_lease(active_state, session_id=session_id)


def draw_web_host_area(
    *,
    area_key: WebHostAreaKey | None = None,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostLoopPort | None = None,
    backend: WebHostLoopBackend | None = None,
    state: WebHostDrawLoopState | None = None,
) -> WebHostDrawLoopTick:
    """Draw registered Web windows for the current Area and pump helper events."""

    active_state = get_web_host_draw_loop_state() if state is None else state
    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostLoopPort() if runtime is None else runtime
    active_backend = backend
    if area_key is not None and active_backend is not None:
        from ..window.area_lifecycle import reconcile_web_host_area_for_draw

        reconcile_web_host_area_for_draw(area_key=area_key, registry=active_registry, backend=active_backend)
    active_records = _active_records(active_registry, area_key=area_key)
    active_session_ids = _session_ids(active_records)
    if not active_session_ids:
        tick = WebHostDrawLoopTick(active_session_ids=(), draw_result_count=0, pumped_messages=0)
        _remember_tick(active_state, tick)
        return tick
    if area_key is not None:
        from ..window.fill_layout import observe_fill_windows_in_draw

        observe_fill_windows_in_draw(area_key=area_key, records=active_records, registry=active_registry)

    display_refresh_hz = web_host_display_refresh_hz(active_backend, area_key=area_key)
    pump_result = pump_web_host_events(
        registry=active_registry,
        runtime=active_runtime,
        session_ids=active_session_ids,
    )
    _merge_frame_ready(active_state, pump_result)
    draw_results: tuple[tuple[str, WebFrameDrawResult], ...] = ()
    failed_draw = False
    if area_key is not None:
        from ..input.events.pointer_adapter import flush_pending_web_pointer_move_for_draw

        flush_pending_web_pointer_move_for_draw(area_key=area_key, display_refresh_hz=display_refresh_hz)
    try:
        draw_results = _draw_visible_sessions_with_blend(
            active_runtime, session_ids=active_session_ids, display_refresh_hz=display_refresh_hz, backend=backend
        )
    except RuntimeError as exc:
        failed_draw = True
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to draw visible Web sessions",
            throttle_key="WebHostDrawLoop:draw_visible_sessions",
        )
    _consume_fresh_draw_results(active_state, draw_results)
    _prune_frame_state(active_state, _session_ids(_active_records(active_registry, area_key=None)))
    if pump_result.pumped_messages > 0:
        boost_web_host_event_pump(state=active_state)
    tagged_redraw = False
    animation_activity = _animation_redraw_activity(
        active_state,
        active_registry,
        records=active_records,
        fallback_interval_seconds=_INTERACTIVE_REDRAW_INTERVAL_SECONDS,
    )
    if active_backend is not None:
        redraw_targets = _redraw_targets(
            active_registry,
            state=active_state,
            animation_area_keys=animation_activity.area_keys,
        )
        if redraw_targets:
            tagged_redraw = active_backend.tag_bindable_redraw(redraw_targets)
    tick = WebHostDrawLoopTick(
        active_session_ids=active_session_ids,
        draw_result_count=len(draw_results),
        pumped_messages=pump_result.pumped_messages,
        failed_draw=failed_draw,
        failed_pump_sessions=pump_result.failed_sessions,
        tagged_redraw=tagged_redraw,
    )
    _remember_tick(active_state, tick)
    return tick


def _draw_visible_sessions_with_blend(
    runtime: WebHostLoopPort,
    *,
    session_ids: tuple[str, ...],
    display_refresh_hz: float | None,
    backend: WebHostLoopBackend | None,
) -> tuple[tuple[str, WebFrameDrawResult], ...]:
    def draw() -> tuple[tuple[str, WebFrameDrawResult], ...]:
        return runtime.draw_visible_session_results(session_ids=session_ids, display_refresh_hz=display_refresh_hz)

    if backend is None:
        return draw()
    return backend.run_with_alpha_blend(draw)


def _consume_fresh_draw_results(
    state: WebHostDrawLoopState,
    draw_results: tuple[tuple[str, WebFrameDrawResult], ...],
) -> None:
    for session_id, result in draw_results:
        if not result.ok or not result.fresh_frame:
            continue
        sequence = int(result.frame_sequence) & 0xFFFFFFFF
        state.last_consumed_frame_sequence_by_session[session_id] = sequence
        expected = state.frame_ready_by_session.get(session_id)
        if expected is not None and _sequence_at_or_after(sequence, expected.frame_sequence):
            state.frame_ready_by_session.pop(session_id, None)


def _merge_frame_ready(state: WebHostDrawLoopState, result: WebHostPumpResult) -> None:
    for ready in result.frame_ready:
        previous_epoch = state.helper_epoch_by_session.get(ready.session_id)
        if previous_epoch is None:
            state.helper_epoch_by_session[ready.session_id] = ready.helper_epoch
        elif previous_epoch != ready.helper_epoch:
            state.helper_epoch_by_session[ready.session_id] = ready.helper_epoch
            state.frame_ready_by_session.pop(ready.session_id, None)
            state.last_consumed_frame_sequence_by_session.pop(ready.session_id, None)
        consumed = state.last_consumed_frame_sequence_by_session.get(ready.session_id)
        if consumed is not None and _sequence_at_or_after(consumed, ready.frame_sequence):
            continue
        previous = state.frame_ready_by_session.get(ready.session_id)
        if previous is None or _sequence_after(ready.frame_sequence, previous.frame_sequence):
            state.frame_ready_by_session[ready.session_id] = ready


def _sequence_after(candidate: int, previous: int) -> bool:
    delta = (int(candidate) - int(previous)) & 0xFFFFFFFF
    return 0 < delta < 0x80000000


def _sequence_at_or_after(candidate: int, previous: int) -> bool:
    return int(candidate) == int(previous) or _sequence_after(candidate, previous)


def _prune_frame_state(state: WebHostDrawLoopState, session_ids: tuple[str, ...]) -> None:
    active = set(session_ids)
    for mapping in (
        state.frame_ready_by_session,
        state.last_consumed_frame_sequence_by_session,
        state.helper_epoch_by_session,
    ):
        for session_id in tuple(mapping):
            if session_id not in active:
                mapping.pop(session_id, None)


def _redraw_targets(
    registry: WebWindowRegistry,
    *,
    state: WebHostDrawLoopState,
    animation_area_keys: tuple[WebHostAreaKey, ...],
) -> tuple[WebHostAreaKey, ...]:
    active_records = _active_records(registry, area_key=None)
    visible_keys = {record.area_key for record in active_records if record.area_key is not None}
    keys: set[WebHostAreaKey] = set(animation_area_keys).intersection(visible_keys)
    ready_sessions = set(state.frame_ready_by_session)
    keys.update(
        record.area_key
        for record in active_records
        if record.session_id in ready_sessions and record.area_key is not None
    )
    from ..input.pointer.coalescing import pending_web_pointer_move_area_keys
    from ..input.pointer.state import get_web_host_pointer_state

    keys.update(pending_web_pointer_move_area_keys(get_web_host_pointer_state()))
    keys.intersection_update(visible_keys)
    return tuple(sorted(keys, key=lambda item: (item.window_pointer, item.area_pointer)))


def pump_web_host_events(
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostEventPumpPort | None = None,
    session_ids: tuple[str, ...] | None = None,
) -> WebHostPumpResult:
    """Pump queued WebUI helper events for registered visible Web windows."""

    return _pump_web_host_events(registry=registry, runtime=runtime, session_ids=session_ids)


def web_host_draw_handler(state: WebHostDrawLoopState) -> None:
    active_backend = resolve_loop_backend(state, None)
    active_registry = get_web_window_registry() if state.registry is None else state.registry
    active_runtime = GatewayWebHostLoopPort() if state.runtime is None else state.runtime
    try:
        if active_runtime.needs_lifecycle_draw_context():
            active_runtime.advance_lifecycle_in_draw_context()
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to advance cleanup-only Web surface teardown",
            throttle_key="WebHostDrawLoop:lifecycle_cleanup",
        )
    area_key = _callback_area_key(active_backend, active_registry)
    if area_key is None:
        return
    draw_web_host_area(
        area_key=area_key,
        registry=active_registry,
        runtime=state.runtime,
        backend=active_backend,
        state=state,
    )
    _draw_downloader_card_for_area(state, area_key)
    from ..drag.events import draw_drag_preview

    draw_drag_preview(area_key)


def _draw_downloader_card_for_area(state: WebHostDrawLoopState, area_key: WebHostAreaKey) -> None:
    downloader = state.downloader
    if downloader is None:
        return
    from ...backend.runtime_downloader.panel import draw_downloader_card
    from ...runtime_downloader.controller import DownloaderController

    if not isinstance(downloader, DownloaderController):
        return
    try:
        draw_downloader_card(area_key=area_key, downloader=downloader)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to draw the runtime downloader card",
            throttle_key="WebHostDrawLoop:downloader_card",
        )


def web_host_pump_timer_tick(state: WebHostDrawLoopState) -> float | None:
    # blender can call a timer callback once more after unregister returns;
    # guard with our own flag so we don't re-enter lifecycle sync after teardown.
    if not state.timer_registered:
        return None
    active_backend = resolve_loop_backend(state, None)
    active_registry = get_web_window_registry() if state.registry is None else state.registry
    active_runtime = GatewayWebHostLoopPort() if state.runtime is None else state.runtime
    _sync_lifecycle_from_timer(state, active_registry, active_runtime, active_backend)
    active_session_ids = registered_session_ids(active_registry)
    downloader_interval = _pump_downloader_from_timer(state, active_backend)
    downloader_animation_active = (
        downloader_interval is not None and downloader_interval <= _INTERACTIVE_REDRAW_INTERVAL_SECONDS
    )
    if not active_session_ids:
        try:
            if active_runtime.needs_lifecycle_draw_context():
                active_backend.tag_bindable_redraw(None)
                return _PUMP_INTERVAL_SECONDS
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to retain cleanup-only Web draw loop",
                throttle_key="WebHostDrawLoop:lifecycle_redraw",
            )
            return downloader_interval if downloader_interval is not None else 0.5
        if downloader_interval is not None:
            _pump_scheduler.set_high_resolution_timer(state, active=downloader_animation_active)
            return downloader_interval
        _deactivate_draw_loop_from_timer(active_backend, state)
        return None
    active_records = _active_records(active_registry, area_key=None)
    visible_session_ids = _session_ids(active_records)
    pump_result = _frame_ready_for_sessions(
        pump_web_host_events(
            registry=active_registry,
            runtime=active_runtime,
            session_ids=active_session_ids,
        ),
        visible_session_ids,
    )
    flush_pending_builtin_actions()
    _merge_frame_ready(state, pump_result)
    _prune_frame_state(state, visible_session_ids)
    animation_activity = _animation_redraw_activity(
        state,
        active_registry,
        records=active_records,
        fallback_interval_seconds=_INTERACTIVE_REDRAW_INTERVAL_SECONDS,
    )
    urgent_targets = set(
        _redraw_targets(
            active_registry,
            state=state,
            animation_area_keys=animation_activity.area_keys,
        )
    )
    targets = urgent_targets | set(_first_frame_fallback_area_keys(active_records, runtime=active_runtime))
    # Rebuilding sessions need GPU cleanup draws even when no new frames arrive.
    if active_runtime.needs_lifecycle_draw_context():
        tagged_redraw = active_backend.tag_bindable_redraw(None)
    else:
        tagged_redraw = bool(targets) and active_backend.tag_bindable_redraw(
            tuple(sorted(targets, key=lambda item: (item.window_pointer, item.area_pointer)))
        )
    interval = _next_pump_timer_interval(
        state,
        runtime=active_runtime,
        pump_result=pump_result,
        animation_area_keys=animation_activity.area_keys,
        animation_interval_seconds=animation_activity.interval_seconds,
        urgent_targets=urgent_targets,
        tagged_redraw=tagged_redraw,
    )
    if downloader_animation_active:
        _pump_scheduler.set_high_resolution_timer(state, active=True)
    if downloader_interval is not None:
        return min(interval, downloader_interval)
    return interval


def _pump_downloader_from_timer(state: WebHostDrawLoopState, backend: WebHostLoopBackend) -> float | None:
    downloader = state.downloader
    if downloader is None:
        return None
    try:
        result = downloader.pump()
        if not result.keep_timer:
            return None
        panel = downloader.panel_state()
        if panel is not None and panel.visible and panel.window_pointer > 0 and panel.area_pointer > 0:
            backend.tag_bindable_redraw(
                (WebHostAreaKey(window_pointer=panel.window_pointer, area_pointer=panel.area_pointer),)
            )
        return result.interval_seconds
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to pump the runtime downloader",
            throttle_key="WebHostDrawLoop:downloader_pump",
        )
        return 0.5


def _sync_lifecycle_from_timer(
    state: WebHostDrawLoopState,
    registry: WebWindowRegistry,
    runtime: WebHostLoopPort,
    backend: WebHostLoopBackend,
) -> None:
    try:
        from ..lifecycle.runtime import sync_web_host_lifecycle

        sync_web_host_lifecycle(
            registry=registry,
            runtime=runtime,
            backend=backend,
            unregister_loop=False,
            draw_loop_state=state,
        )
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to sync Web host lifecycle",
            throttle_key="WebHostDrawLoop:lifecycle_sync",
        )


def _next_pump_timer_interval(
    state: WebHostDrawLoopState,
    *,
    runtime: WebHostLoopPort,
    pump_result: WebHostPumpResult,
    animation_area_keys: tuple[WebHostAreaKey, ...],
    animation_interval_seconds: float,
    urgent_targets: set[WebHostAreaKey],
    tagged_redraw: bool,
) -> float:
    pending_tagged_redraw, pending_pumped_messages = _pump_scheduler.consume_pending_tick_activity(state)
    pumped_messages = pump_result.pumped_messages + pending_pumped_messages
    if (tagged_redraw and urgent_targets) or pending_tagged_redraw or pumped_messages > 0 or pump_result.frame_ready:
        _pump_scheduler.extend_interactive_pump(state)
    interactive_pump_active = _pump_scheduler.interactive_pump_active(state)
    if animation_area_keys:
        _pump_scheduler.set_high_resolution_timer(state, active=True)
        return _pump_scheduler.interval_with_pending_state_flush(
            runtime,
            animation_interval_seconds,
        )
    if urgent_targets or interactive_pump_active:
        return _INTERACTIVE_PUMP_INTERVAL_SECONDS
    return _pump_scheduler.interval_with_pending_state_flush(runtime, _PUMP_INTERVAL_SECONDS)


def _first_frame_fallback_area_keys(
    records: tuple[WebWindowRecord, ...],
    *,
    runtime: WebHostLoopPort,
) -> tuple[WebHostAreaKey, ...]:
    return tuple(
        record.area_key
        for record in records
        if record.area_key is not None
        and record.session_id is not None
        and _session_waiting_for_first_frame(record.session_id, runtime=runtime)
    )


def _session_waiting_for_first_frame(session_id: str, *, runtime: WebHostLoopPort) -> bool:
    try:
        session = runtime.get_session(session_id)
    except RuntimeError:
        return False
    return session is not None and session.status == WebSessionStatus.WAITING_FIRST_FRAME


def resolve_loop_backend(state: WebHostDrawLoopState, candidate: WebHostLoopBackend | None) -> WebHostLoopBackend:
    if candidate is not None:
        state.backend = candidate
        return candidate
    if state.backend is not None:
        return state.backend
    state.backend = BlenderWebHostLoopBackend()
    return state.backend


def _active_records(registry: WebWindowRegistry, *, area_key: WebHostAreaKey | None) -> tuple[WebWindowRecord, ...]:
    from ..window.area_lifecycle import visible_web_host_records

    records = visible_web_host_records(registry)
    if area_key is None:
        return tuple(record for record in records if record.session_id is not None)
    return tuple(record for record in records if record.session_id is not None and record.area_key == area_key)


def active_area_keys(registry: WebWindowRegistry | None) -> tuple[WebHostAreaKey, ...]:
    if registry is None:
        return ()
    seen: set[WebHostAreaKey] = set()
    keys: list[WebHostAreaKey] = []
    for record in _active_records(registry, area_key=None):
        if record.session_id is None or record.area_key is None or record.area_key in seen:
            continue
        seen.add(record.area_key)
        keys.append(record.area_key)
    return tuple(keys)


def _callback_area_key(
    backend: WebHostLoopBackend,
    registry: WebWindowRegistry,
) -> WebHostAreaKey | None:
    area_key = backend.current_context_area_key()
    if area_key is not None:
        return area_key
    active_keys = {
        record.area_key for record in _active_records(registry, area_key=None) if record.area_key is not None
    }
    if len(active_keys) == 1:
        fallback_area_key = next(iter(active_keys))
        if fallback_area_key in backend.list_bindable_area_keys():
            return fallback_area_key
    return None


def _session_ids(records: tuple[WebWindowRecord, ...]) -> tuple[str, ...]:
    return tuple(record.session_id for record in records if record.session_id is not None)


def _remember_tick(state: WebHostDrawLoopState, tick: WebHostDrawLoopTick) -> None:
    if _pump_scheduler.remember_tick_activity(
        state,
        tagged_redraw=tick.tagged_redraw,
        pumped_messages=tick.pumped_messages,
    ):
        _ensure_pump_kick_timer(state)


def _ensure_pump_kick_timer(state: WebHostDrawLoopState) -> None:
    _pump_scheduler.ensure_pump_kick_timer(
        state,
        backend=state.backend,
        callback=lambda: _web_host_pump_kick_timer_tick(state),
    )


def _web_host_pump_kick_timer_tick(state: WebHostDrawLoopState) -> float | None:
    if not state.timer_registered:
        _pump_scheduler.clear_pump_kick_timer(state)
        return None
    active_backend = resolve_loop_backend(state, None)
    active_registry = get_web_window_registry() if state.registry is None else state.registry
    active_runtime = GatewayWebHostLoopPort() if state.runtime is None else state.runtime
    active_session_ids = registered_session_ids(active_registry)
    if not active_session_ids:
        _pump_scheduler.clear_pump_kick_timer(state)
        return None
    visible_session_ids = _session_ids(_active_records(active_registry, area_key=None))
    result = _frame_ready_for_sessions(
        pump_web_host_events(
            registry=active_registry,
            runtime=active_runtime,
            session_ids=active_session_ids,
        ),
        visible_session_ids,
    )
    _merge_frame_ready(state, result)
    _prune_frame_state(state, visible_session_ids)
    targets = _redraw_targets(
        active_registry,
        state=state,
        animation_area_keys=(),
    )
    if result.pumped_messages > 0 or result.frame_ready:
        state.pending_tick_pumped_messages += result.pumped_messages
        _pump_scheduler.extend_interactive_pump(state)
    if targets:
        try:
            active_backend.tag_bindable_redraw(targets)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to tag pump-kick redraw",
                throttle_key="WebHostDrawLoop:kick_redraw",
            )
    if _pump_scheduler.interactive_pump_active(state):
        return _pump_scheduler.PUMP_KICK_INTERVAL_SECONDS
    _pump_scheduler.clear_pump_kick_timer(state)
    return None


def _deactivate_draw_loop_from_timer(backend: WebHostLoopBackend, state: WebHostDrawLoopState) -> None:
    if state.draw_handlers:
        try:
            backend.remove_bindable_draw_handlers(state.draw_handlers)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to remove Web host draw handler",
                throttle_key="WebHostDrawLoop:remove_draw_handler",
            )
    state.draw_handlers = {}
    state.draw_callback = None
    clear_loop_fields(state)


__all__ = [
    "boost_web_host_event_pump",
    "clear_web_host_animation_redraw_lease",
    "dispatch_downloader_panel_event",
    "draw_web_host_area",
    "pump_web_host_events",
    "request_web_host_animation_redraw_lease",
]
