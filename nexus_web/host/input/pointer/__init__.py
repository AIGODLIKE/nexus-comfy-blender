"""Formal Web host pointer hit-testing and forwarding."""

from __future__ import annotations

from .dispatch import blur_web_host_window_focus, dispatch_web_host_pointer_event
from .hit import hit_test_web_host_pointer
from .reconciliation import reconcile_released_pointer_buttons
from .runtime import GatewayWebHostPointerPort
from .settlement import settle_active_web_host_pointer
from .state import (
    clear_web_host_focus_state,
    clear_web_host_ime_state,
    discard_web_host_pointer_record,
    get_web_host_pointer_state,
    reset_web_host_pointer_state,
)
from .types import (
    PointerDragPhase,
    PointerPressTransaction,
    PointerSequenceOwner,
    PointerSequenceOwnerKind,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
)

__all__ = [
    "GatewayWebHostPointerPort",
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
    "blur_web_host_window_focus",
    "clear_web_host_focus_state",
    "clear_web_host_ime_state",
    "discard_web_host_pointer_record",
    "dispatch_web_host_pointer_event",
    "get_web_host_pointer_state",
    "hit_test_web_host_pointer",
    "reset_web_host_pointer_state",
    "reconcile_released_pointer_buttons",
    "settle_active_web_host_pointer",
]
