"""Formal Web host shutdown and inactive-window lifecycle."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from ...contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ...contracts.errors import RECOVERABLE_EXCEPTIONS, WebSessionError, ignore_exception
from ...contracts.session import _TERMINAL_SESSION_STATUSES
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from ..draw_loop import (
    BlenderWebHostLoopBackend,
    GatewayWebHostLoopPort,
    WebHostDrawLoopState,
    WebHostLoopBackend,
    WebHostLoopPort,
    get_web_host_draw_loop_state,
    tag_closed_record_areas_redraw,
    unregister_web_host_draw_loop,
)
from ..draw_loop.registration import needs_background_loop, resume_draw_loop_after_file_load
from ..input.cleanup import (
    WebHostInputDependencies,
    invalidate_web_host_record_input,
    reset_all_web_host_input,
    settle_web_host_record_input,
)
from ..window.auto_reload import uninstall_web_host_auto_reload_watcher
from ..window.display_refresh import uninstall_web_host_display_refresh_watcher
from ..window.display_scale import uninstall_web_host_display_scale_watcher
from ..window.fill_layout import uninstall_web_host_fill_layout_watcher
from ..window.registry import (
    WebHostAreaKey,
    WebWindowRecord,
    WebWindowRegistry,
    clear_record_source,
    get_web_window_registry,
    registered_session_ids,
)
from ..window.titlebar_recovery import uninstall_web_host_titlebar_recovery_watcher

_HOST_NAMESPACE = shared_namespace("host")
_LIFECYCLE_STATE_NAME = "lifecycle"
_LifecycleHandler = Callable[..., None]


class WebHostLifecycleIntent(StrEnum):
    """Explicit host lifecycle intent."""

    FILE_SWITCH = "file_switch"
    FILE_SWITCH_POST = "file_switch_post"
    FILE_SWITCH_FAILED = "file_switch_failed"
    HOST_RECORDS_ONLY = "host_records_only"
    EXTENSION_EXIT = "extension_exit"
    MANUAL_STOP_HELPER = "manual_stop_helper"


@dataclass(frozen=True, slots=True)
class WebHostLifecycleResult:
    """Summary of one host lifecycle cleanup pass."""

    reason: str
    intent: WebHostLifecycleIntent = WebHostLifecycleIntent.HOST_RECORDS_ONLY
    closed_records: tuple[WebWindowRecord, ...] = ()
    closed_session_ids: tuple[str, ...] = ()
    detached_records: tuple[WebWindowRecord, ...] = ()
    failed_session_ids: tuple[str, ...] = ()
    runtime_action: str = "none"
    helper_preserved: bool = True
    helper_reset_requested: bool = False
    teardown_requested: bool = False
    teardown_failed: bool = False


@dataclass(slots=True)
class WebHostLifecycleHookState:
    """Process-shared Blender lifecycle hook state for the formal Web host."""

    load_pre_handler: _LifecycleHandler | None = None
    load_post_handler: _LifecycleHandler | None = None
    load_post_fail_handler: _LifecycleHandler | None = None
    exit_pre_handler: _LifecycleHandler | None = None
    backend: WebHostLoopBackend | None = None
    runtime: WebHostLoopPort | None = None
    registry: WebWindowRegistry | None = None
    shutdown_in_progress: bool = False
    last_result: WebHostLifecycleResult | None = None


def get_web_host_lifecycle_state() -> WebHostLifecycleHookState:
    """Return the process-shared Web host lifecycle state."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_LIFECYCLE_STATE_NAME,
            state_kind="host.lifecycle",
            state_abi=1,
            factory=WebHostLifecycleHookState,
        ),
    )
    if isinstance(raw, WebHostLifecycleHookState):
        return raw
    raise RuntimeError("Nexus Web host lifecycle state slot is invalid.")


def close_web_window(
    *,
    plugin_id: str,
    window_key: str,
    reason: str = "window_close",
    registry: WebWindowRegistry | None = None,
    runtime: WebHostLoopPort | None = None,
    loop_backend: WebHostLoopBackend | None = None,
    draw_loop_state: WebHostDrawLoopState | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebHostLifecycleResult:
    """Close one registered Web window and release its visible session."""

    active_registry = get_web_window_registry() if registry is None else registry
    record = active_registry.get(plugin_id=plugin_id, window_key=window_key)
    if record is None:
        result = WebHostLifecycleResult(reason=reason)
    else:
        result = _close_records(
            (record,),
            reason=reason,
            registry=active_registry,
            runtime=GatewayWebHostLoopPort() if runtime is None else runtime,
            input_dependencies=input_dependencies,
        )
        _unregister_loop_if_idle(active_registry, backend=loop_backend, draw_loop_state=draw_loop_state)
        _reconcile_event_operator_records(active_registry)
    _remember_result(result)
    return result


def sync_web_host_lifecycle(
    *,
    reason: str = "lifecycle_sync",
    registry: WebWindowRegistry | None = None,
    runtime: WebHostLoopPort | None = None,
    backend: WebHostLoopBackend | None = None,
    live_area_keys: tuple[WebHostAreaKey, ...] | None = None,
    unregister_loop: bool = True,
    draw_loop_state: WebHostDrawLoopState | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebHostLifecycleResult:
    """Close records whose Area vanished and detach records whose session ended."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebHostLoopPort() if runtime is None else runtime
    active_backend = BlenderWebHostLoopBackend() if backend is None else backend
    if live_area_keys is None:
        from ..window.area_lifecycle import reconcile_current_web_host_area_layout

        layout = reconcile_current_web_host_area_layout(
            registry=active_registry, backend=active_backend, input_dependencies=input_dependencies
        )
        stale = layout.stale_records
    else:
        records = active_registry.list_records()
        live_keys = frozenset(live_area_keys)
        stale = tuple(record for record in records if record.area_key is not None and record.area_key not in live_keys)
    result = _close_records(
        stale,
        reason=reason,
        registry=active_registry,
        runtime=active_runtime,
        input_dependencies=input_dependencies,
    )
    detached = _detach_inactive_session_records(
        registry=active_registry,
        runtime=active_runtime,
        reason=reason,
        input_dependencies=input_dependencies,
    )
    result = _merge_results(result, detached)
    if unregister_loop:
        _unregister_loop_if_idle(active_registry, backend=active_backend, draw_loop_state=draw_loop_state)
    _reconcile_event_operator_records(active_registry)
    _remember_result(result)
    return result


def shutdown_web_host(
    *,
    reason: str = "host_shutdown",
    intent: WebHostLifecycleIntent = WebHostLifecycleIntent.EXTENSION_EXIT,
    registry: WebWindowRegistry | None = None,
    runtime: WebHostLoopPort | None = None,
    loop_backend: WebHostLoopBackend | None = None,
    draw_loop_state: WebHostDrawLoopState | None = None,
    lifecycle_state: WebHostLifecycleHookState | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebHostLifecycleResult:
    """Close host windows, unregister draw-loop state, and apply the requested runtime intent."""

    active_state = web_host_lifecycle_state_for_process(lifecycle_state)
    # Blender handlers can re-enter shutdown via load_pre or manual stop.
    if active_state.shutdown_in_progress:
        result = WebHostLifecycleResult(reason=reason, intent=intent)
        active_state.last_result = result
        return result
    active_state.shutdown_in_progress = True
    try:
        from ...backend import invalidate_web_host_event_operator_windows

        invalidate_web_host_event_operator_windows()
        active_registry = get_web_window_registry() if registry is None else registry
        active_runtime = GatewayWebHostLoopPort() if runtime is None else runtime
        dependencies = WebHostInputDependencies() if input_dependencies is None else input_dependencies
        _unregister_loop(backend=loop_backend, draw_loop_state=draw_loop_state)
        reset_all_web_host_input(
            registry=active_registry,
            state=dependencies.pointer_state,
            keyboard_ledger=dependencies.keyboard_ledger,
        )
        result = _close_records(
            active_registry.list_records(),
            reason=reason,
            registry=active_registry,
            runtime=active_runtime,
            close_sessions=intent != WebHostLifecycleIntent.FILE_SWITCH,
            input_dependencies=dependencies,
            settle_input=False,
        )
        _reconcile_event_operator_records(active_registry)
        runtime_action = "none"
        helper_preserved = True
        helper_reset_requested = False
        teardown_requested = False
        teardown_failed = False
        if intent == WebHostLifecycleIntent.FILE_SWITCH:
            helper_reset_requested = True
            helper = _prepare_runtime_for_file_switch(active_runtime)
            runtime_action = "file_switch"
            helper_preserved = helper.status == WebHelperStatus.RUNNING
            if helper.status not in {WebHelperStatus.RUNNING, WebHelperStatus.STOPPED}:
                teardown_requested = True
                teardown_failed = _teardown_runtime(active_runtime)
                helper_preserved = False
        elif intent in {WebHostLifecycleIntent.EXTENSION_EXIT, WebHostLifecycleIntent.MANUAL_STOP_HELPER}:
            runtime_action = "teardown"
            teardown_requested = True
            helper_preserved = False
            teardown_failed = _teardown_runtime(active_runtime)
        result = WebHostLifecycleResult(
            reason=result.reason,
            intent=intent,
            closed_records=result.closed_records,
            closed_session_ids=result.closed_session_ids,
            detached_records=result.detached_records,
            failed_session_ids=result.failed_session_ids,
            runtime_action=runtime_action,
            helper_preserved=helper_preserved,
            helper_reset_requested=helper_reset_requested,
            teardown_requested=teardown_requested,
            teardown_failed=teardown_failed,
        )
        active_state.last_result = result
        return result
    finally:
        active_state.shutdown_in_progress = False


def install_web_host_lifecycle_hooks(
    *,
    backend: WebHostLoopBackend | None = None,
    runtime: WebHostLoopPort | None = None,
    registry: WebWindowRegistry | None = None,
    state: WebHostLifecycleHookState | None = None,
) -> WebHostLifecycleHookState:
    """Install Blender file-switch and exit hooks for formal Web host cleanup."""

    from .hooks import install_web_host_lifecycle_hooks as _install_hooks

    return _install_hooks(backend=backend, runtime=runtime, registry=registry, state=state)


def uninstall_web_host_lifecycle_hooks(
    *,
    backend: WebHostLoopBackend | None = None,
    state: WebHostLifecycleHookState | None = None,
) -> WebHostLifecycleHookState:
    """Remove Blender lifecycle hooks installed by the formal Web host."""

    from .hooks import uninstall_web_host_lifecycle_hooks as _uninstall_hooks

    return _uninstall_hooks(backend=backend, state=state)


def refresh_web_host_after_file_load(
    *,
    reason: str = "file_load_post",
    failed: bool = False,
    lifecycle_state: WebHostLifecycleHookState | None = None,
) -> WebHostLifecycleResult:
    """Restore process-level host policy after Blender finishes a file load."""

    active_state = web_host_lifecycle_state_for_process(lifecycle_state)
    intent = WebHostLifecycleIntent.FILE_SWITCH_FAILED if failed else WebHostLifecycleIntent.FILE_SWITCH_POST
    try:
        from ..input.events.activation import refresh_web_host_event_bridge_after_file_load

        refresh_web_host_event_bridge_after_file_load()
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to restore Web event wiring after file load",
            throttle_key="WebHostLifecycle:file_load_event_wiring",
        )
    try:
        from .warmup import refresh_web_host_runtime_policy_after_file_load

        refresh_web_host_runtime_policy_after_file_load(
            schedule_start=_should_schedule_file_load_warmup(active_state),
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to refresh Web host runtime policy after file load",
            throttle_key="WebHostLifecycle:file_load_policy_refresh",
        )
    try:
        resume_draw_loop_after_file_load(
            backend=active_state.backend, runtime=active_state.runtime, registry=active_state.registry
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to restore the Web draw loop after file load",
            throttle_key="WebHostLifecycle:file_load_draw_loop",
        )
    result = WebHostLifecycleResult(reason=reason, intent=intent, runtime_action="policy_refresh")
    active_state.last_result = result
    return result


def _should_schedule_file_load_warmup(state: WebHostLifecycleHookState) -> bool:
    last_result = state.last_result
    # Restart only when file_switch actually stopped the helper.
    if last_result is None or last_result.intent != WebHostLifecycleIntent.FILE_SWITCH:
        return False
    return not last_result.helper_preserved or last_result.teardown_requested


def _prepare_runtime_for_file_switch(runtime: WebHostLoopPort) -> WebHelperProcessInfo:
    try:
        return runtime.prepare_for_file_switch()
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to prepare Web host runtime for file switch",
            throttle_key="WebHostLifecycle:file_switch_runtime",
        )
        return WebHelperProcessInfo(
            status=WebHelperStatus.START_FAILED,
            pid=None,
            executable=None,
            working_dir=None,
            data_root=None,
            started_at_monotonic=None,
            last_exit_code=None,
            restart_count=0,
            message=str(exc),
        )


def _teardown_runtime(runtime: WebHostLoopPort) -> bool:
    try:
        runtime.teardown()
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to teardown Web host runtime",
            throttle_key="WebHostLifecycle:teardown",
        )
        return True
    return False


def _remove_record_and_clear_host_state(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry,
    dependencies: WebHostInputDependencies,
) -> WebWindowRecord | None:
    removed = registry.close(plugin_id=record.plugin_id, window_key=record.window_key)
    if removed is None:
        return None
    invalidate_web_host_record_input(
        removed,
        registry=registry,
        state=dependencies.pointer_state,
        keyboard_ledger=dependencies.keyboard_ledger,
    )
    clear_record_source(removed)
    return removed


def _close_records(
    records: Iterable[WebWindowRecord],
    *,
    reason: str,
    registry: WebWindowRegistry,
    runtime: WebHostLoopPort,
    close_sessions: bool = True,
    input_dependencies: WebHostInputDependencies | None = None,
    settle_input: bool = True,
) -> WebHostLifecycleResult:
    dependencies = WebHostInputDependencies() if input_dependencies is None else input_dependencies
    closed_records: list[WebWindowRecord] = []
    closed_session_ids: list[str] = []
    failed_session_ids: list[str] = []
    for record in tuple(records):
        current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
        if current is None:
            continue
        if current.session_id is None:
            removed = _remove_record_and_clear_host_state(current, registry=registry, dependencies=dependencies)
            if removed is not None:
                closed_records.append(removed)
            continue
        if settle_input:
            settle_web_host_record_input(
                current,
                registry=registry,
                pointer_runtime=dependencies.pointer_runtime,
                state=dependencies.pointer_state,
                keyboard_runtime=dependencies.keyboard_runtime,
                keyboard_ledger=dependencies.keyboard_ledger,
                preserve_focus=False,
            )
        if close_sessions:
            try:
                runtime.close_session(current.session_id)
            except (RuntimeError, WebSessionError) as exc:
                failed_session_ids.append(current.session_id)
                ignore_exception(
                    "WebHostLifecycle",
                    exc,
                    "failed to close Web host session",
                    throttle_key=f"WebHostLifecycle:close_session:{current.session_id}",
                )
                continue
        removed = _remove_record_and_clear_host_state(current, registry=registry, dependencies=dependencies)
        if removed is None:
            continue
        closed_records.append(removed)
        if close_sessions:
            closed_session_ids.append(current.session_id)
    tag_closed_record_areas_redraw(closed_records, backend=None)
    return WebHostLifecycleResult(
        reason=reason,
        closed_records=tuple(closed_records),
        closed_session_ids=tuple(closed_session_ids),
        failed_session_ids=tuple(failed_session_ids),
    )


def _detach_inactive_session_records(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostLoopPort,
    reason: str,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebHostLifecycleResult:
    dependencies = WebHostInputDependencies() if input_dependencies is None else input_dependencies
    session_ids = _inactive_session_ids(registry=registry, runtime=runtime)
    detached_records: list[WebWindowRecord] = []
    for record in registry.list_records():
        if record.session_id not in session_ids:
            continue
        removed = _remove_record_and_clear_host_state(record, registry=registry, dependencies=dependencies)
        if removed is not None:
            detached_records.append(removed)
    tag_closed_record_areas_redraw(detached_records, backend=None)
    return WebHostLifecycleResult(reason=reason, detached_records=tuple(detached_records))


def _inactive_session_ids(*, registry: WebWindowRegistry, runtime: WebHostLoopPort) -> frozenset[str]:
    registered = frozenset(record.session_id for record in registry.list_records() if record.session_id is not None)
    if not registered:
        return frozenset()
    try:
        sessions = runtime.list_active_sessions()
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to list active Web host sessions",
            throttle_key="WebHostLifecycle:list_active_sessions",
        )
        return frozenset()
    sessions_by_id = {session.session_id: session for session in sessions}
    inactive: set[str] = set()
    for session_id in registered:
        session = sessions_by_id.get(session_id)
        if session is None or session.status in _TERMINAL_SESSION_STATUSES:
            inactive.add(session_id)
    return frozenset(inactive)


def _merge_results(left: WebHostLifecycleResult, right: WebHostLifecycleResult) -> WebHostLifecycleResult:
    return WebHostLifecycleResult(
        reason=left.reason,
        intent=left.intent,
        closed_records=left.closed_records + right.closed_records,
        closed_session_ids=left.closed_session_ids + right.closed_session_ids,
        detached_records=left.detached_records + right.detached_records,
        failed_session_ids=left.failed_session_ids + right.failed_session_ids,
        runtime_action=left.runtime_action if left.runtime_action != "none" else right.runtime_action,
        helper_preserved=left.helper_preserved and right.helper_preserved,
        helper_reset_requested=left.helper_reset_requested or right.helper_reset_requested,
        teardown_requested=left.teardown_requested or right.teardown_requested,
        teardown_failed=left.teardown_failed or right.teardown_failed,
    )


def _unregister_loop_if_idle(
    registry: WebWindowRegistry,
    *,
    backend: WebHostLoopBackend | None,
    draw_loop_state: WebHostDrawLoopState | None,
) -> None:
    if registered_session_ids(registry):
        return
    if draw_loop_state is None:
        try:
            active_state = get_web_host_draw_loop_state()
        except RuntimeError:
            return
    else:
        active_state = draw_loop_state
    active_runtime = GatewayWebHostLoopPort() if active_state.runtime is None else active_state.runtime
    downloader_work = active_state.downloader.has_active_work if active_state.downloader is not None else None
    if not needs_background_loop(active_runtime, downloader_work):
        _unregister_loop(backend=backend, draw_loop_state=active_state)


def reconcile_web_host_runtime_records(
    registry: WebWindowRegistry,
    *,
    unregister_loop: bool,
    backend: WebHostLoopBackend | None = None,
    draw_loop_state: WebHostDrawLoopState | None = None,
) -> None:
    """Reconcile process entries after a record transaction changed membership."""

    if unregister_loop:
        _unregister_loop_if_idle(registry, backend=backend, draw_loop_state=draw_loop_state)
    _reconcile_event_operator_records(registry)


def _reconcile_event_operator_records(registry: WebWindowRegistry) -> None:
    from ...backend import reconcile_web_host_event_operator_windows

    window_pointers = {
        record.area_key.window_pointer
        for record in registry.list_records()
        if record.session_id is not None and record.area_key is not None
    }
    try:
        downloader = get_web_host_draw_loop_state().downloader
    except RuntimeError:
        downloader = None
    try:
        if downloader is not None and downloader.has_active_work():
            panel = downloader.panel_state()
            if panel is not None and panel.window_pointer > 0:
                window_pointers.add(panel.window_pointer)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to read runtime downloader activity while reconciling event operators",
            throttle_key="WebHostLifecycle:downloader_event_operator_reconcile",
        )
    try:
        reconcile_web_host_event_operator_windows(window_pointers)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to reconcile Web event operators after record lifecycle change",
            throttle_key="WebHostLifecycle:event_operator_reconcile",
        )


def _unregister_loop(
    *,
    backend: WebHostLoopBackend | None,
    draw_loop_state: WebHostDrawLoopState | None,
) -> None:
    uninstall_web_host_auto_reload_watcher()
    uninstall_web_host_display_refresh_watcher()
    uninstall_web_host_display_scale_watcher()
    uninstall_web_host_fill_layout_watcher()
    uninstall_web_host_titlebar_recovery_watcher()
    try:
        unregister_web_host_draw_loop(backend=backend, state=draw_loop_state)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "failed to unregister Web host draw loop",
            throttle_key="WebHostLifecycle:unregister_draw_loop",
        )


def _remember_result(result: WebHostLifecycleResult) -> None:
    get_web_host_lifecycle_state().last_result = result


def web_host_lifecycle_state_for_process(state: WebHostLifecycleHookState | None) -> WebHostLifecycleHookState:
    """Return the explicit test state or the process-shared lifecycle state."""

    return state if state is not None else get_web_host_lifecycle_state()


__all__ = [
    "WebHostLifecycleHookState",
    "WebHostLifecycleIntent",
    "WebHostLifecycleResult",
    "close_web_window",
    "get_web_host_lifecycle_state",
    "install_web_host_lifecycle_hooks",
    "refresh_web_host_after_file_load",
    "reconcile_web_host_runtime_records",
    "shutdown_web_host",
    "sync_web_host_lifecycle",
    "uninstall_web_host_lifecycle_hooks",
]
