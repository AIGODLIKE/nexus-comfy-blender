"""Lazy access helpers for WebRuntime gateway operations."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from ...contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ...contracts.session import WebDrawDiagnosticsSnapshot, WebSessionSummary

if TYPE_CHECKING:
    from ..manager import WebRuntimeLike


class RuntimeManagerModule(Protocol):
    """Runtime-resolution accessors of ``runtime.manager`` used by the gateway.

    The per-operation surface is no longer mirrored here: callers resolve the
    shared runtime through ``runtime()`` and invoke the operation directly on
    the returned ``WebRuntimeLike``.
    """

    def get_web_runtime(self) -> WebRuntimeLike: ...

    def get_existing_web_runtime(self) -> WebRuntimeLike | None: ...


_GATEWAY_PACKAGE_SUFFIX = ".gateway"


def _runtime_manager_module_name() -> str:
    # derive the sibling `runtime.manager` module name from the current package
    # so the heavy manager module is resolved lazily at call time instead of at
    # gateway import time, keeping the gateway entry point light to import.
    package_name = __package__ or __name__.rsplit(".", 1)[0]
    if package_name.endswith(_GATEWAY_PACKAGE_SUFFIX):
        return f"{package_name[: -len(_GATEWAY_PACKAGE_SUFFIX)]}.manager"
    return f"{package_name.rsplit('.', 1)[0]}.manager"


def web_root() -> Path:
    """Return the Nexus Web package root used by runtime operations."""

    return Path(__file__).resolve().parents[2]


def manager() -> RuntimeManagerModule:
    """Import and return the runtime manager module."""

    from .. import manager as runtime_manager

    return cast(RuntimeManagerModule, runtime_manager)


def runtime() -> WebRuntimeLike:
    """Return the shared WebRuntime, creating it when necessary."""

    return manager().get_web_runtime()


def manager_if_loaded() -> RuntimeManagerModule | None:
    """Return the runtime manager module only when it is already loaded."""

    module = sys.modules.get(_runtime_manager_module_name())
    if module is None:
        return None
    return cast(RuntimeManagerModule, module)


def existing_runtime_if_loaded() -> WebRuntimeLike | None:
    """Return the shared runtime only when the manager and runtime already exist."""

    runtime_manager = manager_if_loaded()
    if runtime_manager is None:
        return None
    return runtime_manager.get_existing_web_runtime()


def runtime_unavailable_helper_info(error: RuntimeError) -> WebHelperProcessInfo:
    """Represent runtime construction failure as helper diagnostics."""

    return WebHelperProcessInfo(
        status=WebHelperStatus.START_FAILED,
        pid=None,
        executable=None,
        working_dir=None,
        data_root=None,
        started_at_monotonic=None,
        last_exit_code=None,
        restart_count=0,
        message=str(error),
    )


def runtime_not_created_helper_info() -> WebHelperProcessInfo:
    """Represent an absent shared runtime as a stopped helper."""

    return WebHelperProcessInfo(
        status=WebHelperStatus.STOPPED,
        pid=None,
        executable=None,
        working_dir=None,
        data_root=None,
        started_at_monotonic=None,
        last_exit_code=None,
        restart_count=0,
        message="WebRuntime has not been created.",
    )


def empty_session_summary() -> WebSessionSummary:
    """Return a no-create session summary."""

    return WebSessionSummary(
        sessions=(),
        max_slots=0,
        active_count=0,
        occupied_slots=0,
        message="WebRuntime has not been created.",
    )


def empty_draw_diagnostics() -> WebDrawDiagnosticsSnapshot:
    """Return a no-create draw diagnostics snapshot."""

    return WebDrawDiagnosticsSnapshot(sessions=(), latest_session_id=None)


__all__ = [
    "RuntimeManagerModule",
    "empty_draw_diagnostics",
    "empty_session_summary",
    "existing_runtime_if_loaded",
    "manager",
    "manager_if_loaded",
    "runtime",
    "runtime_not_created_helper_info",
    "runtime_unavailable_helper_info",
    "web_root",
]
