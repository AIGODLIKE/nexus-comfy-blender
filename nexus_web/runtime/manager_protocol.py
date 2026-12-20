"""Structural contract for the process-shared Web runtime slot."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from ..contracts.availability import WebHelperProcessInfo, WebRuntimeAvailability, WebRuntimeInfo
from ..contracts.browser import WebBrowserOperation
from ..contracts.session import (
    WebDrawDiagnosticsSnapshot,
    WebFrameDrawResult,
    WebSessionInfo,
    WebSessionRequest,
    WebSessionSummary,
)
from ..contracts.types import WebSurfaceScreenGeometry
from .geometry import WebSessionGeometry
from .helper.frame_ready import HelperFrameReady
from .input.cursor import WebCursorIntent
from .input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
from .input.keyboard import WebKeyboardCommand
from .input.protocol import WebPointerInputCommand


@runtime_checkable
class WebRuntimeLike(Protocol):
    """Pure-method shape required from the shared WebRuntime slot."""

    def info(self) -> WebRuntimeInfo: ...

    def probe_availability(self, *, web_root: Path | None = None) -> WebRuntimeAvailability: ...

    def invalidate_availability_cache(self) -> None: ...

    def helper_status(self) -> WebHelperProcessInfo: ...

    def start_helper(self, *, web_root: Path | None = None) -> WebHelperProcessInfo: ...

    def stop_helper(self) -> WebHelperProcessInfo: ...

    def teardown(self) -> WebHelperProcessInfo: ...

    def prepare_for_file_switch(self) -> WebHelperProcessInfo: ...

    def create_session(
        self,
        request: WebSessionRequest,
        *,
        web_root: Path | None = None,
    ) -> WebSessionInfo: ...

    def create_visible_session(
        self,
        request: WebSessionRequest,
        *,
        web_root: Path | None = None,
    ) -> WebSessionInfo: ...

    def close_session(self, session_id: str) -> WebSessionInfo: ...

    def update_visible_session_geometry(
        self,
        session_id: str,
        geometry: WebSessionGeometry,
        *,
        web_root: Path | None = None,
        on_resize_applied: Callable[[WebSessionInfo], None] | None = None,
    ) -> WebSessionInfo: ...

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo: ...

    def update_visible_session_frame_rate(
        self,
        session_id: str,
        *,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebSessionInfo: ...

    def dispatch_pointer_input(
        self,
        session_id: str,
        command: WebPointerInputCommand,
    ) -> WebHelperProcessInfo: ...

    def dispatch_keyboard_input(
        self,
        session_id: str,
        command: WebKeyboardCommand,
    ) -> WebHelperProcessInfo: ...

    def dispatch_ime_input(
        self,
        session_id: str,
        command: WebIMECommand,
    ) -> WebHelperProcessInfo: ...

    def read_ime_viewport_rect(
        self,
        session_id: str,
        *,
        source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    ) -> WebIMEViewportRect | None: ...

    def read_cursor_intent(self, session_id: str) -> WebCursorIntent | None: ...

    def request_ime_viewport_rect_probe(self, session_id: str) -> WebHelperProcessInfo: ...

    def page_translation(self, session: WebSessionInfo, command: dict[str, object]) -> dict[str, object]: ...

    def browser_operation(self, operation: WebBrowserOperation) -> WebSessionInfo: ...

    def pump_webui_messages(self, session_id: str) -> int: ...

    def take_frame_ready(self, session_id: str) -> HelperFrameReady | None: ...

    def next_webui_flush_delay(self) -> float | None: ...

    def draw_visible_sessions(
        self,
        *,
        web_root: Path | None = None,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]: ...

    def get_draw_diagnostics(self) -> WebDrawDiagnosticsSnapshot: ...

    def list_sessions(self) -> tuple[WebSessionInfo, ...]: ...

    def list_active_sessions(self) -> tuple[WebSessionInfo, ...]: ...

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...

    def session_summary(self) -> WebSessionSummary: ...


__all__ = ["WebRuntimeLike"]
