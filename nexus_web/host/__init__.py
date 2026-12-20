"""Formal Nexus Web window host boundary.

Runtime operations cross the lazy gateway ports. Host modules may import
``runtime.input`` command/protocol builders and ``runtime.geometry`` pure
validators directly because they carry no helper, session, CEF, or native
lifecycle side effects.
"""

from __future__ import annotations

from .draw_loop import (
    BlenderWebHostLoopBackend,
    GatewayWebHostLoopPort,
    WebHostDrawLoopState,
    WebHostDrawLoopTick,
    WebHostLoopBackend,
    WebHostLoopPort,
    WebHostPumpResult,
    draw_web_host_area,
    get_web_host_draw_loop_state,
    pump_web_host_events,
    raise_web_host_draw_layer,
    register_web_host_draw_loop,
    unregister_web_host_draw_loop,
)
from .input.events.activation import ensure_web_host_event_bridge_for_window
from .input.events.backend import (
    BlenderWebHostEventBackend,
    WebHostEventAreaPoint,
    WebHostEventBackend,
)
from .input.events.dispatch import (
    dispatch_web_host_blender_event,
)
from .input.external_files import (
    ExternalFileDropTarget,
    ExternalFileImportResult,
    dispatch_external_file_import,
    external_file_drop_target_at_area_point,
    flush_buffered_external_file_imports,
    record_accepts_external_file_drop,
)
from .input.ime import (
    GatewayWebHostIMEPort,
    WebHostIMECandidateRect,
    WebHostIMEDispatchResult,
    WebHostIMEPort,
    WebHostIMEProbeResult,
    commit_web_host_ime_text,
    dispatch_web_host_ime_command,
    refresh_web_host_ime_candidate_rect,
    set_web_host_ime_composition,
)
from .input.keyboard.dispatch import (
    WebHostKeyboardDispatchResult,
    dispatch_web_host_keyboard_event,
)
from .input.keyboard.ledger import (
    WebHostKeyboardLedger,
    flush_all_web_host_keyboard_ledgers,
    flush_web_host_keyboard_ledger,
    get_web_host_keyboard_ledger,
)
from .input.keyboard.port import GatewayWebHostKeyboardPort, WebHostKeyboardPort
from .input.pointer import (
    GatewayWebHostPointerPort,
    WebHostPointerDispatchResult,
    WebHostPointerEvent,
    WebHostPointerEventKind,
    WebHostPointerHit,
    WebHostPointerPort,
    WebHostPointerState,
    blur_web_host_window_focus,
    discard_web_host_pointer_record,
    dispatch_web_host_pointer_event,
    get_web_host_pointer_state,
    hit_test_web_host_pointer,
    reset_web_host_pointer_state,
)
from .lifecycle import (
    WebHostLifecycleHookState,
    WebHostLifecycleIntent,
    WebHostLifecycleResult,
    close_web_window,
    get_web_host_lifecycle_state,
    refresh_web_host_after_file_load,
    shutdown_web_host,
    sync_web_host_lifecycle,
)
from .lifecycle.actions import start_web_runtime_helper, stop_web_runtime_helper_manually
from .lifecycle.activation import (
    HostActivationToken,
    activate_web_host,
    deactivate_web_host,
    get_web_host_activation_token,
    web_host_activation_failed,
)
from .lifecycle.warmup import (
    BlenderWebHostRuntimeWarmupBackend,
    WebHostRuntimeWarmupBackend,
    WebHostRuntimeWarmupOptions,
    WebHostRuntimeWarmupResult,
    WebHostRuntimeWarmupState,
    get_web_host_runtime_warmup_state,
    mark_web_host_runtime_manual_stop,
    refresh_web_host_runtime_policy_after_file_load,
)
from .window.browser import (
    GatewayWebHostBrowserPort,
    WebHostBrowserPort,
)
from .window.placement import (
    WebHostPlacementRect,
    WebWindowPlacementLike,
    WebWindowPlacementReason,
    WebWindowPlacementResult,
    resolve_web_window_placement,
)
from .window.registry import (
    WebHostAreaKey,
    WebWindowRecord,
    WebWindowRegistry,
    clear_web_window_records,
    get_web_window_registry,
)
from .window.session_plan import WebWindowSessionPlan, plan_web_window_session
from .window.visible_session import (
    GatewayWebVisibleSessionPort,
    WebVisibleSessionPort,
    WebWindowOpenResult,
    ensure_web_window_record_ready,
    open_web_window_session,
)

__all__ = [
    "BlenderWebHostEventBackend",
    "BlenderWebHostLoopBackend",
    "BlenderWebHostRuntimeWarmupBackend",
    "HostActivationToken",
    "GatewayWebHostBrowserPort",
    "GatewayWebHostIMEPort",
    "GatewayWebHostKeyboardPort",
    "GatewayWebHostLoopPort",
    "GatewayWebHostPointerPort",
    "GatewayWebVisibleSessionPort",
    "WebHostAreaKey",
    "WebHostBrowserPort",
    "WebHostDrawLoopState",
    "WebHostEventBackend",
    "WebHostEventAreaPoint",
    "WebHostIMECandidateRect",
    "ExternalFileDropTarget",
    "ExternalFileImportResult",
    "WebHostIMEDispatchResult",
    "WebHostIMEProbeResult",
    "WebHostIMEPort",
    "WebHostKeyboardDispatchResult",
    "WebHostKeyboardLedger",
    "WebHostKeyboardPort",
    "WebHostDrawLoopTick",
    "WebHostLoopBackend",
    "WebHostLoopPort",
    "WebHostLifecycleHookState",
    "WebHostLifecycleIntent",
    "WebHostLifecycleResult",
    "WebHostPlacementRect",
    "WebHostPointerDispatchResult",
    "WebHostPointerEvent",
    "WebHostPointerEventKind",
    "WebHostPointerHit",
    "WebHostPointerPort",
    "WebHostPointerState",
    "WebHostPumpResult",
    "WebHostRuntimeWarmupBackend",
    "WebHostRuntimeWarmupOptions",
    "WebHostRuntimeWarmupResult",
    "WebHostRuntimeWarmupState",
    "WebVisibleSessionPort",
    "WebWindowOpenResult",
    "WebWindowPlacementLike",
    "WebWindowPlacementReason",
    "WebWindowPlacementResult",
    "WebWindowRecord",
    "WebWindowRegistry",
    "WebWindowSessionPlan",
    "activate_web_host",
    "blur_web_host_window_focus",
    "clear_web_window_records",
    "close_web_window",
    "commit_web_host_ime_text",
    "discard_web_host_pointer_record",
    "dispatch_web_host_blender_event",
    "dispatch_external_file_import",
    "dispatch_web_host_ime_command",
    "dispatch_web_host_keyboard_event",
    "dispatch_web_host_pointer_event",
    "deactivate_web_host",
    "draw_web_host_area",
    "ensure_web_host_event_bridge_for_window",
    "flush_all_web_host_keyboard_ledgers",
    "flush_web_host_keyboard_ledger",
    "external_file_drop_target_at_area_point",
    "ensure_web_window_record_ready",
    "flush_buffered_external_file_imports",
    "record_accepts_external_file_drop",
    "get_web_host_activation_token",
    "get_web_host_keyboard_ledger",
    "get_web_host_runtime_warmup_state",
    "get_web_host_lifecycle_state",
    "get_web_host_draw_loop_state",
    "get_web_host_pointer_state",
    "get_web_window_registry",
    "hit_test_web_host_pointer",
    "mark_web_host_runtime_manual_stop",
    "open_web_window_session",
    "pump_web_host_events",
    "refresh_web_host_ime_candidate_rect",
    "refresh_web_host_after_file_load",
    "refresh_web_host_runtime_policy_after_file_load",
    "plan_web_window_session",
    "raise_web_host_draw_layer",
    "register_web_host_draw_loop",
    "reset_web_host_pointer_state",
    "resolve_web_window_placement",
    "shutdown_web_host",
    "set_web_host_ime_composition",
    "start_web_runtime_helper",
    "stop_web_runtime_helper_manually",
    "sync_web_host_lifecycle",
    "unregister_web_host_draw_loop",
    "web_host_activation_failed",
]
