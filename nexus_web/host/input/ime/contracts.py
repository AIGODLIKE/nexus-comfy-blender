"""Shared host IME protocol and result models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ....contracts.availability import WebHelperProcessInfo
from ....contracts.session import WebSessionInfo
from ....contracts.types import WebSurfaceScreenGeometry
from ....runtime.input.ime.commands import (
    WebIMECommand,
    WebIMEViewportRect,
    WebIMEViewportRectSource,
)
from ..._port_helpers import no_helper_result
from ...window.registry import WebHostAreaKey, WebWindowRecord

_NO_HELPER_RESULT = no_helper_result("No Web IME command was dispatched.")


class WebHostIMEPort(Protocol):
    """Runtime operations needed by formal Web host IME forwarding."""

    def dispatch_ime_input(self, session_id: str, command: WebIMECommand) -> WebHelperProcessInfo: ...

    def read_ime_viewport_rect(
        self, session_id: str, *, source_preference: tuple[WebIMEViewportRectSource, ...] = ()
    ) -> WebIMEViewportRect | None: ...

    def request_ime_viewport_rect_probe(self, session_id: str) -> WebHelperProcessInfo: ...

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo: ...

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


@dataclass(frozen=True, slots=True)
class WebHostIMECandidateRect:
    """IME candidate rectangle in host area-local coordinates."""

    plugin_id: str
    window_key: str
    session_id: str
    area_key: WebHostAreaKey | None
    x: float
    y: float
    width: float
    height: float
    viewport_rect: WebIMEViewportRect
    surface_x: float = 0.0
    surface_y: float = 0.0
    surface_width: float = 0.0
    surface_height: float = 0.0
    region_x: int = 0
    region_y: int = 0


@dataclass(frozen=True, slots=True)
class WebHostIMEProbeResult:
    """Summary of one IME caret probe pass."""

    focused_record: WebWindowRecord | None = None
    session: WebSessionInfo | None = None
    helper_result: WebHelperProcessInfo = _NO_HELPER_RESULT
    viewport_rect: WebIMEViewportRect | None = None
    candidate_rect: WebHostIMECandidateRect | None = None
    request_sent: bool = False
    failed: bool = False


@dataclass(frozen=True, slots=True)
class WebHostIMEDispatchResult:
    """Summary of one IME command dispatch pass."""

    focused_record: WebWindowRecord | None = None
    session: WebSessionInfo | None = None
    command: WebIMECommand | None = None
    helper_result: WebHelperProcessInfo = _NO_HELPER_RESULT
    probe_result: WebHostIMEProbeResult | None = None
    candidate_rect: WebHostIMECandidateRect | None = None
    consumed: bool = False
    passed_through: bool = True
    failed: bool = False


__all__ = [
    "WebHostIMECandidateRect",
    "WebHostIMEDispatchResult",
    "WebHostIMEPort",
    "WebHostIMEProbeResult",
]
