"""Narrow helper ports consumed by runtime/session services."""

from __future__ import annotations

from typing import Literal, Protocol

from ...cef.args import HelperSurfaceLaunch
from ...cef.page_data import PageDataMessage, PageDataStatus, PageDataTarget, PageDataWrite
from ...contracts.availability import WebHelperProcessInfo, WebRuntimePackageInfo
from ...contracts.session import WebSessionInfo
from ...contracts.types import WebSurfaceScreenGeometry
from ...identity.paths import WebDataScope
from ..input.cursor import WebCursorIntent
from ..input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
from ..input.keyboard import WebKeyboardCommand
from ..input.protocol import WebPointerInputCommand
from ..webui.helper_event import WebUIHelperEvent
from .control_dispatcher import HelperControlAckCompletion
from .frame_ready import HelperFrameReady
from .page_faults import PageFault


class HelperStatusPort(Protocol):
    def describe(self) -> WebHelperProcessInfo: ...


class HelperLeasePort(HelperStatusPort, Protocol):
    def ensure_running(
        self,
        package: WebRuntimePackageInfo,
        *,
        data_scope: WebDataScope | None = None,
    ) -> WebHelperProcessInfo: ...

    def stop(self) -> WebHelperProcessInfo: ...

    def reset_surfaces(self) -> WebHelperProcessInfo: ...


class HelperSurfacePort(HelperStatusPort, Protocol):
    def owns_page_fault(self, fault: PageFault) -> bool: ...

    def surface_creation_result(self, surface_id: str) -> HelperControlAckCompletion | None: ...

    def add_surface(self, *, surface: HelperSurfaceLaunch, browser_state_key: str) -> WebHelperProcessInfo: ...

    def resize_surface(self, surface_id: str, surface: HelperSurfaceLaunch) -> WebHelperProcessInfo: ...

    def update_surface_frame_rate(self, surface_id: str, cef_target_fps: int) -> WebHelperProcessInfo: ...

    def update_surface_geometry(
        self,
        surface_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo: ...

    def remove_surface(self, surface_id: str) -> WebHelperProcessInfo: ...

    def has_surface(self, surface_id: str) -> bool: ...


class HelperInputPort(HelperStatusPort, Protocol):
    def send_pointer_input(self, surface_id: str, command: WebPointerInputCommand) -> WebHelperProcessInfo: ...

    def send_keyboard_input(self, surface_id: str, command: WebKeyboardCommand) -> WebHelperProcessInfo: ...

    def send_ime_input(self, surface_id: str, command: WebIMECommand) -> WebHelperProcessInfo: ...

    def read_ime_viewport_rect(
        self,
        surface_id: str,
        *,
        source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    ) -> WebIMEViewportRect | None: ...

    def read_cursor_intent(self, surface_id: str) -> WebCursorIntent | None: ...

    def request_ime_viewport_rect_probe(self, surface_id: str) -> WebHelperProcessInfo: ...


class HelperBrowserPort(HelperStatusPort, Protocol):
    def translate_page(self, surface_id: str, payload: str) -> WebHelperProcessInfo: ...

    def navigate_browser(self, surface_id: str, url: str) -> WebHelperProcessInfo: ...

    def back_browser(self, surface_id: str) -> WebHelperProcessInfo: ...

    def forward_browser(self, surface_id: str) -> WebHelperProcessInfo: ...

    def reload_browser(self, surface_id: str) -> WebHelperProcessInfo: ...

    def reload_browser_ignore_cache(self, surface_id: str) -> WebHelperProcessInfo: ...

    def stop_browser(self, surface_id: str) -> WebHelperProcessInfo: ...


class HelperWebUIPort(Protocol):
    def read_webui_events(self, surface_id: str) -> tuple[WebUIHelperEvent, ...]: ...

    def send_page_data(
        self, surface_id: str, *, target: PageDataTarget, messages: tuple[PageDataMessage, ...]
    ) -> PageDataWrite: ...

    def mark_control_channel_failed(self, message: str) -> WebHelperProcessInfo: ...

    def page_data_checkpoint(self, surface: str, target: PageDataTarget) -> int: ...

    def page_data_status(self, surface: str, target: PageDataTarget, end: int = 0) -> PageDataStatus: ...


class HelperBrowserWebUIPort(HelperBrowserPort, HelperWebUIPort, Protocol):
    """Combined port used where browser controls also pump WebUI events."""


class HelperSessionFailurePort(Protocol):
    @property
    def session_id(self) -> str: ...

    @property
    def message(self) -> str: ...


class HelperSessionCloseResultPort(Protocol):
    @property
    def close_status(self) -> Literal["complete", "pending", "terminal"]: ...


class HelperSessionRegistryPort(Protocol):
    def ensure_for_session(
        self,
        session: WebSessionInfo,
        package: WebRuntimePackageInfo,
        *,
        surface: HelperSurfaceLaunch,
    ) -> WebHelperProcessInfo: ...

    def helper_for_session(self, session_id: str) -> HelperVisibleSessionPort | None: ...

    def sync(self) -> tuple[HelperSessionFailurePort, ...]: ...

    def read_page_faults(self) -> tuple[PageFault, ...]: ...

    def acknowledge_page_fault(self, fault: PageFault) -> None: ...

    def close_session(self, session_id: str, *, surface_id: str) -> HelperSessionCloseResultPort: ...

    def poll_session_close(self, session_id: str) -> Literal["complete", "pending", "terminal"]: ...

    def begin_stop_idle_helpers(self) -> int: ...

    def poll_stopping_helpers(self) -> int: ...

    def has_stopping_helpers(self) -> bool: ...


class HelperVisibleSessionPort(
    HelperLeasePort,
    HelperSurfacePort,
    HelperInputPort,
    HelperBrowserPort,
    HelperWebUIPort,
    Protocol,
):
    """Full visible-session helper port assembled from narrow helper ports."""

    def request_visible_resize(self, surface: HelperSurfaceLaunch) -> WebHelperProcessInfo: ...

    def take_visible_resize(self, surface: HelperSurfaceLaunch) -> HelperControlAckCompletion | None: ...

    def forget_visible_resize(self, surface_id: str) -> None: ...

    def take_frame_ready(self, surface_id: str) -> HelperFrameReady | None: ...


__all__ = [
    "HelperBrowserPort",
    "HelperBrowserWebUIPort",
    "HelperInputPort",
    "HelperLeasePort",
    "HelperSessionCloseResultPort",
    "HelperSessionFailurePort",
    "HelperSessionRegistryPort",
    "HelperStatusPort",
    "HelperSurfacePort",
    "HelperVisibleSessionPort",
    "HelperWebUIPort",
]
