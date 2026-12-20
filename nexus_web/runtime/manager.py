"""Shared WebRuntime ownership and manager backend entry points."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..cef.orphans import cleanup_runtime_data
from ..contracts.availability import (
    WebHelperProcessInfo,
    WebHelperStatus,
    WebRuntimeAvailability,
    WebRuntimeInfo,
    WebRuntimePackageStatus,
)
from ..contracts.browser import WebBrowserOperation
from ..contracts.errors import RECOVERABLE_EXCEPTIONS, WebRuntimeUnavailableError, ignore_exception
from ..contracts.session import (
    WebDrawDiagnosticsSnapshot,
    WebFrameDrawResult,
    WebSessionInfo,
    WebSessionRequest,
    WebSessionSummary,
)
from ..contracts.thread_affinity import assert_main_thread
from ..contracts.types import WebSurfaceScreenGeometry
from ..identity.paths import WebDataScope, timing_log_path_for_scope
from ..identity.resolution import shared_namespace
from ..sharing import get_or_create_owned_state, get_owned_state
from . import native_session
from .availability.checks.full import probe_available_runtime, unsupported_platform_availability
from .availability.checks.preflight import (
    check_native_bridge_for_runtime,
    check_runtime_package_for_runtime,
    current_platform,
    helper_start_failed,
)
from .availability.runtime_info import build_runtime_info
from .availability.static_cache import StaticAvailabilityCache
from .geometry import WebSessionGeometry
from .helper.frame_ready import HelperFrameReady
from .helper.pool import WebHelperPool, get_process_helper_pool
from .helper.registry import HelperRegistry
from .input.cursor import WebCursorIntent
from .input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
from .input.keyboard import WebKeyboardCommand
from .input.protocol import WebPointerInputCommand
from .manager_protocol import WebRuntimeLike
from .native_teardown import schedule_native_teardown_reaper, with_native_teardown_message
from .session.host_port import WebSessionHostPort, require_web_session_host_port
from .session.refresh_budget import get_process_refresh_budget
from .session.state.store import WebSessionStore
from .session.surface.native_bridge import SurfaceBridgeCoordinator
from .session.visible.coordinator import VisibleSessionCoordinator
from .timing import WebTimingEvent, write_timing_event

_RUNTIME_NAMESPACE = shared_namespace("runtime")
_RUNTIME_NAME = "shared_runtime"
_RUNTIME_FQ = f"{_RUNTIME_NAMESPACE}.{_RUNTIME_NAME}"
# Avoid touching data from a parallel Blender process that has merely been idle
# since the previous day; startup cleanup only considers older runtime roots.
_STARTUP_RUNTIME_DATA_MIN_AGE_SECONDS = 24.0 * 60.0 * 60.0


def _web_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _runtime_id(process_id: int) -> str:
    return f"web_runtime_{process_id}_{uuid.uuid4().hex}"


def _validated_session_host_port(candidate: object) -> WebSessionHostPort:
    if not isinstance(candidate, WebSessionHostPort):
        raise WebRuntimeUnavailableError("Nexus Web session Host port does not implement the required ABI.")
    return candidate


@dataclass(slots=True)
class WebRuntime:
    """Process-wide facade for Web runtime decisions."""

    _runtime_id: str
    _process_id: int
    _created_at_monotonic: float
    _helper_pool: WebHelperPool
    _helper_registry: HelperRegistry
    _session_store: WebSessionStore
    _surface_bridge: SurfaceBridgeCoordinator
    _visible_sessions: VisibleSessionCoordinator
    _static_availability: StaticAvailabilityCache = field(default_factory=StaticAvailabilityCache)

    @classmethod
    def create(cls, *, session_host_port: WebSessionHostPort | None = None) -> WebRuntime:
        active_host_port = _validated_session_host_port(
            require_web_session_host_port() if session_host_port is None else session_host_port
        )
        process_id = os.getpid()
        runtime_id = _runtime_id(process_id)
        helper_pool = get_process_helper_pool(runtime_id=runtime_id)
        helper_registry = helper_pool.begin_runtime(runtime_id)
        helper_lifecycle = helper_pool.primary_lifecycle
        cleanup_runtime_data(
            current_runtime_id=runtime_id,
            current_host_pid=process_id,
            protected_process_token=helper_pool.process_token,
            protected_helper_pid=helper_pool.helper_status().pid,
            minimum_age_seconds=_STARTUP_RUNTIME_DATA_MIN_AGE_SECONDS,
        )
        session_store = WebSessionStore(refresh_budget=get_process_refresh_budget())
        surface_bridge = SurfaceBridgeCoordinator(
            runtime_id=runtime_id,
            bridge_loader=native_session.load_native_session_bridge,
            bridge_symbol_matcher=native_session.native_session_bridge_matches_symbols,
            process_token=helper_pool.process_token,
            teardown_scheduler=schedule_native_teardown_reaper,
        )
        write_timing_event(
            timing_log_path_for_scope(
                WebDataScope(
                    runtime_id=runtime_id,
                    helper_key="shared",
                    browser_state_key="runtime/default",
                    process_token=helper_pool.process_token,
                )
            ),
            WebTimingEvent(
                event="host_runtime_ready",
                runtime_id=runtime_id,
                helper_key="shared",
                browser_state_key="runtime/default",
                detail={"process_id": process_id},
            ),
        )
        visible_sessions = VisibleSessionCoordinator(
            runtime_id=runtime_id,
            process_token=helper_pool.process_token,
            helper_lifecycle=helper_lifecycle,
            helper_registry=helper_registry,
            session_store=session_store,
            surface_bridge=surface_bridge,
            host_port=active_host_port,
            native_platform_resolver=current_platform,
            native_bridge_checker=check_native_bridge_for_runtime,
            runtime_package_resolver=check_runtime_package_for_runtime,
            native_symbol_resolver=native_session.native_session_symbol_error,
        )
        return cls(
            _runtime_id=runtime_id,
            _process_id=process_id,
            _created_at_monotonic=time.monotonic(),
            _helper_pool=helper_pool,
            _helper_registry=helper_registry,
            _session_store=session_store,
            _surface_bridge=surface_bridge,
            _visible_sessions=visible_sessions,
        )

    def info(self) -> WebRuntimeInfo:
        return build_runtime_info(
            runtime_id=self._runtime_id,
            process_id=self._process_id,
            created_at_monotonic=self._created_at_monotonic,
            process_token=self._helper_pool.process_token,
            helper_pool_status=self._helper_pool.last_reuse_reason,
        )

    def probe_availability(self, *, web_root: Path | None = None) -> WebRuntimeAvailability:
        """Return optional Web status without starting helper or sessions."""

        assert_main_thread("WebRuntime", "probe_availability")
        layout = current_platform()
        runtime_info = self.info()
        helper = self._helper_registry.helper_status()
        self._visible_sessions.sync_sessions_with_helper(helper)
        sessions = self._session_store.summary()
        if layout is None:
            return unsupported_platform_availability(runtime=runtime_info, helper=helper, sessions=sessions)
        root = _web_root() if web_root is None else web_root
        return probe_available_runtime(
            web_root=root,
            layout=layout,
            runtime=runtime_info,
            helper=helper,
            sessions=sessions,
            static_checks=self._static_availability.get(web_root=root, layout=layout),
        )

    def invalidate_availability_cache(self) -> None:
        """Force the next status probe to revalidate bridge and package files."""

        assert_main_thread("WebRuntime", "invalidate_availability_cache")
        self._static_availability.invalidate()

    def helper_status(self) -> WebHelperProcessInfo:
        """Return helper process status without starting it."""

        assert_main_thread("WebRuntime", "helper_status")
        return self._helper_registry.helper_status()

    def start_helper(self, *, web_root: Path | None = None) -> WebHelperProcessInfo:
        """Start the shared helper when the public runtime package is available."""

        assert_main_thread("WebRuntime", "start_helper")
        layout = current_platform()
        if layout is None:
            return helper_start_failed("Nexus UI Web helper is not available on this platform.")
        root = _web_root() if web_root is None else web_root
        runtime_package = check_runtime_package_for_runtime(root, layout)
        if runtime_package.info.status != WebRuntimePackageStatus.AVAILABLE:
            return helper_start_failed(runtime_package.blocker_message)
        return self._helper_registry.start_shared_helper(runtime_package.info)

    def stop_helper(self) -> WebHelperProcessInfo:
        """Stop the shared helper process if it is running."""
        assert_main_thread("WebRuntime", "stop_helper")
        return self.teardown()

    def teardown(self) -> WebHelperProcessInfo:
        """Release visible Web native resources and stop the helper."""
        assert_main_thread("WebRuntime", "teardown")
        self._visible_sessions.stop_visible_slots()
        self._helper_registry.stop_all()
        info = self._helper_pool.stop_all()
        self._visible_sessions.sync_sessions_with_helper(info)
        teardown_status = self._visible_sessions.request_runtime_release(immediate=True)
        self._surface_bridge.reset_draw_diagnostics()
        return with_native_teardown_message(info, teardown_status)

    def prepare_for_file_switch(self) -> WebHelperProcessInfo:
        """Release file-level sessions while preserving a healthy helper process."""

        assert_main_thread("WebRuntime", "prepare_for_file_switch")
        close_failed = False
        for session in self._active_sessions_for_file_switch():
            try:
                self._visible_sessions.close_session_for_file_switch(session.session_id)
            except RECOVERABLE_EXCEPTIONS as exc:
                close_failed = True
                ignore_exception(
                    "WebRuntime",
                    exc,
                    "failed to close Web session during file switch",
                    throttle_key=f"WebRuntime:file_switch_close:{session.session_id}",
                )
        helper = self._helper_registry.helper_status()
        teardown_status = self._visible_sessions.request_runtime_release(immediate=False)
        self._surface_bridge.reset_draw_diagnostics()
        if close_failed or helper.status not in {WebHelperStatus.RUNNING, WebHelperStatus.STOPPED}:
            return self.teardown()
        return with_native_teardown_message(helper, teardown_status)

    def create_session(
        self,
        request: WebSessionRequest,
        *,
        web_root: Path | None = None,
    ) -> WebSessionInfo:
        """Create a Web session on the shared runtime."""
        assert_main_thread("WebRuntime", "create_session")
        root = _web_root() if web_root is None else web_root
        return self._visible_sessions.create_session(request, web_root=root)

    def create_visible_session(
        self,
        request: WebSessionRequest,
        *,
        web_root: Path | None = None,
    ) -> WebSessionInfo:
        """Create a visible Route A Web session."""
        assert_main_thread("WebRuntime", "create_visible_session")
        root = _web_root() if web_root is None else web_root
        return self._visible_sessions.create_visible_session(request, web_root=root)

    def needs_lifecycle_draw_context(self) -> bool:
        assert_main_thread("WebRuntime", "needs_lifecycle_draw_context")
        return self._visible_sessions.needs_lifecycle_draw_context()

    def advance_lifecycle_in_draw_context(self) -> None:
        assert_main_thread("WebRuntime", "advance_lifecycle_in_draw_context")
        self._visible_sessions.advance_lifecycle_in_draw_context()

    def update_visible_session_geometry(
        self,
        session_id: str,
        geometry: WebSessionGeometry,
        *,
        web_root: Path | None = None,
        on_resize_applied: Callable[[WebSessionInfo], None] | None = None,
    ) -> WebSessionInfo:
        assert_main_thread("WebRuntime", "update_visible_session_geometry")
        root = _web_root() if web_root is None else web_root
        return self._visible_sessions.update_visible_session_geometry(
            session_id, geometry, web_root=root, on_resize_applied=on_resize_applied
        )

    def visible_resize_pending(self, session_id: str) -> bool:
        assert_main_thread("WebRuntime", "visible_resize_pending")
        return self._visible_sessions.visible_resize_pending(session_id)

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo:
        assert_main_thread("WebRuntime", "sync_visible_session_surface_geometry")
        return self._visible_sessions.sync_visible_session_surface_geometry(session_id, geometry)

    def update_visible_session_frame_rate(
        self,
        session_id: str,
        *,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebSessionInfo:
        """Apply one display-derived CEF frame-rate target."""

        assert_main_thread("WebRuntime", "update_visible_session_frame_rate")
        return self._visible_sessions.update_visible_session_frame_rate(
            session_id,
            display_refresh_hz=display_refresh_hz,
            cef_target_fps=cef_target_fps,
        )

    def dispatch_pointer_input(
        self,
        session_id: str,
        command: WebPointerInputCommand,
    ) -> WebHelperProcessInfo:
        """Forward one hit-tested Web pointer command."""

        assert_main_thread("WebRuntime", "dispatch_pointer_input")
        return self._visible_sessions.dispatch_pointer_input(session_id, command)

    def dispatch_keyboard_input(
        self,
        session_id: str,
        command: WebKeyboardCommand,
    ) -> WebHelperProcessInfo:
        """Forward one focused Web keyboard command."""

        assert_main_thread("WebRuntime", "dispatch_keyboard_input")
        return self._visible_sessions.dispatch_keyboard_input(session_id, command)

    def dispatch_ime_input(
        self,
        session_id: str,
        command: WebIMECommand,
    ) -> WebHelperProcessInfo:
        """Forward one focused Web IME command."""

        assert_main_thread("WebRuntime", "dispatch_ime_input")
        return self._visible_sessions.dispatch_ime_input(session_id, command)

    def read_ime_viewport_rect(
        self, session_id: str, *, source_preference: tuple[WebIMEViewportRectSource, ...] = ()
    ) -> WebIMEViewportRect | None:
        """Return the latest helper-provided Web IME viewport rect."""

        assert_main_thread("WebRuntime", "read_ime_viewport_rect")
        return self._visible_sessions.read_ime_viewport_rect(session_id, source_preference=source_preference)

    def read_cursor_intent(self, session_id: str) -> WebCursorIntent | None:
        """Return the latest helper-provided cursor for one visible session."""

        assert_main_thread("WebRuntime", "read_cursor_intent")
        return self._visible_sessions.read_cursor_intent(session_id)

    def request_ime_viewport_rect_probe(self, session_id: str) -> WebHelperProcessInfo:
        """Ask one visible helper to publish the current DOM caret rect."""

        assert_main_thread("WebRuntime", "request_ime_viewport_rect_probe")
        return self._visible_sessions.request_ime_viewport_rect_probe(session_id)

    def page_translation(self, session: WebSessionInfo, command: dict[str, object]) -> dict[str, object]:
        assert_main_thread("WebRuntime", "page_translation")
        return self._visible_sessions.page_translation(session, command)

    def browser_operation(self, operation: WebBrowserOperation) -> WebSessionInfo:
        """Apply one browser operation to a plugin-owned WebWindow."""

        assert_main_thread("WebRuntime", "browser_operation")
        return self._visible_sessions.browser_operation(operation)

    def pump_webui_messages(self, session_id: str) -> int:
        """Process queued WebUI messages for one visible session."""

        assert_main_thread("WebRuntime", "pump_webui_messages")
        return self._visible_sessions.pump_webui_messages(session_id)

    def take_frame_ready(self, session_id: str) -> HelperFrameReady | None:
        """Take the latest private helper frame-ready notice."""

        assert_main_thread("WebRuntime", "take_frame_ready")
        return self._visible_sessions.take_frame_ready(session_id)

    def next_webui_flush_delay(self) -> float | None:
        """Return seconds until a rate-limited WebUI state push becomes due."""

        assert_main_thread("WebRuntime", "next_webui_flush_delay")
        return self._visible_sessions.next_webui_flush_delay()

    def close_session(self, session_id: str) -> WebSessionInfo:
        """Close one Web session."""

        assert_main_thread("WebRuntime", "close_session")
        return self._visible_sessions.close_session(session_id)

    def list_sessions(self) -> tuple[WebSessionInfo, ...]:
        """Return all known Web sessions."""

        assert_main_thread("WebRuntime", "list_sessions")
        return self._visible_sessions.list_sessions()

    def list_active_sessions(self) -> tuple[WebSessionInfo, ...]:
        """Return non-terminal Web sessions without closed diagnostics."""

        assert_main_thread("WebRuntime", "list_active_sessions")
        return self._visible_sessions.list_active_sessions()

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        """Return one Web session snapshot by id."""

        assert_main_thread("WebRuntime", "get_session")
        return self._visible_sessions.get_session(session_id)

    def session_summary(self) -> WebSessionSummary:
        """Return Web session and slot occupancy diagnostics."""

        assert_main_thread("WebRuntime", "session_summary")
        return self._visible_sessions.session_summary()

    def draw_visible_sessions(
        self,
        *,
        web_root: Path | None = None,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]:
        """Draw active visible sessions while preserving result ownership."""

        assert_main_thread("WebRuntime", "draw_visible_sessions")
        root = _web_root() if web_root is None else web_root
        return self._visible_sessions.draw_visible_session_results(
            web_root=root,
            session_ids=session_ids,
            display_refresh_hz=display_refresh_hz,
        )

    def get_draw_diagnostics(self) -> WebDrawDiagnosticsSnapshot:
        """Return per-session Web native draw diagnostics."""

        assert_main_thread("WebRuntime", "get_draw_diagnostics")
        return self._surface_bridge.draw_diagnostics_snapshot()

    def _active_sessions_for_file_switch(self) -> tuple[WebSessionInfo, ...]:
        return self._session_store.list_active_sessions()


def _setdefault_web_runtime() -> object:
    return get_or_create_owned_state(
        namespace=_RUNTIME_NAMESPACE,
        name=_RUNTIME_NAME,
        state_kind="runtime.manager",
        state_abi=1,
        factory=WebRuntime.create,
    )


def _validated_web_runtime(value: object) -> WebRuntimeLike:
    # The slot is filled only by ``WebRuntime.create``, so an exact-type check is
    # the fast path for hot resolves (draw, input dispatch) and skips the
    # structural ``isinstance`` scan. The structural check stays as the fallback
    # that rejects a foreign object occupying the shared slot.
    if type(value) is WebRuntime:
        return value
    if isinstance(value, WebRuntimeLike):
        return value
    raise RuntimeError(f"Shared WebRuntime slot {_RUNTIME_FQ!r} contains an invalid object")


def get_web_runtime() -> WebRuntimeLike:
    """Return the process-wide shared WebRuntime instance."""

    return _validated_web_runtime(_setdefault_web_runtime())


def get_existing_web_runtime() -> WebRuntimeLike | None:
    """Return the shared WebRuntime only if it already exists."""

    runtime = get_owned_state(
        namespace=_RUNTIME_NAMESPACE,
        name=_RUNTIME_NAME,
        state_kind="runtime.manager",
        state_abi=1,
    )
    if runtime is None:
        return None
    return _validated_web_runtime(runtime)


__all__ = [
    "WebRuntime",
    "WebRuntimeLike",
    "get_existing_web_runtime",
    "get_web_runtime",
]
