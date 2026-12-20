"""Formal Web host draw handler and helper event pump loop."""

from __future__ import annotations

from . import runtime as _runtime
from .animation_redraw import WebHostAnimationRedrawLease
from .backend import BlenderWebHostLoopBackend
from .event_pump import WebHostPumpResult
from .port import GatewayWebHostLoopPort
from .registration import (
    raise_web_host_draw_layer,
    register_web_host_draw_loop,
    tag_closed_record_areas_redraw,
    unregister_web_host_draw_loop,
)
from .runtime import (
    boost_web_host_event_pump,
    clear_web_host_animation_redraw_lease,
    draw_web_host_area,
    pump_web_host_events,
    request_web_host_animation_redraw_lease,
)
from .state import (
    WebHostDrawLoopState,
    get_web_host_draw_loop_state,
)
from .types import (
    WebHostDrawLoopTick,
    WebHostLoopBackend,
    WebHostLoopPort,
)

# Keep the legacy module attribute available for tests that patch monotonic time.
time = _runtime.time

__all__ = [
    "GatewayWebHostLoopPort",
    "BlenderWebHostLoopBackend",
    "WebHostAnimationRedrawLease",
    "WebHostDrawLoopState",
    "WebHostDrawLoopTick",
    "WebHostLoopBackend",
    "WebHostLoopPort",
    "WebHostPumpResult",
    "boost_web_host_event_pump",
    "clear_web_host_animation_redraw_lease",
    "draw_web_host_area",
    "get_web_host_draw_loop_state",
    "pump_web_host_events",
    "raise_web_host_draw_layer",
    "register_web_host_draw_loop",
    "tag_closed_record_areas_redraw",
    "request_web_host_animation_redraw_lease",
    "unregister_web_host_draw_loop",
]
