"""Lazy runtime operation gateway for host, provider, and examples."""

from __future__ import annotations

from importlib import import_module

_HELPER_EXPORTS = frozenset(
    {
        "activate_frame_broker",
        "clear_host_web_runtime_policy",
        "get_helper_status",
        "invalidate_availability_cache",
        "stop_frame_broker",
        "get_web_runtime",
        "prepare_for_file_switch",
        "set_host_web_runtime_policy",
        "start_helper",
        "stop_helper",
        "teardown",
    }
)
_SESSION_EXPORTS = frozenset(
    {
        "browser_operation",
        "close_session",
        "create_session",
        "create_visible_session",
        "dispatch_ime_input",
        "dispatch_keyboard_input",
        "dispatch_pointer_input",
        "draw_visible_sessions",
        "draw_visible_session_results",
        "get_draw_diagnostics",
        "get_session",
        "get_session_summary",
        "list_active_sessions",
        "list_sessions",
        "pump_webui_messages",
        "read_ime_viewport_rect",
        "request_ime_viewport_rect_probe",
        "update_visible_session_geometry",
    }
)
_SOURCE_EXPORTS = frozenset(
    {
        "clear_window_source",
        "create_window_source",
        "create_window_source_plan",
        "normalize_browser_navigation_url",
        "register_web_resource_root",
        "validate_browser_navigation_url",
        "validate_web_source",
        "validate_window_size",
    }
)

# Operation names are owned here as two frozensets keyed by backing module.
# ``__all__`` is derived from their union so the gateway stays the single
# source of truth for the runtime operation surface.
__all__ = tuple(sorted(_HELPER_EXPORTS | _SESSION_EXPORTS | _SOURCE_EXPORTS))


def __getattr__(name: str) -> object:
    if name in _HELPER_EXPORTS:
        module = import_module(f"{__name__}.helper")
        value = getattr(module, name)
        globals()[name] = value
        return value
    if name in _SESSION_EXPORTS:
        module = import_module(f"{__name__}.sessions")
        value = getattr(module, name)
        globals()[name] = value
        return value
    if name in _SOURCE_EXPORTS:
        module = import_module(f"{__name__}.source")
        value = getattr(module, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
