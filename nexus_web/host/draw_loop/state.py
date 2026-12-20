"""Process-shared state owned by the Web host draw loop."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from ..window.registry import WebWindowRegistry
from . import scheduler as _pump_scheduler
from .animation_redraw import (
    WebHostAnimationRedrawLease,
)
from .animation_redraw import (
    new_animation_redraw_leases as _empty_animation_redraw_leases,
)
from .event_pump import WebHostFrameReady
from .types import (
    DrawCallback,
    TimerCallback,
    WebHostDownloaderPort,
    WebHostLoopBackend,
    WebHostLoopPort,
)

_HOST_NAMESPACE = shared_namespace("host")
_DRAW_LOOP_STATE_NAME = "draw_loop"


def _empty_draw_handlers() -> dict[str, object]:
    return {}


def _empty_frame_ready() -> dict[str, WebHostFrameReady]:
    return {}


def _empty_frame_sequences() -> dict[str, int]:
    return {}


def _empty_helper_epochs() -> dict[str, int]:
    return {}


@dataclass(slots=True)
class WebHostDrawLoopState:
    """Process-shared Web host loop registration state."""

    draw_handlers: dict[str, object] = field(default_factory=_empty_draw_handlers)
    draw_callback: DrawCallback | None = None
    timer_registered: bool = False
    timer_callback: TimerCallback | None = None
    backend: WebHostLoopBackend | None = None
    runtime: WebHostLoopPort | None = None
    registry: WebWindowRegistry | None = None
    interactive_pump_until: float = 0.0
    pending_tick_tagged_redraw: bool = False
    pending_tick_pumped_messages: int = 0
    pump_kick_registered: bool = False
    pump_kick_callback: TimerCallback | None = None
    high_resolution_timer_active: bool = False
    animation_redraw_leases: dict[str, WebHostAnimationRedrawLease] = field(
        default_factory=_empty_animation_redraw_leases
    )
    frame_ready_by_session: dict[str, WebHostFrameReady] = field(default_factory=_empty_frame_ready)
    last_consumed_frame_sequence_by_session: dict[str, int] = field(default_factory=_empty_frame_sequences)
    helper_epoch_by_session: dict[str, int] = field(default_factory=_empty_helper_epochs)
    downloader: WebHostDownloaderPort | None = None


def get_web_host_draw_loop_state() -> WebHostDrawLoopState:
    """Return the process-shared Web host draw-loop state."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_DRAW_LOOP_STATE_NAME,
            state_kind="host.draw_loop",
            state_abi=1,
            factory=WebHostDrawLoopState,
        ),
    )
    if isinstance(raw, WebHostDrawLoopState):
        return raw
    raise RuntimeError("Nexus Web host draw-loop state slot is invalid.")


def clear_loop_fields(state: WebHostDrawLoopState) -> None:
    # The downloader activity belongs to the Host activation, not to one draw-loop
    # generation, so it is intentionally not cleared here; the downloader stop
    # path in host/lifecycle/activation.py owns its lifecycle.
    if state.backend is not None:
        _pump_scheduler.unregister_pump_kick_timer(state.backend, state)
    state.timer_registered = False
    state.timer_callback = None
    state.backend = None
    state.runtime = None
    state.registry = None
    state.animation_redraw_leases.clear()
    state.frame_ready_by_session.clear()
    state.last_consumed_frame_sequence_by_session.clear()
    state.helper_epoch_by_session.clear()
    _pump_scheduler.reset_pump_scheduler_state(state)


__all__ = [
    "WebHostDrawLoopState",
    "get_web_host_draw_loop_state",
]
