"""Blender app handler registration for Web host lifecycle cleanup."""

from __future__ import annotations

from collections.abc import Callable

from ...contracts.errors import report_exception
from ...provider import mark_extension_exiting
from ..draw_loop import BlenderWebHostLoopBackend, WebHostLoopBackend, WebHostLoopPort
from ..window.registry import WebWindowRegistry
from . import runtime as _lifecycle


def install_web_host_lifecycle_hooks(
    *,
    backend: WebHostLoopBackend | None = None,
    runtime: WebHostLoopPort | None = None,
    registry: WebWindowRegistry | None = None,
    state: _lifecycle.WebHostLifecycleHookState | None = None,
) -> _lifecycle.WebHostLifecycleHookState:
    """Install Blender file-switch and exit hooks for formal Web host cleanup."""

    active_state = _lifecycle.web_host_lifecycle_state_for_process(state)
    previous_backend = active_state.backend
    previous_runtime = active_state.runtime
    previous_registry = active_state.registry
    active_backend = _backend(active_state, backend)
    active_state.runtime = runtime
    active_state.registry = registry
    installed: list[tuple[str, Callable[..., None], str]] = []
    try:
        _install_missing_app_handlers(active_backend, active_state, installed)
    except RuntimeError:
        cleanup_errors = _remove_app_handlers(active_backend, active_state, tuple(reversed(installed)))
        for index, cleanup_error in enumerate(cleanup_errors):
            report_exception(
                "WebHostLifecycle",
                cleanup_error,
                "Lifecycle hook installation rollback remains incomplete.",
                throttle_key=f"WebHostLifecycle:install_rollback:{index}",
            )
        if not cleanup_errors:
            active_state.backend = previous_backend
            active_state.runtime = previous_runtime
            active_state.registry = previous_registry
        raise
    return active_state


def _install_missing_app_handlers(
    backend: WebHostLoopBackend,
    state: _lifecycle.WebHostLifecycleHookState,
    installed: list[tuple[str, Callable[..., None], str]],
) -> None:
    callbacks = _lifecycle_callbacks(state)
    stages = (
        ("load_pre", "load_pre_handler", True),
        ("load_post", "load_post_handler", True),
        ("load_post_fail", "load_post_fail_handler", True),
        ("exit_pre", "exit_pre_handler", False),
    )
    for handler_name, field_name, required in stages:
        if getattr(state, field_name) is not None:
            continue
        handler = _install_app_handler(
            backend,
            handler_name,
            callbacks[handler_name],
            required=required,
        )
        if handler is None:
            continue
        setattr(state, field_name, handler)
        installed.append((handler_name, handler, field_name))


def _lifecycle_callbacks(
    state: _lifecycle.WebHostLifecycleHookState,
) -> dict[str, Callable[..., None]]:
    def on_load_pre(*_args: object) -> None:
        _lifecycle.shutdown_web_host(
            reason="file_load",
            intent=_lifecycle.WebHostLifecycleIntent.FILE_SWITCH,
            registry=state.registry,
            runtime=state.runtime,
            loop_backend=state.backend,
            lifecycle_state=state,
        )

    def on_load_post(*_args: object) -> None:
        _lifecycle.refresh_web_host_after_file_load(
            reason="file_load_post",
            failed=False,
            lifecycle_state=state,
        )

    def on_load_post_fail(*_args: object) -> None:
        _lifecycle.refresh_web_host_after_file_load(
            reason="file_load_failed",
            failed=True,
            lifecycle_state=state,
        )

    def on_exit_pre(*_args: object) -> None:
        mark_extension_exiting()
        _lifecycle.shutdown_web_host(
            reason="extension_exit",
            intent=_lifecycle.WebHostLifecycleIntent.EXTENSION_EXIT,
            registry=state.registry,
            runtime=state.runtime,
            loop_backend=state.backend,
            lifecycle_state=state,
        )

    return {
        "load_pre": on_load_pre,
        "load_post": on_load_post,
        "load_post_fail": on_load_post_fail,
        "exit_pre": on_exit_pre,
    }


def uninstall_web_host_lifecycle_hooks(
    *,
    backend: WebHostLoopBackend | None = None,
    state: _lifecycle.WebHostLifecycleHookState | None = None,
) -> _lifecycle.WebHostLifecycleHookState:
    """Remove Blender lifecycle hooks installed by the formal Web host."""

    active_state = _lifecycle.web_host_lifecycle_state_for_process(state)
    active_backend = _backend(active_state, backend)
    handlers = tuple(
        item
        for item in (
            _handler_entry("exit_pre", active_state.exit_pre_handler, "exit_pre_handler"),
            _handler_entry("load_post_fail", active_state.load_post_fail_handler, "load_post_fail_handler"),
            _handler_entry("load_post", active_state.load_post_handler, "load_post_handler"),
            _handler_entry("load_pre", active_state.load_pre_handler, "load_pre_handler"),
        )
        if item is not None
    )
    cleanup_errors = _remove_app_handlers(active_backend, active_state, handlers)
    if cleanup_errors:
        for index, cleanup_error in enumerate(cleanup_errors[1:], start=1):
            report_exception(
                "WebHostLifecycle",
                cleanup_error,
                "Additional lifecycle hook cleanup failed.",
                throttle_key=f"WebHostLifecycle:uninstall:{index}",
            )
        raise cleanup_errors[0]
    active_state.backend = None
    active_state.runtime = None
    active_state.registry = None
    return active_state


def _install_app_handler(
    backend: WebHostLoopBackend,
    handler_name: str,
    callback: Callable[..., None],
    *,
    required: bool,
) -> Callable[..., None] | None:
    installed = backend.append_app_handler(handler_name, callback, persistent=True)
    if installed is None and required:
        raise RuntimeError(f"Blender app handler is unavailable: {handler_name}.")
    return installed


def _handler_entry(
    handler_name: str,
    callback: Callable[..., None] | None,
    field_name: str,
) -> tuple[str, Callable[..., None], str] | None:
    if callback is None:
        return None
    return (handler_name, callback, field_name)


def _remove_app_handlers(
    backend: WebHostLoopBackend,
    state: _lifecycle.WebHostLifecycleHookState,
    handlers: tuple[tuple[str, Callable[..., None], str], ...],
) -> tuple[RuntimeError, ...]:
    errors: list[RuntimeError] = []
    for handler_name, callback, field_name in handlers:
        try:
            backend.remove_app_handler(handler_name, callback)
        except RuntimeError as exc:
            errors.append(exc)
            continue
        setattr(state, field_name, None)
    return tuple(errors)


def _backend(
    state: _lifecycle.WebHostLifecycleHookState,
    candidate: WebHostLoopBackend | None,
) -> WebHostLoopBackend:
    if candidate is not None:
        state.backend = candidate
        return candidate
    if state.backend is not None:
        return state.backend
    state.backend = BlenderWebHostLoopBackend()
    return state.backend


__all__ = [
    "install_web_host_lifecycle_hooks",
    "uninstall_web_host_lifecycle_hooks",
]
