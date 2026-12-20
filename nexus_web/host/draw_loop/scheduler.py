"""Small scheduling helpers for the Web host event pump."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from ...contracts.errors import ignore_exception
from . import timer_resolution as _timer_resolution

WEBUI_EVENT_PUMP_INTERVAL_SECONDS = 0.004
INTERACTIVE_PUMP_INTERVAL_SECONDS = WEBUI_EVENT_PUMP_INTERVAL_SECONDS
INTERACTIVE_REDRAW_INTERVAL_SECONDS = 1.0 / 60.0
INTERACTIVE_PUMP_BOOST_SECONDS = 0.30
PUMP_KICK_INTERVAL_SECONDS = WEBUI_EVENT_PUMP_INTERVAL_SECONDS

TimerCallback = Callable[[], float | None]


class WebHostPumpSchedulerState(Protocol):
    timer_registered: bool
    interactive_pump_until: float
    pending_tick_tagged_redraw: bool
    pending_tick_pumped_messages: int
    pump_kick_registered: bool
    pump_kick_callback: TimerCallback | None
    high_resolution_timer_active: bool


class WebHostPendingFlushPort(Protocol):
    def next_webui_flush_delay(self) -> float | None: ...


class WebHostPumpSchedulerBackend(Protocol):
    def register_timer(
        self,
        callback: TimerCallback,
        *,
        first_interval: float = 0.0,
        persistent: bool = False,
    ) -> object: ...

    def unregister_timer(self, callback: TimerCallback) -> None: ...

    def is_timer_registered(self, callback: TimerCallback) -> bool: ...


def reset_pump_scheduler_state(state: WebHostPumpSchedulerState) -> None:
    _set_high_resolution_timer(state, active=False)
    state.interactive_pump_until = 0.0
    state.pending_tick_tagged_redraw = False
    state.pending_tick_pumped_messages = 0
    state.pump_kick_registered = False
    state.pump_kick_callback = None


def remember_tick_activity(
    state: WebHostPumpSchedulerState,
    *,
    tagged_redraw: bool,
    pumped_messages: int,
) -> bool:
    if tagged_redraw:
        state.pending_tick_tagged_redraw = True
    if pumped_messages > 0:
        state.pending_tick_pumped_messages += pumped_messages
    if not tagged_redraw and pumped_messages <= 0:
        return False
    extend_interactive_pump(state)
    return True


def consume_pending_tick_activity(state: WebHostPumpSchedulerState) -> tuple[bool, int]:
    tagged_redraw = state.pending_tick_tagged_redraw
    pumped_messages = state.pending_tick_pumped_messages
    state.pending_tick_tagged_redraw = False
    state.pending_tick_pumped_messages = 0
    return tagged_redraw, pumped_messages


def extend_interactive_pump(
    state: WebHostPumpSchedulerState,
    *,
    now: float | None = None,
    duration_seconds: float = INTERACTIVE_PUMP_BOOST_SECONDS,
) -> None:
    current_time = time.monotonic() if now is None else now
    duration = max(0.0, duration_seconds)
    boost_until = current_time + duration
    state.interactive_pump_until = max(state.interactive_pump_until, boost_until)
    if duration > 0.0:
        _set_high_resolution_timer(state, active=True)


def interactive_pump_active(state: WebHostPumpSchedulerState) -> bool:
    active = state.interactive_pump_until > time.monotonic()
    _set_high_resolution_timer(state, active=active)
    return active


def set_high_resolution_timer(state: WebHostPumpSchedulerState, *, active: bool) -> None:
    _set_high_resolution_timer(state, active=active)


def _set_high_resolution_timer(state: WebHostPumpSchedulerState, *, active: bool) -> None:
    if active:
        if state.high_resolution_timer_active:
            return
        state.high_resolution_timer_active = _timer_resolution.acquire_interactive_timer_resolution()
        return
    if not state.high_resolution_timer_active:
        return
    state.high_resolution_timer_active = False
    _timer_resolution.release_interactive_timer_resolution()


def interval_with_pending_state_flush(runtime: WebHostPendingFlushPort, interval: float) -> float:
    """Clamp the next tick so a rate-limited state push is not left waiting.

    The state scheduler keeps skipped-but-dirty subscriptions pending; without
    this clamp their trailing push would wait out a full idle interval.
    """

    try:
        delay = runtime.next_webui_flush_delay()
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to read pending WebUI state flush delay",
            throttle_key="WebHostDrawLoop:state_flush_delay",
        )
        return interval
    if delay is None:
        return interval
    return min(interval, max(INTERACTIVE_REDRAW_INTERVAL_SECONDS, delay))


def ensure_pump_kick_timer(
    state: WebHostPumpSchedulerState,
    *,
    backend: WebHostPumpSchedulerBackend | None,
    callback: TimerCallback,
) -> None:
    if state.pump_kick_registered or backend is None or not state.timer_registered:
        return

    def kick_timer() -> float | None:
        if state.pump_kick_callback is not kick_timer:
            return None
        return callback()

    state.pump_kick_callback = kick_timer
    try:
        backend.register_timer(kick_timer, first_interval=0.0, persistent=False)
    except RuntimeError as exc:
        state.pump_kick_callback = None
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to register Web host event pump kick timer",
            throttle_key="WebHostDrawLoop:kick_timer",
        )
        return
    state.pump_kick_registered = True


def unregister_pump_kick_timer(
    backend: WebHostPumpSchedulerBackend,
    state: WebHostPumpSchedulerState,
) -> None:
    callback = state.pump_kick_callback
    if callback is None or not state.pump_kick_registered:
        clear_pump_kick_timer(state)
        return
    try:
        registered = backend.is_timer_registered(callback)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to query Web host event pump kick timer",
            throttle_key="WebHostDrawLoop:kick_is_timer_registered",
        )
        registered = False
    if registered:
        try:
            backend.unregister_timer(callback)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to unregister Web host event pump kick timer",
                throttle_key="WebHostDrawLoop:kick_unregister_timer",
            )
    clear_pump_kick_timer(state)


def clear_pump_kick_timer(state: WebHostPumpSchedulerState) -> None:
    state.pump_kick_registered = False
    state.pump_kick_callback = None


__all__ = [
    "INTERACTIVE_PUMP_BOOST_SECONDS",
    "INTERACTIVE_PUMP_INTERVAL_SECONDS",
    "INTERACTIVE_REDRAW_INTERVAL_SECONDS",
    "PUMP_KICK_INTERVAL_SECONDS",
    "TimerCallback",
    "WEBUI_EVENT_PUMP_INTERVAL_SECONDS",
    "clear_pump_kick_timer",
    "consume_pending_tick_activity",
    "ensure_pump_kick_timer",
    "extend_interactive_pump",
    "interactive_pump_active",
    "interval_with_pending_state_flush",
    "remember_tick_activity",
    "reset_pump_scheduler_state",
    "set_high_resolution_timer",
    "unregister_pump_kick_timer",
]
