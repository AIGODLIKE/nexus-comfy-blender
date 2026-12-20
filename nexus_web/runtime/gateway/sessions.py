"""Session, input, browser, and draw operations for the WebRuntime gateway."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, cast

from ...contracts.availability import WebHelperProcessInfo
from ...contracts.browser import WebBrowserOperation
from ...contracts.errors import ignore_exception
from ...contracts.platform import is_windows
from ...contracts.session import WebDrawDiagnosticsSnapshot, WebSessionInfo, WebSessionRequest, WebSessionSummary
from ...contracts.types import WebSurfaceScreenGeometry
from ...contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect
from ..geometry import WebSessionGeometry
from .manager_access import empty_draw_diagnostics, empty_session_summary, existing_runtime_if_loaded, runtime, web_root

if TYPE_CHECKING:
    from ...contracts.session import WebFrameDrawResult
    from ..helper.frame_ready import HelperFrameReady
    from ..input.cursor import WebCursorIntent
    from ..input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
    from ..input.keyboard import WebKeyboardCommand
    from ..input.protocol import WebPointerInputCommand


class _LifecycleRuntime(Protocol):
    def needs_lifecycle_draw_context(self) -> bool: ...
    def advance_lifecycle_in_draw_context(self) -> None: ...


class _InteractiveResizeRuntime(Protocol):
    def visible_resize_pending(self, session_id: str) -> bool: ...


def visible_resize_pending(session_id: str) -> bool:
    if not is_windows():
        return False
    existing = existing_runtime_if_loaded()
    return existing is not None and cast(_InteractiveResizeRuntime, existing).visible_resize_pending(session_id)


def create_session(request: WebSessionRequest) -> WebSessionInfo:
    """Create a Web session through the shared runtime."""

    return runtime().create_session(request, web_root=web_root())


def create_visible_session(request: WebSessionRequest) -> WebSessionInfo:
    """Create a visible Web session through the shared runtime."""

    return runtime().create_visible_session(request, web_root=web_root())


def close_session(session_id: str) -> WebSessionInfo:
    """Close a Web session through the shared runtime."""

    return runtime().close_session(session_id)


def needs_lifecycle_draw_context() -> bool:
    """Return whether physical teardown needs a cleanup-only draw callback."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError:
        return False
    return existing is not None and cast(_LifecycleRuntime, existing).needs_lifecycle_draw_context()


def advance_lifecycle_in_draw_context() -> None:
    """Advance physical teardown from an active Blender GPU callback."""

    existing = existing_runtime_if_loaded()
    if existing is not None:
        cast(_LifecycleRuntime, existing).advance_lifecycle_in_draw_context()


def update_visible_session_geometry(
    session_id: str,
    *,
    rect: WebWindowRect,
    css_viewport_size: WebViewportSize,
    pixel_size: WebBackingPixelSize,
    scale_factor: float,
    on_resize_applied: Callable[[WebSessionInfo], None] | None = None,
) -> WebSessionInfo:
    """Update the visible Web draw rect and backing size."""

    geometry = WebSessionGeometry(
        rect=rect,
        css_viewport_size=css_viewport_size,
        pixel_size=pixel_size,
        scale_factor=scale_factor,
    )
    manager = runtime()
    if on_resize_applied is None:
        return manager.update_visible_session_geometry(session_id, geometry, web_root=web_root())
    return manager.update_visible_session_geometry(
        session_id, geometry, web_root=web_root(), on_resize_applied=on_resize_applied
    )


def sync_visible_session_surface_geometry(
    session_id: str,
    geometry: WebSurfaceScreenGeometry,
) -> WebHelperProcessInfo:
    """Synchronize visible helper OSR screen geometry."""

    return runtime().sync_visible_session_surface_geometry(session_id, geometry)


def update_visible_session_frame_rate(
    session_id: str,
    *,
    display_refresh_hz: float | None,
    cef_target_fps: int,
) -> WebSessionInfo:
    """Apply one display-derived CEF frame-rate target."""

    return runtime().update_visible_session_frame_rate(
        session_id,
        display_refresh_hz=display_refresh_hz,
        cef_target_fps=cef_target_fps,
    )


def dispatch_pointer_input(
    session_id: str,
    command: WebPointerInputCommand,
) -> WebHelperProcessInfo:
    """Forward one hit-tested Web pointer command."""

    return runtime().dispatch_pointer_input(session_id, command)


def dispatch_keyboard_input(
    session_id: str,
    command: WebKeyboardCommand,
) -> WebHelperProcessInfo:
    """Forward one focused Web keyboard command."""

    return runtime().dispatch_keyboard_input(session_id, command)


def dispatch_ime_input(
    session_id: str,
    command: WebIMECommand,
) -> WebHelperProcessInfo:
    """Forward one focused Web IME command."""

    return runtime().dispatch_ime_input(session_id, command)


def read_ime_viewport_rect(
    session_id: str,
    *,
    source_preference: tuple[WebIMEViewportRectSource, ...] = (),
) -> WebIMEViewportRect | None:
    """Return the latest helper-provided Web IME viewport rect."""

    return runtime().read_ime_viewport_rect(session_id, source_preference=source_preference)


def read_cursor_intent(session_id: str) -> WebCursorIntent | None:
    """Return the latest helper-provided cursor intent."""

    return runtime().read_cursor_intent(session_id)


def request_ime_viewport_rect_probe(session_id: str) -> WebHelperProcessInfo:
    """Ask one visible helper to publish the current DOM caret rect."""

    return runtime().request_ime_viewport_rect_probe(session_id)


def page_translation(session: WebSessionInfo, command: dict[str, object]) -> dict[str, object]:
    return runtime().page_translation(session, command)


def browser_operation(operation: WebBrowserOperation) -> WebSessionInfo:
    """Apply one browser operation through the shared runtime."""

    return runtime().browser_operation(operation)


def pump_webui_messages(session_id: str) -> int:
    """Process queued WebUI messages for one visible session."""

    return runtime().pump_webui_messages(session_id)


def take_frame_ready(session_id: str) -> HelperFrameReady | None:
    """Take one private helper frame-ready notice without exposing it publicly."""

    return runtime().take_frame_ready(session_id)


def next_webui_flush_delay() -> float | None:
    """Return seconds until a rate-limited WebUI state push becomes due."""

    return runtime().next_webui_flush_delay()


def list_sessions() -> tuple[WebSessionInfo, ...]:
    """Return current Web session diagnostics without creating runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        ignore_exception(
            "WebGatewaySession",
            exc,
            "Web runtime unavailable while listing sessions",
            throttle_key="gateway.list_sessions",
        )
        return ()
    if existing is None:
        return ()
    return existing.list_sessions()


def list_active_sessions() -> tuple[WebSessionInfo, ...]:
    """Return non-terminal Web sessions without closed diagnostics."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        ignore_exception(
            "WebGatewaySession",
            exc,
            "Web runtime unavailable while listing active sessions",
            throttle_key="gateway.list_active_sessions",
        )
        return ()
    if existing is None:
        return ()
    return existing.list_active_sessions()


def get_session(session_id: str) -> WebSessionInfo | None:
    """Return one Web session snapshot without creating runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        ignore_exception(
            "WebGatewaySession",
            exc,
            "Web runtime unavailable while reading one session",
            throttle_key="gateway.get_session",
        )
        return None
    if existing is None:
        return None
    return existing.get_session(session_id)


def get_session_summary() -> WebSessionSummary:
    """Return current Web session and slot diagnostics without creating runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        ignore_exception(
            "WebGatewaySession",
            exc,
            "Web runtime unavailable while reading session summary",
            throttle_key="gateway.session_summary",
        )
        return empty_session_summary()
    if existing is None:
        return empty_session_summary()
    return existing.session_summary()


def draw_visible_sessions(
    *,
    session_ids: tuple[str, ...] | None = None,
    display_refresh_hz: float | None = None,
) -> tuple[WebFrameDrawResult, ...]:
    """Draw visible Web sessions from a Blender draw callback."""

    return tuple(
        result
        for _session_id, result in runtime().draw_visible_sessions(
            web_root=web_root(),
            session_ids=session_ids,
            display_refresh_hz=display_refresh_hz,
        )
    )


def draw_visible_session_results(
    *,
    session_ids: tuple[str, ...] | None = None,
    display_refresh_hz: float | None = None,
) -> tuple[tuple[str, WebFrameDrawResult], ...]:
    """Draw visible Web sessions while preserving result ownership."""

    return runtime().draw_visible_sessions(
        web_root=web_root(),
        session_ids=session_ids,
        display_refresh_hz=display_refresh_hz,
    )


def get_draw_diagnostics() -> WebDrawDiagnosticsSnapshot:
    """Return per-session Web native draw diagnostics without creating runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        ignore_exception(
            "WebGatewaySession",
            exc,
            "Web runtime unavailable while reading draw diagnostics",
            throttle_key="gateway.draw_diagnostics",
        )
        return empty_draw_diagnostics()
    if existing is None:
        return empty_draw_diagnostics()
    return existing.get_draw_diagnostics()


__all__ = [
    "browser_operation",
    "advance_lifecycle_in_draw_context",
    "close_session",
    "create_session",
    "create_visible_session",
    "dispatch_ime_input",
    "dispatch_keyboard_input",
    "dispatch_pointer_input",
    "draw_visible_sessions",
    "draw_visible_session_results",
    "get_draw_diagnostics",
    "get_session",
    "get_session_summary",
    "list_active_sessions",
    "list_sessions",
    "needs_lifecycle_draw_context",
    "next_webui_flush_delay",
    "pump_webui_messages",
    "take_frame_ready",
    "read_ime_viewport_rect",
    "read_cursor_intent",
    "request_ime_viewport_rect_probe",
    "sync_visible_session_surface_geometry",
    "update_visible_session_geometry",
]
