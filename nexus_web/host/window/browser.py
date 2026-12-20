"""Formal Web host browser-control boundary."""

from __future__ import annotations

from typing import Protocol

from ...contracts.browser import WebBrowserOperation, WebBrowserOperationKind
from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.session import WebSessionInfo
from ..input.cleanup import WebHostInputDependencies, settle_web_host_record_input
from .registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry


class WebHostBrowserPort(Protocol):
    """Runtime operations needed by formal Web host browser controls."""

    def browser_operation(self, operation: WebBrowserOperation) -> WebSessionInfo: ...


class GatewayWebHostBrowserPort:
    """Default browser-control port backed by ``nexus_web.runtime.gateway``."""

    def browser_operation(self, operation: WebBrowserOperation) -> WebSessionInfo:
        from ...runtime.gateway.sessions import browser_operation

        return browser_operation(operation)


_DOCUMENT_REPLACING_OPERATION_KINDS = frozenset(
    {
        WebBrowserOperationKind.NAVIGATE,
        WebBrowserOperationKind.BACK,
        WebBrowserOperationKind.FORWARD,
        WebBrowserOperationKind.RELOAD,
        WebBrowserOperationKind.RELOAD_IGNORE_CACHE,
    }
)
_GUARDED_OPERATION_KINDS = frozenset(
    {
        WebBrowserOperationKind.STATE,
        WebBrowserOperationKind.STOP,
    }
)


def dispatch_web_host_browser_operation(
    operation: WebBrowserOperation,
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostBrowserPort | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebSessionInfo:
    """Dispatch one browser operation through the formal Web host boundary."""

    if operation.kind in _DOCUMENT_REPLACING_OPERATION_KINDS:
        return _document_replacing_browser_operation(
            operation,
            registry=registry,
            runtime=runtime,
            input_dependencies=input_dependencies,
        )
    if operation.kind in _GUARDED_OPERATION_KINDS:
        return _guarded_browser_operation(
            operation,
            registry=registry,
            runtime=runtime,
        )
    raise WebSessionError(
        WebSessionErrorCode.INVALID_SESSION_REQUEST,
        f"Unsupported Web host browser operation kind: {operation.kind}.",
    )


def reload_web_host_browser_ignore_cache(
    *,
    plugin_id: str,
    window_key: str,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostBrowserPort | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebSessionInfo:
    """Reload one local Web host window while bypassing browser cache."""

    return _reload_web_host_browser(
        plugin_id=plugin_id,
        window_key=window_key,
        kind=WebBrowserOperationKind.RELOAD_IGNORE_CACHE,
        registry=registry,
        runtime=runtime,
        input_dependencies=input_dependencies,
    )


def _reload_web_host_browser(
    *,
    plugin_id: str,
    window_key: str,
    kind: WebBrowserOperationKind,
    registry: WebWindowRegistry | None,
    runtime: WebHostBrowserPort | None,
    input_dependencies: WebHostInputDependencies | None,
) -> WebSessionInfo:
    return dispatch_web_host_browser_operation(
        WebBrowserOperation(plugin_id=plugin_id, window_key=window_key, kind=kind),
        registry=registry,
        runtime=runtime,
        input_dependencies=input_dependencies,
    )


def _guarded_browser_operation(
    operation: WebBrowserOperation,
    *,
    registry: WebWindowRegistry | None,
    runtime: WebHostBrowserPort | None,
) -> WebSessionInfo:
    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostBrowserPort() if runtime is None else runtime
    record = _require_bound_record(active_registry, plugin_id=operation.plugin_id, window_key=operation.window_key)
    session = active_runtime.browser_operation(operation)
    if session.session_id != record.session_id:
        raise WebSessionError(
            WebSessionErrorCode.BROWSER_SESSION_MISMATCH,
            f"Browser control target changed unexpectedly: {operation.plugin_id}/{operation.window_key}.",
        )
    return session


def _document_replacing_browser_operation(
    operation: WebBrowserOperation,
    *,
    registry: WebWindowRegistry | None,
    runtime: WebHostBrowserPort | None,
    input_dependencies: WebHostInputDependencies | None,
) -> WebSessionInfo:
    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostBrowserPort() if runtime is None else runtime
    record = _require_bound_record(
        active_registry,
        plugin_id=operation.plugin_id,
        window_key=operation.window_key,
    )
    dependencies = WebHostInputDependencies() if input_dependencies is None else input_dependencies
    settle_web_host_record_input(
        record,
        registry=active_registry,
        pointer_runtime=dependencies.pointer_runtime,
        state=dependencies.pointer_state,
        keyboard_runtime=dependencies.keyboard_runtime,
        keyboard_ledger=dependencies.keyboard_ledger,
        preserve_focus=True,
    )
    session = active_runtime.browser_operation(operation)
    if session.session_id != record.session_id:
        raise WebSessionError(
            WebSessionErrorCode.BROWSER_SESSION_MISMATCH,
            f"Browser control target changed unexpectedly: {operation.plugin_id}/{operation.window_key}.",
        )
    return session


def _require_bound_record(
    registry: WebWindowRegistry,
    *,
    plugin_id: str,
    window_key: str,
) -> WebWindowRecord:
    record = registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_NOT_REGISTERED,
            f"WebWindow is not registered: {plugin_id}/{window_key}.",
        )
    if record.session_id is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING,
            f"WebWindow has no active session: {plugin_id}/{window_key}.",
        )
    return record


__all__ = [
    "GatewayWebHostBrowserPort",
    "WebHostBrowserPort",
    "dispatch_web_host_browser_operation",
]
