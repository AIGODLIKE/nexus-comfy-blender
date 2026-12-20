"""Visible Web session surface transactions."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ....cef.secret_keys import new_slot_session_epoch
from ....contracts.availability import (
    TERMINAL_HELPER_STATUSES,
    WebHelperProcessInfo,
    WebHelperStatus,
    WebRuntimePackageInfo,
)
from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.session import (
    _TERMINAL_SESSION_STATUSES,
    WebSessionInfo,
    WebSessionRequest,
    WebSessionSummary,
)
from ....native.abi import NativeTeardownStatus
from ....native.platforms import NativeBridgePlatform
from ...geometry import WebSessionGeometry, validate_web_session_geometry
from ...helper.host_policy import effective_web_runtime_policy
from ...helper.ports import HelperLeasePort, HelperSessionRegistryPort, HelperVisibleSessionPort
from ...webui.state.scheduler import StateCleanupReason
from ...window_target import WebWindowTarget
from ..error_codes import helper_status_session_error_code
from ..state.store import WebSessionStore
from ..surface.lifecycle import VisibleSurfaceLifecycle
from ..surface.native_bridge import SurfaceBridgeCoordinator
from ..surface.timing import VisibleSurfaceTiming
from ..webui.event_pump import WebUIEventPump
from .geometry_sync import VisibleSurfaceGeometry
from .page_faults import PageFaultConsumer
from .startup import SessionStartupCoordinator, browser_state_key, data_scope
from .state import VisibleSessionState
from .surface_assembly import (
    VisibleSurfaceAssemblyContext,
    VisibleSurfaceAssemblyRequest,
    assemble_visible_surface,
    resolve_surface_launch_or_fail,
    sync_surface_creation_results,
)

# Match the interactive communication pump so adjacent readers reuse its result.
_HELPER_SYNC_COALESCE_SECONDS = 0.004


@dataclass(slots=True)
class VisibleSurfaceTransactions:
    """Own visible-session resources and failure compensation."""

    runtime_id: str
    process_token: str | None
    helper_lifecycle: HelperLeasePort
    helper_registry: HelperSessionRegistryPort
    session_store: WebSessionStore
    surface_bridge: SurfaceBridgeCoordinator
    visible_state: VisibleSessionState
    startup: SessionStartupCoordinator
    webui_pump: WebUIEventPump
    timing: VisibleSurfaceTiming = field(init=False)
    _slot_session_epochs: dict[str, str] = field(default_factory=dict[str, str])
    _last_helper_sync_monotonic: float = 0.0
    _helper_sync_in_progress: bool = False
    _page_faults: PageFaultConsumer = field(init=False)
    _lifecycle: VisibleSurfaceLifecycle = field(init=False)
    _geometry: VisibleSurfaceGeometry = field(init=False)

    def __post_init__(self) -> None:
        self.timing = VisibleSurfaceTiming(runtime_id=self.runtime_id, process_token=self.process_token)
        self._lifecycle = VisibleSurfaceLifecycle(
            session_store=self.session_store,
            helper_registry=self.helper_registry,
            surface_bridge=self.surface_bridge,
            assemble=self._assemble_visible_surface,
            scheduler=self.surface_bridge.teardown_scheduler,
            on_generation_finished=self._forget_completed_generation,
            poll_helpers=lambda: self._sync_visible_helpers(force=True),
            on_generation_terminal=self._record_generation_terminal,
        )
        self._geometry = VisibleSurfaceGeometry(
            self.startup,
            self.runtime_id,
            self.process_token,
            self.session_store,
            self.visible_state,
            self.helper_for_session,
            self.mark_visible_session_error,
            self._current_slot_epoch,
        )
        self._page_faults = PageFaultConsumer(
            self.helper_registry, self.session_store, self._lifecycle, self.mark_visible_session_error
        )

    def create_session(self, request: WebSessionRequest, *, web_root: Path) -> WebSessionInfo:
        self.sync_sessions_with_helper(self.helper_lifecycle.describe())
        prepared = self.startup.prepare(request, web_root=web_root)
        if isinstance(prepared, WebSessionInfo):
            return prepared
        teardown_status = self.surface_bridge.prepare_for_slot_start()
        if teardown_status is not NativeTeardownStatus.COMPLETE:
            return self._native_teardown_error_session(prepared.request, teardown_status)
        helper = self.helper_lifecycle.ensure_running(
            prepared.runtime_package.info,
            data_scope=data_scope(
                runtime_id=self.runtime_id,
                browser_state_key=browser_state_key(prepared.request),
                process_token=self.process_token,
            ),
        )
        if helper.status != WebHelperStatus.RUNNING:
            return self.session_store.create_error_session(
                prepared.request,
                code=helper_status_session_error_code(helper.status),
                message=helper.message,
            )
        try:
            return self.session_store.create_waiting_session(
                prepared.request,
                unavailable_slot_ids=self.surface_bridge.unavailable_slot_ids(),
            )
        except WebSessionError as exc:
            return self.session_store.create_error_session(prepared.request, code=exc.code, message=str(exc))

    def create_visible_session(self, request: WebSessionRequest, *, web_root: Path) -> WebSessionInfo:
        self._sync_visible_helpers()
        pending_session_id = self._lifecycle.pending_session_for_window(request)
        prepared = self.startup.prepare(
            request,
            web_root=web_root,
            ignore_duplicate_session_id=pending_session_id,
        )
        if isinstance(prepared, WebSessionInfo):
            return prepared
        self._clear_stale_bridge_visible_sessions(
            web_root=web_root,
            layout=prepared.layout,
        )
        generation = new_slot_session_epoch()
        if pending_session_id is not None:
            self._slot_session_epochs[pending_session_id] = generation
            return self._lifecycle.update_pending(
                pending_session_id,
                prepared.request,
                generation=generation,
                web_root=web_root,
                layout=prepared.layout,
                runtime_package=prepared.runtime_package.info,
                create_requested_message="Nexus UI Web helper create_surface request is waiting for ack.",
            )
        try:
            session = self.session_store.create_slot_pending_session(prepared.request)
        except WebSessionError as exc:
            return self.session_store.create_error_session(
                prepared.request,
                code=exc.code,
                message=str(exc),
            )
        self._slot_session_epochs[session.session_id] = generation
        self.timing.mark_visible_open_begin(session)
        return self._lifecycle.enqueue(
            session,
            generation=generation,
            web_root=web_root,
            layout=prepared.layout,
            runtime_package=prepared.runtime_package.info,
            create_requested_message="Nexus UI Web helper create_surface request is waiting for ack.",
        )

    def update_visible_session_geometry(
        self,
        session_id: str,
        geometry: WebSessionGeometry,
        *,
        web_root: Path,
        on_resize_applied: Callable[[WebSessionInfo], None] | None = None,
    ) -> WebSessionInfo:
        validate_web_session_geometry(geometry)
        session = self.session_by_id(session_id)
        if session is None:
            raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web session was not found.")
        pending = session.status not in _TERMINAL_SESSION_STATUSES and self._lifecycle.has_pending_surface(session_id)
        if not pending and not self.visible_state.contains(session_id):
            return self.session_store.mark_session_error(
                session_id,
                code=WebSessionErrorCode.VISIBLE_SESSION_NOT_ACTIVE,
                message="Nexus UI Web geometry updates require an active visible session.",
            )
        if not pending and session.slot.slot_id is None:
            return self.mark_visible_session_error(
                session_id,
                code=WebSessionErrorCode.SLOT_STATE_ERROR,
                message="Nexus UI Web visible session has no native slot.",
            )
        return self._geometry.update(
            session, geometry, web_root=web_root, on_resize_applied=on_resize_applied, pending=pending
        )

    def update_visible_session_frame_rate(
        self,
        session_id: str,
        *,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebSessionInfo:
        """Apply one display-derived CEF frame-rate target to a visible surface."""

        session = self.require_visible_session(session_id, label="frame rate")
        if session.cef_target_fps == cef_target_fps and session.display_refresh_hz == display_refresh_hz:
            return session
        if session.cef_target_fps != cef_target_fps:
            helper = self.helper_for_session(session_id).update_surface_frame_rate(
                session.surface_id,
                cef_target_fps,
            )
            if helper.status != WebHelperStatus.RUNNING:
                return self.mark_visible_session_error(
                    session_id,
                    code=helper_status_session_error_code(helper.status),
                    message=helper.message,
                )
        return self.session_store.update_frame_rate(
            session_id,
            display_refresh_hz=display_refresh_hz,
            cef_target_fps=cef_target_fps,
        )

    def close_session(self, session_id: str) -> WebSessionInfo:
        before = self.session_by_id(session_id)
        close_result = None
        if before is not None:
            self._clear_webui_session(before, reason="session_closed")
            close_result = self.helper_registry.close_session(session_id, surface_id=before.surface_id)
        self.visible_state.remove(session_id)
        closed = self._lifecycle.retire(
            session_id,
            helper_close_status="complete" if close_result is None else close_result.close_status,
            stop_idle_helper=not effective_web_runtime_policy().keep_helper_alive,
        )
        if before is not None:
            self.timing.mark_surface_closed(before)
        self.surface_bridge.reset_draw_diagnostics(session_id)
        return closed

    def close_session_for_file_switch(self, session_id: str) -> WebSessionInfo:
        before = self.session_by_id(session_id)
        close_result = None
        if before is not None:
            self._clear_webui_session(before, reason="session_closed")
            close_result = self.helper_registry.close_session(session_id, surface_id=before.surface_id)
        self.visible_state.remove(session_id)
        closed = self._lifecycle.retire(
            session_id,
            helper_close_status="complete" if close_result is None else close_result.close_status,
        )
        if before is not None:
            self.timing.mark_surface_closed(before)
        self.surface_bridge.reset_draw_diagnostics(session_id)
        return closed

    def list_sessions(self) -> tuple[WebSessionInfo, ...]:
        self._sync_visible_helpers()
        return self.session_store.list_sessions()

    def list_active_sessions(self) -> tuple[WebSessionInfo, ...]:
        self._sync_visible_helpers()
        return self.session_store.list_active_sessions()

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        self._sync_visible_helpers()
        return self.session_store.get_session(session_id)

    def session_summary(self) -> WebSessionSummary:
        self._sync_visible_helpers()
        return self.session_store.summary()

    def sync_sessions_with_helper(self, helper: WebHelperProcessInfo) -> None:
        self._sync_visible_helpers()
        if helper.status in TERMINAL_HELPER_STATUSES:
            self._mark_non_visible_sessions_unavailable(helper.message)

    def stop_visible_slots(self) -> None:
        session_ids = tuple(dict.fromkeys((*self._lifecycle.owned_session_ids(), *self.visible_state.snapshot())))
        for session_id in session_ids:
            session = self.session_by_id(session_id)
            if session is not None:
                self._clear_webui_session(session, reason="session_closed")
                close_result = self.helper_registry.close_session(session_id, surface_id=session.surface_id)
                self._lifecycle.retire(
                    session_id,
                    helper_close_status=close_result.close_status,
                )
            self.surface_bridge.reset_draw_diagnostics(session_id)
            self.visible_state.remove(session_id)

    def request_runtime_release(self, *, immediate: bool) -> NativeTeardownStatus:
        from ...webui.resource.async_cleanup import flush_async_resource_cleanup

        flush_async_resource_cleanup(timeout_seconds=0.5)
        return self._lifecycle.request_runtime_release(immediate=immediate)

    def prepare_visible_draw_ids(self, session_ids: tuple[str, ...] | None) -> tuple[str, ...]:
        self._sync_visible_helpers(
            force=self._lifecycle.has_pending_transitions() or self._page_faults.has_pending_faults
        )
        self._lifecycle.advance(valid_gpu_context=True, helpers_synced=True)
        self._discard_inactive_visible_sessions()
        visible_snapshot = self.visible_state.snapshot()
        if session_ids is None:
            return visible_snapshot
        visible = set(visible_snapshot)
        return tuple(session_id for session_id in session_ids if session_id in visible)

    def visible_session_ids(self) -> tuple[str, ...]:
        return self.visible_state.snapshot()

    def needs_lifecycle_draw_context(self) -> bool:
        return self._lifecycle.needs_draw_context()

    def advance_lifecycle_in_draw_context(self) -> None:
        self._lifecycle.advance(valid_gpu_context=True)

    def helper_for_session(self, session_id: str) -> HelperVisibleSessionPort:
        helper = self.helper_registry.helper_for_session(session_id)
        if helper is None:
            raise WebSessionError(
                WebSessionErrorCode.VISIBLE_SESSION_NOT_ACTIVE,
                "Web visible session helper is not running.",
            )
        return helper

    def require_visible_session(self, session_id: str, *, label: str) -> WebSessionInfo:
        self._sync_visible_helpers()
        session = self.session_by_id(session_id)
        if session is None:
            raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web session was not found.")
        if not self.visible_state.contains(session_id):
            raise WebSessionError(
                WebSessionErrorCode.VISIBLE_SESSION_NOT_ACTIVE,
                f"Web {label} input requires an active visible session.",
            )
        if session.status in _TERMINAL_SESSION_STATUSES:
            raise WebSessionError(
                WebSessionErrorCode.VISIBLE_SESSION_NOT_ACTIVE,
                f"Web {label} input target is not running.",
            )
        return session

    def require_active_window_browser_session(
        self,
        target: WebWindowTarget,
        *,
        label: str,
    ) -> WebSessionInfo:
        self._sync_visible_helpers()
        session = self.session_store.find_active_window_session(target)
        if session is None:
            raise WebSessionError(
                WebSessionErrorCode.TARGET_SESSION_NOT_FOUND,
                f"Web browser {label} target window was not found.",
            )
        if not self.visible_state.contains(session.session_id):
            raise WebSessionError(
                WebSessionErrorCode.VISIBLE_SESSION_NOT_ACTIVE,
                f"Web browser {label} requires an active visible session.",
            )
        if session.status in _TERMINAL_SESSION_STATUSES:
            raise WebSessionError(
                WebSessionErrorCode.VISIBLE_SESSION_NOT_ACTIVE,
                f"Web browser {label} target is not running.",
            )
        return session

    def session_by_id(self, session_id: str) -> WebSessionInfo | None:
        return self.session_store.get_session(session_id)

    def first_frame_wait_started(self, session_id: str) -> float | None:
        return self.session_store.first_frame_wait_started_monotonic(session_id)

    def rebuild_visible_surface(self, session: WebSessionInfo, *, web_root: Path, reason: str) -> WebSessionInfo:
        if self._lifecycle.contains_rebuild(session.session_id):
            return self.session_store.get_session(session.session_id) or session
        resolved = resolve_surface_launch_or_fail(
            startup=self.startup,
            session=session,
            web_root=web_root,
            mark_error=self.mark_visible_session_error,
        )
        if isinstance(resolved, WebSessionInfo):
            return resolved
        self._clear_webui_session(session, reason="disconnected")
        close_result = self.helper_registry.close_session(
            session.session_id,
            surface_id=session.surface_id,
        )
        self.visible_state.remove(session.session_id)
        create_requested_message = f"Nexus UI Web first-frame watchdog is recreating the helper surface: {reason[:160]}"
        waiting = self.session_store.mark_surface_create_requested(
            session.session_id,
            "Nexus UI Web is waiting for physical teardown before rebuilding the surface.",
        )
        generation = new_slot_session_epoch()
        self._slot_session_epochs[session.session_id] = generation
        return self._lifecycle.rebuild(
            waiting.session_id,
            helper_close_status=close_result.close_status,
            generation=generation,
            web_root=web_root,
            layout=resolved.layout,
            runtime_package=resolved.runtime_package,
            create_requested_message=create_requested_message,
        )

    def mark_stale_bridge_visible_sessions(self, *, message: str) -> NativeTeardownStatus:
        session_ids = self.visible_state.snapshot()
        for session_id in session_ids:
            session = self.session_by_id(session_id)
            if session is None:
                self._forget_completed_generation(session_id)
                self.surface_bridge.reset_draw_diagnostics(session_id)
                continue
            self.mark_visible_session_error(
                session_id,
                code=WebSessionErrorCode.STALE_BRIDGE_SYMBOLS,
                message=message,
            )
        self._lifecycle.request_runtime_release(immediate=True)
        return self.surface_bridge.prepare_for_slot_start()

    def mark_visible_session_error(
        self,
        session_id: str,
        *,
        code: WebSessionErrorCode,
        message: str,
    ) -> WebSessionInfo:
        session = self.session_by_id(session_id)
        if session is not None and self.visible_state.contains(session_id):
            self._clear_webui_session(session, reason="disconnected", emit_lifecycle=False)
        if session is not None:
            self.timing.mark_session_error(session, code=code, message=message)
        close_result = None
        if session is not None:
            close_result = self.helper_registry.close_session(session_id, surface_id=session.surface_id)
        self.visible_state.remove(session_id)
        marked = self._lifecycle.retire(
            session_id,
            helper_close_status="complete" if close_result is None else close_result.close_status,
            error_code=code,
            message=message,
            stop_idle_helper=not effective_web_runtime_policy().keep_helper_alive,
        )
        self.surface_bridge.reset_draw_diagnostics(session_id)
        return marked

    def _assemble_visible_surface(
        self,
        session: WebSessionInfo,
        *,
        slot_id: int,
        web_root: Path,
        layout: NativeBridgePlatform,
        runtime_package: WebRuntimePackageInfo,
        create_requested_message: str,
        reset_diagnostics_on_success: bool = False,
    ) -> WebSessionInfo:
        context = VisibleSurfaceAssemblyContext(
            runtime_id=self.runtime_id,
            process_token=self.process_token,
            helper_registry=self.helper_registry,
            session_store=self.session_store,
            surface_bridge=self.surface_bridge,
            visible_state=self.visible_state,
            timing=self.timing,
            slot_session_epoch=self._slot_session_epoch,
            mark_visible_session_error=self.mark_visible_session_error,
        )
        request = VisibleSurfaceAssemblyRequest(
            session=session,
            slot_id=slot_id,
            web_root=web_root,
            layout=layout,
            runtime_package=runtime_package,
            create_requested_message=create_requested_message,
            reset_diagnostics_on_success=reset_diagnostics_on_success,
        )
        result = assemble_visible_surface(context, request)
        return result

    def _mark_helper_unavailable_for_sessions(self, session_ids: tuple[str, ...], message: str) -> None:
        for session_id in session_ids:
            session = self.session_by_id(session_id)
            if session is None or session.status in _TERMINAL_SESSION_STATUSES:
                self.visible_state.remove(session_id)
                continue
            self.mark_visible_session_error(
                session_id,
                code=WebSessionErrorCode.HELPER_UNAVAILABLE,
                message=message,
            )

    def _clear_webui_session(
        self, session: WebSessionInfo, *, reason: StateCleanupReason, emit_lifecycle: bool = True
    ) -> None:
        helper = self.helper_registry.helper_for_session(session.session_id)
        self.webui_pump.clear_session(session, helper, reason=reason, emit_lifecycle=emit_lifecycle)

    def _sync_visible_helpers(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if self._helper_sync_in_progress or (
            not force and now - self._last_helper_sync_monotonic < _HELPER_SYNC_COALESCE_SECONDS
        ):
            return
        self._last_helper_sync_monotonic = 0.0
        self._helper_sync_in_progress = True
        try:
            self._page_faults.collect()
            failures = self.helper_registry.sync()
            for failure in failures:
                self._mark_helper_unavailable_for_sessions((failure.session_id,), failure.message)
            sync_surface_creation_results(self.helper_registry, self.session_store, self.mark_visible_session_error)
            self._geometry.advance_interactive_resizes()
            self.visible_state.flush_screen_geometry(
                self.session_by_id, self.helper_for_session, self._mark_helper_unavailable_for_sessions
            )
        finally:
            self._helper_sync_in_progress = False
        self._last_helper_sync_monotonic = time.monotonic()

    def sync_pending_resize_before_page_events(self, session_id: str) -> None:
        resize = self.visible_state.pending_resizes.get(session_id)
        if resize is not None and not resize.acknowledged:
            self._sync_visible_helpers(force=True)

    def _discard_inactive_visible_sessions(self) -> None:
        for session_id in self.visible_state.snapshot():
            session = self.session_by_id(session_id)
            if session is None or session.status in _TERMINAL_SESSION_STATUSES:
                self.visible_state.remove(session_id)

    def _clear_stale_bridge_visible_sessions(
        self,
        *,
        web_root: Path,
        layout: NativeBridgePlatform,
    ) -> NativeTeardownStatus:
        if self.surface_bridge.loaded_bridge_matches_current_symbols(web_root, layout):
            return NativeTeardownStatus.COMPLETE
        return self.mark_stale_bridge_visible_sessions(
            message="Nexus UI Web bridge symbol generation no longer matches current Blender.",
        )

    def _native_teardown_error_session(
        self,
        request: WebSessionRequest,
        status: NativeTeardownStatus,
    ) -> WebSessionInfo:
        message = (
            "Nexus UI Web native bridge teardown is still pending."
            if status is NativeTeardownStatus.PENDING
            else "Nexus UI Web native bridge teardown reached a terminal GPU state."
        )
        return self.session_store.create_error_session(
            request,
            code=WebSessionErrorCode.NATIVE_BRIDGE_NOT_READY,
            message=message,
        )

    def _mark_non_visible_sessions_unavailable(self, message: str) -> None:
        lifecycle_owned = set(self._lifecycle.owned_session_ids())
        for session in self.session_store.list_active_sessions():
            if not self.visible_state.contains(session.session_id) and session.session_id not in lifecycle_owned:
                self.webui_pump.clear_session(session, reason="disconnected")
                self.session_store.mark_session_error(
                    session.session_id,
                    code=WebSessionErrorCode.HELPER_CLOSED,
                    message=message,
                )

    def _current_slot_epoch(self, session_id: str) -> str:
        return self._slot_session_epoch(session_id, refresh=False)

    def _slot_session_epoch(self, session_id: str, *, refresh: bool) -> str:
        if refresh or session_id not in self._slot_session_epochs:
            self._slot_session_epochs[session_id] = new_slot_session_epoch()
        return self._slot_session_epochs[session_id]

    def _forget_completed_generation(self, session_id: str) -> None:
        self._slot_session_epochs.pop(session_id, None)
        self.visible_state.remove(session_id)
        self._page_faults.collect()

    def _record_generation_terminal(
        self,
        session_id: str,
        code: WebSessionErrorCode,
        message: str,
    ) -> None:
        session = self.session_by_id(session_id)
        if session is not None:
            self.timing.mark_session_error(session, code=code, message=message)


__all__ = ["VisibleSurfaceTransactions"]
