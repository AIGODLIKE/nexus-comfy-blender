"""Formal Web host shutdown and inactive-window lifecycle."""

from __future__ import annotations

from .runtime import (
    WebHostLifecycleHookState,
    WebHostLifecycleIntent,
    WebHostLifecycleResult,
    close_web_window,
    get_web_host_lifecycle_state,
    install_web_host_lifecycle_hooks,
    refresh_web_host_after_file_load,
    shutdown_web_host,
    sync_web_host_lifecycle,
    uninstall_web_host_lifecycle_hooks,
)

__all__ = [
    "WebHostLifecycleHookState",
    "WebHostLifecycleIntent",
    "WebHostLifecycleResult",
    "close_web_window",
    "get_web_host_lifecycle_state",
    "install_web_host_lifecycle_hooks",
    "refresh_web_host_after_file_load",
    "shutdown_web_host",
    "sync_web_host_lifecycle",
    "uninstall_web_host_lifecycle_hooks",
]
