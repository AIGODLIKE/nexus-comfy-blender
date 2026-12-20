"""Open formal Web window records through the Web visible-session port."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Protocol

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, WebSessionError, WebSessionErrorCode, ignore_exception
from ...contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo, WebSessionRequest
from ...contracts.window import WebWindowSize
from ..draw_loop import (
    WebHostDrawLoopState,
    WebHostLoopBackend,
    WebHostLoopPort,
    get_web_host_draw_loop_state,
    register_web_host_draw_loop,
)
from ..input.cleanup import (
    WebHostInputDependencies,
    invalidate_web_host_record_input,
    settle_web_host_record_input,
)
from ..input.events.activation import ensure_web_host_event_bridge_for_window
from ..lifecycle.runtime import reconcile_web_host_runtime_records
from .auto_reload import (
    discard_prepared_web_host_auto_reload,
    ensure_web_host_auto_reload_watcher,
    prepare_web_host_auto_reload,
)
from .display_refresh import ensure_web_host_display_refresh_watcher
from .display_scale import ensure_web_host_display_scale_watcher, set_web_window_scale_multiplier
from .layer_coordination import ensure_web_layer_on_top
from .placement import WebHostPlacementRect, WebWindowPlacementResult, resolve_web_window_placement
from .registry import WebWindowRecord, WebWindowRegistry, clear_record_source, get_web_window_registry
from .session_plan import WebWindowSessionPlan
from .titlebar_recovery import (
    ensure_web_host_titlebar_recovery_watcher,
    has_horizontal_recovery,
    recover_record_position,
    resize_container_for_area,
)


class WebVisibleSessionPort(Protocol):
    """Small port used by the formal Web host."""

    def create_visible_session(self, request: WebSessionRequest) -> WebSessionInfo: ...

    def close_session(self, session_id: str) -> WebSessionInfo: ...


class GatewayWebVisibleSessionPort:
    """Default port backed by ``nexus_web.runtime.gateway``."""

    def create_visible_session(self, request: WebSessionRequest) -> WebSessionInfo:
        from ...runtime.gateway.sessions import create_visible_session

        return create_visible_session(request)

    def close_session(self, session_id: str) -> WebSessionInfo:
        from ...runtime.gateway.sessions import close_session

        return close_session(session_id)


@dataclass(frozen=True, slots=True)
class WebWindowOpenResult:
    """Result of opening one Web window as a visible session."""

    record: WebWindowRecord
    session: WebSessionInfo
    placement: WebWindowPlacementResult | None


@dataclass(frozen=True, slots=True)
class _OpenTransaction:
    registry: WebWindowRegistry
    runtime: WebVisibleSessionPort
    record: WebWindowRecord
    previous_record: WebWindowRecord | None
    restore_previous: WebWindowRecord | None


def _terminal_open_error_code(session: WebSessionInfo) -> WebSessionErrorCode:
    if session.error_code is not None:
        return session.error_code
    return WebSessionErrorCode.WEB_WINDOW_OPEN_FAILED


def open_web_window_session(
    plan: WebWindowSessionPlan,
    *,
    registry: WebWindowRegistry | None = None,
    runtime: WebVisibleSessionPort | None = None,
    container_rect: WebHostPlacementRect | None = None,
    replace_existing: bool = False,
    register_loop: bool = True,
    loop_backend: WebHostLoopBackend | None = None,
    loop_runtime: WebHostLoopPort | None = None,
    loop_state: WebHostDrawLoopState | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebWindowOpenResult:
    """Register one Web window record and create its visible session."""

    active_registry = get_web_window_registry() if registry is None else registry
    active_runtime = GatewayWebVisibleSessionPort() if runtime is None else runtime
    active_loop_state = get_web_host_draw_loop_state() if loop_state is None else loop_state
    from .session_plan import fit_web_window_plan

    plan = fit_web_window_plan(plan, container_rect)
    record = plan.record
    request = plan.session_request
    if register_loop:
        _required_window_pointer(record)
    record, request, placement_result = _apply_open_placement(
        record,
        request,
        container_rect=container_rect,
        policy=plan.resize_policy,
    )
    previous_record = active_registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
    restore_previous = previous_record
    if previous_record is not None and replace_existing:
        restore_previous = _replace_previous_record(
            registry=active_registry,
            runtime=active_runtime,
            previous_record=previous_record,
            replacement=record,
            input_dependencies=input_dependencies,
        )
    transaction = _OpenTransaction(
        registry=active_registry,
        runtime=active_runtime,
        record=record,
        previous_record=previous_record,
        restore_previous=restore_previous,
    )
    _register_record_for_open(transaction, replace_existing=replace_existing)
    session = _create_session_for_open(transaction, request)
    final_record = _bind_opened_session(transaction, session)
    try:
        _ensure_open_runtime_ready(
            final_record,
            register_loop=register_loop,
            registry=active_registry,
            loop_backend=loop_backend,
            loop_runtime=loop_runtime,
            loop_state=active_loop_state,
        )
    except (RuntimeError, WebSessionError) as open_error:
        _rollback_open_transaction(transaction, session, open_error=open_error)
        if register_loop:
            reconcile_web_host_runtime_records(
                active_registry,
                unregister_loop=True,
                backend=loop_backend,
                draw_loop_state=active_loop_state,
            )
        raise
    if previous_record is not None and replace_existing:
        _clear_replaced_record_source(previous_record, replacement=record)
    if final_record.auto_display_scale and plan.display_scale_multiplier != 1.0:
        set_web_window_scale_multiplier(
            registry=active_registry, session_id=session.session_id, multiplier=plan.display_scale_multiplier
        )
    active_registry.set_resize_policy(final_record, plan.resize_policy)
    _ensure_window_watchers(final_record)
    return WebWindowOpenResult(record=final_record, session=session, placement=placement_result)


def _apply_open_placement(
    record: WebWindowRecord,
    request: WebSessionRequest,
    *,
    container_rect: WebHostPlacementRect | None,
    policy: WebWindowSize | None,
) -> tuple[WebWindowRecord, WebSessionRequest, WebWindowPlacementResult | None]:
    if container_rect is None or (policy is not None and policy.fill_area is True):
        return (record, request, None)
    placement = None
    rect = record.rect
    constrained = record.placement is None or record.placement.overflow == "shift"
    usable = resize_container_for_area(record.area_key, container_rect, policy) if constrained else container_rect
    if record.placement is not None:
        placement = resolve_web_window_placement(
            container_rect=usable if policy is not None and policy.avoid_side_panels is True else container_rect,
            window_size=(float(rect.width), float(rect.height)),
            placement=record.placement,
        )
        rect = placement.rect
    if constrained and has_horizontal_recovery(policy):
        safe_rect = recover_record_position(record, rect=rect, container_rect=usable, resize_policy=policy)
        if placement is not None and safe_rect != rect:
            placement = replace(
                placement,
                x=float(safe_rect.x),
                y=float(safe_rect.y),
                adjusted=True,
                reason="oversized" if placement.reason == "oversized" else "shifted",
            )
        rect = safe_rect
    manual_position = record.manual_position if placement is None else placement.manual_position
    return (replace(record, rect=rect, manual_position=manual_position), replace(request, rect=rect), placement)


def _register_record_for_open(transaction: _OpenTransaction, *, replace_existing: bool) -> None:
    transaction.registry.register(transaction.record, replace_existing=replace_existing)
    try:
        _ensure_record_source_and_prepare_reload(transaction.record)
    except (RuntimeError, WebSessionError):
        _compensate_open_transaction(transaction)
        raise


def _create_session_for_open(
    transaction: _OpenTransaction,
    request: WebSessionRequest,
) -> WebSessionInfo:
    try:
        session = transaction.runtime.create_visible_session(request)
    except WebSessionError:
        _compensate_open_transaction(transaction)
        _notify_runtime_package_required_after_open_failure()
        raise
    except RuntimeError:
        _compensate_open_transaction(transaction)
        _notify_runtime_package_required_after_open_failure()
        raise
    if session.status not in _TERMINAL_SESSION_STATUSES:
        return session
    _compensate_open_transaction(transaction)
    record = transaction.record
    _notify_runtime_package_required_after_open_failure()
    raise WebSessionError(
        _terminal_open_error_code(session),
        f"WebWindow failed to open: {record.plugin_id}/{record.window_key}: {session.message}",
    )


def _notify_runtime_package_required_after_open_failure() -> None:
    try:
        from ..lifecycle.activation import notify_web_host_downloader_runtime_package_required

        notify_web_host_downloader_runtime_package_required()
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostVisibleSession",
            exc,
            "failed to wake the runtime downloader after a Web window open failure",
            throttle_key="WebHostVisibleSession:downloader_refresh",
        )


def _bind_opened_session(transaction: _OpenTransaction, session: WebSessionInfo) -> WebWindowRecord:
    try:
        _sync_opened_record_geometry(transaction.registry, record=transaction.record, session=session)
        return transaction.registry.bind_session(
            plugin_id=transaction.record.plugin_id,
            window_key=transaction.record.window_key,
            session_id=session.session_id,
            surface_id=session.surface_id,
        )
    except (RuntimeError, WebSessionError) as open_error:
        _rollback_open_transaction(transaction, session, open_error=open_error)
        raise


def _ensure_open_runtime_ready(
    record: WebWindowRecord,
    *,
    register_loop: bool,
    registry: WebWindowRegistry,
    loop_backend: WebHostLoopBackend | None,
    loop_runtime: WebHostLoopPort | None,
    loop_state: WebHostDrawLoopState | None,
) -> None:
    if not register_loop:
        return
    if not ensure_web_host_event_bridge_for_window(_required_window_pointer(record)):
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_OPEN_FAILED,
            "WebWindow target Blender window event entry is unavailable.",
        )
    register_web_host_draw_loop(
        backend=loop_backend,
        runtime=loop_runtime,
        registry=registry,
        state=loop_state,
    )
    activation = ensure_web_layer_on_top()
    if not activation.success:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_OPEN_FAILED,
            "WebWindow layer activation did not converge.",
        )


def _compensate_open_transaction(transaction: _OpenTransaction) -> None:
    _compensate_failed_open(
        transaction.registry,
        record=transaction.record,
        previous_record=transaction.previous_record,
        restore_previous=transaction.restore_previous,
    )


def _rollback_open_transaction(
    transaction: _OpenTransaction,
    session: WebSessionInfo,
    *,
    open_error: RuntimeError,
) -> None:
    _rollback_opened_session(
        transaction.registry,
        transaction.runtime,
        record=transaction.record,
        previous_record=transaction.previous_record,
        restore_previous=transaction.restore_previous,
        session=session,
        open_error=open_error,
    )


def ensure_web_window_record_ready(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry | None = None,
    loop_backend: WebHostLoopBackend | None = None,
    loop_runtime: WebHostLoopPort | None = None,
    loop_state: WebHostDrawLoopState | None = None,
) -> None:
    """Ensure input, draw and layer activation for an existing visible record."""

    active_registry = get_web_window_registry() if registry is None else registry
    window_pointer = _required_window_pointer(record)
    if not ensure_web_host_event_bridge_for_window(window_pointer):
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_OPEN_FAILED,
            "Existing WebWindow target Blender window event entry is unavailable.",
        )
    register_web_host_draw_loop(
        backend=loop_backend,
        runtime=loop_runtime,
        registry=active_registry,
        state=loop_state,
    )
    activation = ensure_web_layer_on_top()
    if not activation.success:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_OPEN_FAILED,
            "Existing WebWindow layer activation did not converge.",
        )


def _required_window_pointer(record: WebWindowRecord) -> int:
    area_key = record.area_key
    if area_key is None or area_key.window_pointer <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "Visible WebWindow requires a resolved Blender window/Area key.",
        )
    return area_key.window_pointer


def _replace_previous_record(
    *,
    registry: WebWindowRegistry,
    runtime: WebVisibleSessionPort,
    previous_record: WebWindowRecord,
    replacement: WebWindowRecord,
    input_dependencies: WebHostInputDependencies | None,
) -> WebWindowRecord | None:
    dependencies = WebHostInputDependencies() if input_dependencies is None else input_dependencies
    settle_web_host_record_input(
        previous_record,
        registry=registry,
        pointer_runtime=dependencies.pointer_runtime,
        state=dependencies.pointer_state,
        keyboard_runtime=dependencies.keyboard_runtime,
        keyboard_ledger=dependencies.keyboard_ledger,
        preserve_focus=False,
    )
    try:
        _close_previous_record(runtime, previous_record)
    except (RuntimeError, WebSessionError):
        _clear_record_source_if_distinct(replacement, preserved=previous_record)
        _ensure_record_source_registered(previous_record)
        raise
    registry.close(plugin_id=previous_record.plugin_id, window_key=previous_record.window_key)
    invalidate_web_host_record_input(
        previous_record,
        registry=registry,
        state=dependencies.pointer_state,
        keyboard_ledger=dependencies.keyboard_ledger,
    )
    if previous_record.session_id is not None:
        return None
    return previous_record


def _sync_opened_record_geometry(
    registry: WebWindowRegistry,
    *,
    record: WebWindowRecord,
    session: WebSessionInfo,
) -> WebWindowRecord:
    return registry.update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
        manual_position=record.manual_position,
    )


def _ensure_auto_display_scale_watcher(record: WebWindowRecord) -> None:
    """Install the display-scale watcher for auto-scaled windows.

    Non-fatal enhancement: the window opened fine even if the watcher timer
    could not be installed (failures are logged inside the watcher module).
    """

    if record.auto_display_scale:
        ensure_web_host_display_scale_watcher()


def _ensure_auto_reload_watcher(record: WebWindowRecord) -> None:
    """Install the non-fatal local-page watcher for opted-in windows."""

    if record.auto_reload:
        ensure_web_host_auto_reload_watcher()


def _ensure_window_watchers(record: WebWindowRecord) -> None:
    ensure_web_host_display_refresh_watcher()
    ensure_web_host_titlebar_recovery_watcher()
    _ensure_auto_display_scale_watcher(record)
    _ensure_auto_reload_watcher(record)


def _compensate_failed_open(
    registry: WebWindowRegistry,
    *,
    record: WebWindowRecord,
    previous_record: WebWindowRecord | None,
    restore_previous: WebWindowRecord | None,
) -> None:
    """Undo the registry registration and source registration of a failed open.

    Restores or closes the registry record, drops the failed record's resource
    source, and -- when the replaced record was already closed -- clears the
    replaced record's source as well. This does not close any opened session;
    later-stage rollback that must also close the session is ``_rollback_opened_session``.
    """

    _restore_or_close_registered_record(registry, record=record, previous_record=restore_previous)
    _clear_failed_record_source(record, restored_record=restore_previous)
    if previous_record is not None and restore_previous is None:
        _clear_replaced_record_source(previous_record, replacement=record)
    discard_prepared_web_host_auto_reload(record, registry=registry)


def _restore_or_close_registered_record(
    registry: WebWindowRegistry,
    *,
    record: WebWindowRecord,
    previous_record: WebWindowRecord | None,
) -> None:
    if previous_record is not None:
        registry.register(previous_record, replace_existing=True)
        return
    registry.close(plugin_id=record.plugin_id, window_key=record.window_key)


def _close_previous_record(runtime: WebVisibleSessionPort, record: WebWindowRecord) -> None:
    if record.session_id is None:
        return
    runtime.close_session(record.session_id)


def _rollback_opened_session(
    registry: WebWindowRegistry,
    runtime: WebVisibleSessionPort,
    *,
    record: WebWindowRecord,
    previous_record: WebWindowRecord | None,
    restore_previous: WebWindowRecord | None,
    session: WebSessionInfo,
    open_error: RuntimeError,
) -> None:
    try:
        runtime.close_session(session.session_id)
    except (RuntimeError, WebSessionError) as exc:
        open_error.add_note(f"Nexus Web open rollback could not close session {session.session_id}: {exc}")
        current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
        registry.register(
            replace(
                record if current is None else current,
                session_id=session.session_id,
                surface_id=session.surface_id,
            ),
            replace_existing=True,
        )
        if previous_record is not None and restore_previous is None:
            _clear_replaced_record_source(previous_record, replacement=record)
        ignore_exception(
            "WebHostVisibleSession",
            exc,
            "failed to rollback opened Web host session",
            throttle_key=f"WebHostVisibleSession:rollback_close:{session.session_id}",
        )
        return
    _compensate_failed_open(
        registry,
        record=record,
        previous_record=previous_record,
        restore_previous=restore_previous,
    )


def _clear_failed_record_source(record: WebWindowRecord, *, restored_record: WebWindowRecord | None) -> None:
    if restored_record is None:
        clear_record_source(record)
        return
    _clear_record_source_if_distinct(record, preserved=restored_record)


def _clear_record_source_if_distinct(record: WebWindowRecord, *, preserved: WebWindowRecord) -> None:
    if _same_resource_root(record, preserved):
        return
    clear_record_source(record)


def _clear_replaced_record_source(previous: WebWindowRecord, *, replacement: WebWindowRecord) -> None:
    if _same_resource_root(previous, replacement):
        return
    clear_record_source(previous)


def _ensure_record_source_registered(record: WebWindowRecord) -> None:
    root_id = record.source.resource_root_id
    local_root = record.source_plan.local_root
    if root_id is None or local_root is None:
        return
    from ...runtime.gateway.source import register_web_resource_root

    register_web_resource_root(
        client_key=record.client_key,
        plugin_id=record.plugin_id,
        root_id=root_id,
        root_path=local_root,
    )


def _ensure_record_source_and_prepare_reload(record: WebWindowRecord) -> None:
    _ensure_record_source_registered(record)
    prepare_web_host_auto_reload(record)


def _same_resource_root(left: WebWindowRecord, right: WebWindowRecord) -> bool:
    left_root_id = left.source.resource_root_id
    right_root_id = right.source.resource_root_id
    return (
        left.plugin_id == right.plugin_id
        and left.client_key == right.client_key
        and left_root_id is not None
        and left_root_id == right_root_id
    )


__all__ = [
    "GatewayWebVisibleSessionPort",
    "WebVisibleSessionPort",
    "WebWindowOpenResult",
    "ensure_web_window_record_ready",
    "open_web_window_session",
]
