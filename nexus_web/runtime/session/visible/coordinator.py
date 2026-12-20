"""Visible Web session facade."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ....contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ....contracts.browser import WebBrowserOperation
from ....contracts.errors import WebSessionErrorCode
from ....contracts.session import (
    _TERMINAL_SESSION_STATUSES,
    WebFrameDrawResult,
    WebSessionInfo,
    WebSessionRequest,
    WebSessionStatus,
    WebSessionSummary,
)
from ....contracts.types import WebSurfaceScreenGeometry
from ....native.abi import NativeTeardownStatus
from ...geometry import WebSessionGeometry
from ...helper.frame_ready import HelperFrameReady
from ...helper.ports import HelperLeasePort, HelperSessionRegistryPort
from ...input.cursor import WebCursorIntent
from ...input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
from ...input.keyboard import WebKeyboardCommand
from ...input.protocol import WebPointerInputCommand
from ...webui.resource.import_lease import get_import_lease_registry
from ...webui.resource.ledger import groom_web_resource_cache
from ..host_port import WebSessionHostPort
from ..state.store import WebSessionStore
from ..surface.draw_monitor import VisibleSurfaceDrawMonitor
from ..surface.native_bridge import SurfaceBridgeCoordinator
from ..webui.event_pump import WebUIEventPump
from .browser_controller import VisibleBrowserController
from .geometry_sync import sync_visible_session_surface_geometry as _sync_visible_session_surface_geometry
from .input_dispatcher import VisibleInputDispatcher
from .startup import (
    NativeBridgeChecker,
    NativePlatformResolver,
    NativeSymbolResolver,
    RuntimePackageResolver,
    SessionStartupCoordinator,
)
from .state import VisibleSessionState
from .surface_transactions import VisibleSurfaceTransactions


@dataclass(slots=True)
class VisibleSessionCoordinator:
    """Coordinate visible-session use cases through focused services."""

    runtime_id: str
    helper_lifecycle: HelperLeasePort
    helper_registry: HelperSessionRegistryPort
    session_store: WebSessionStore
    surface_bridge: SurfaceBridgeCoordinator
    host_port: WebSessionHostPort
    native_platform_resolver: NativePlatformResolver
    native_bridge_checker: NativeBridgeChecker
    runtime_package_resolver: RuntimePackageResolver
    native_symbol_resolver: NativeSymbolResolver
    process_token: str | None = None
    _visible_state: VisibleSessionState = field(init=False)
    _startup: SessionStartupCoordinator = field(init=False)
    _webui_pump: WebUIEventPump = field(init=False)
    _surface: VisibleSurfaceTransactions = field(init=False)
    _draw_monitor: VisibleSurfaceDrawMonitor = field(init=False)
    _input: VisibleInputDispatcher = field(init=False)
    _browser: VisibleBrowserController = field(init=False)

    def __post_init__(self) -> None:
        groom_web_resource_cache()
        get_import_lease_registry().sweep_expired_leases()
        self._visible_state = VisibleSessionState()
        self._startup = SessionStartupCoordinator(
            session_store=self.session_store,
            native_platform_resolver=self.native_platform_resolver,
            native_bridge_checker=self.native_bridge_checker,
            runtime_package_resolver=self.runtime_package_resolver,
            native_symbol_resolver=self.native_symbol_resolver,
        )
        self._webui_pump = WebUIEventPump(session_store=self.session_store, host_port=self.host_port)
        self._surface = VisibleSurfaceTransactions(
            runtime_id=self.runtime_id,
            process_token=self.process_token,
            helper_lifecycle=self.helper_lifecycle,
            helper_registry=self.helper_registry,
            session_store=self.session_store,
            surface_bridge=self.surface_bridge,
            visible_state=self._visible_state,
            startup=self._startup,
            webui_pump=self._webui_pump,
        )
        self._webui_pump.set_session_failure_handler(self._fail_webui_session)
        self._webui_pump.before_page_events = self._surface.sync_pending_resize_before_page_events
        self._draw_monitor = VisibleSurfaceDrawMonitor(
            session_store=self.session_store,
            surface_bridge=self.surface_bridge,
            lifecycle=self._surface,
        )
        self._input = VisibleInputDispatcher(lifecycle=self._surface)
        self._browser = VisibleBrowserController(
            lifecycle=self._surface,
            session_store=self.session_store,
            webui_pump=self._webui_pump,
        )

    def _fail_webui_session(self, session_id: str, message: str) -> None:
        session = self.session_store.get_session(session_id)
        if session is None or session.status in _TERMINAL_SESSION_STATUSES:
            return
        self._surface.mark_visible_session_error(
            session_id,
            code=WebSessionErrorCode.HELPER_UNAVAILABLE,
            message=message,
        )

    def create_session(
        self,
        request: WebSessionRequest,
        *,
        web_root: Path,
    ) -> WebSessionInfo:
        """Create a placeholder Web session and reserve a slot."""

        return self._surface.create_session(request, web_root=web_root)

    def create_visible_session(
        self,
        request: WebSessionRequest,
        *,
        web_root: Path,
    ) -> WebSessionInfo:
        """Create a visible Route A session."""

        return self._surface.create_visible_session(request, web_root=web_root)

    def update_visible_session_geometry(
        self,
        session_id: str,
        geometry: WebSessionGeometry,
        *,
        web_root: Path,
        on_resize_applied: Callable[[WebSessionInfo], None] | None = None,
    ) -> WebSessionInfo:
        """Update visible session draw rect and backing size."""

        return self._surface.update_visible_session_geometry(
            session_id,
            geometry,
            on_resize_applied=on_resize_applied,
            web_root=web_root,
        )

    def visible_resize_pending(self, session_id: str) -> bool:
        return session_id in self._surface.visible_state.pending_resizes

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo:
        """Synchronize visible helper screen geometry without resizing frames."""

        return _sync_visible_session_surface_geometry(
            self._surface, session_id, geometry, state=self._surface.visible_state
        )

    def update_visible_session_frame_rate(
        self,
        session_id: str,
        *,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebSessionInfo:
        """Apply one display-derived CEF frame-rate target."""

        return self._surface.update_visible_session_frame_rate(
            session_id,
            display_refresh_hz=display_refresh_hz,
            cef_target_fps=cef_target_fps,
        )

    def dispatch_pointer_input(
        self,
        session_id: str,
        command: WebPointerInputCommand,
    ) -> WebHelperProcessInfo:
        """Forward one hit-tested pointer command to the visible helper."""

        return self._input.dispatch_pointer_input(session_id, command)

    def dispatch_keyboard_input(
        self,
        session_id: str,
        command: WebKeyboardCommand,
    ) -> WebHelperProcessInfo:
        """Forward one focused keyboard command to the visible helper."""

        return self._input.dispatch_keyboard_input(session_id, command)

    def dispatch_ime_input(
        self,
        session_id: str,
        command: WebIMECommand,
    ) -> WebHelperProcessInfo:
        """Forward one focused IME command to the visible helper."""

        return self._input.dispatch_ime_input(session_id, command)

    def read_ime_viewport_rect(
        self,
        session_id: str,
        *,
        source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    ) -> WebIMEViewportRect | None:
        """Return the latest helper-provided IME rect for one visible session."""

        return self._input.read_ime_viewport_rect(session_id, source_preference=source_preference)

    def read_cursor_intent(self, session_id: str) -> WebCursorIntent | None:
        """Return the latest helper-provided cursor for one visible session."""

        return self._input.read_cursor_intent(session_id)

    def request_ime_viewport_rect_probe(self, session_id: str) -> WebHelperProcessInfo:
        """Ask one visible helper to publish the current DOM caret rect."""

        return self._input.request_ime_viewport_rect_probe(session_id)

    def page_translation(self, session: WebSessionInfo, command: dict[str, object]) -> dict[str, object]:
        helper = self._surface.helper_for_session(session.session_id)
        identity = self.session_store.current_page_generation(session.session_id)
        if identity is None:
            return {"status": "unavailable"}
        return self._webui_pump.translations.operate(session, identity[0], command, helper.translate_page)

    def browser_operation(self, operation: WebBrowserOperation) -> WebSessionInfo:
        """Apply one browser operation to a plugin-owned visible browser."""

        return self._browser.browser_operation(operation)

    def pump_webui_messages(self, session_id: str) -> int:
        """Process queued WebUI page-to-host messages for one visible session."""

        session = self._surface.require_visible_session(session_id, label="WebUI")
        helper_lifecycle = self._surface.helper_for_session(session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING:
            return 0
        return self._webui_pump.pump_session(session, helper_lifecycle)

    def take_frame_ready(self, session_id: str) -> HelperFrameReady | None:
        """Take the latest private frame-ready notice for one visible session."""

        session = self._surface.require_visible_session(session_id, label="frame ready")
        if session.status == WebSessionStatus.WAITING_CREATE_ACK:
            return None
        helper_lifecycle = self._surface.helper_for_session(session_id)
        return helper_lifecycle.take_frame_ready(session.surface_id)

    def next_webui_flush_delay(self) -> float | None:
        """Return seconds until a rate-limited WebUI state push becomes due."""

        return self._webui_pump.next_state_flush_delay()

    def close_session(self, session_id: str) -> WebSessionInfo:
        """Close one Web session."""

        closed = self._surface.close_session(session_id)
        self._draw_monitor.forget_session(session_id)
        return closed

    def close_session_for_file_switch(self, session_id: str) -> WebSessionInfo:
        """Close one session without applying idle-helper policy."""

        closed = self._surface.close_session_for_file_switch(session_id)
        self._draw_monitor.forget_session(session_id)
        return closed

    def list_sessions(self) -> tuple[WebSessionInfo, ...]:
        """Return all known sessions after synchronizing helper state."""

        return self._surface.list_sessions()

    def list_active_sessions(self) -> tuple[WebSessionInfo, ...]:
        """Return non-terminal sessions after synchronizing helper state."""

        return self._surface.list_active_sessions()

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        """Return one session after synchronizing helper state."""

        return self._surface.get_session(session_id)

    def session_summary(self) -> WebSessionSummary:
        """Return session diagnostics after synchronizing helper state."""

        return self._surface.session_summary()

    def draw_visible_sessions(
        self,
        *,
        web_root: Path,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[WebFrameDrawResult, ...]:
        """Draw active visible sessions from a Blender draw callback."""

        return self._draw_monitor.draw_visible_sessions(
            web_root=web_root,
            session_ids=session_ids,
            display_refresh_hz=display_refresh_hz,
        )

    def draw_visible_session_results(
        self,
        *,
        web_root: Path,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]:
        """Draw active visible sessions while preserving result ownership."""

        return self._draw_monitor.draw_visible_session_results(
            web_root=web_root,
            session_ids=session_ids,
            display_refresh_hz=display_refresh_hz,
        )

    def sync_sessions_with_helper(self, helper: WebHelperProcessInfo) -> None:
        """Mark active sessions failed when the helper becomes unavailable."""

        self._surface.sync_sessions_with_helper(helper)

    def stop_visible_slots(self) -> None:
        """Stop every native slot known as visible."""

        self._surface.stop_visible_slots()
        self._draw_monitor.forget_all()

    def request_runtime_release(self, *, immediate: bool) -> NativeTeardownStatus:
        """Release the native runtime after every physical generation drains."""

        return self._surface.request_runtime_release(immediate=immediate)

    def needs_lifecycle_draw_context(self) -> bool:
        """Return whether retained GPU resources need one cleanup-only draw."""

        return self._surface.needs_lifecycle_draw_context()

    def advance_lifecycle_in_draw_context(self) -> None:
        """Advance retained teardown from a valid Blender GPU callback."""

        self._surface.advance_lifecycle_in_draw_context()


__all__ = ["VisibleSessionCoordinator"]
