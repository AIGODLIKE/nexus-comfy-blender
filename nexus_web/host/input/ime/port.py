"""Gateway-backed IME runtime port."""

from __future__ import annotations

from ....contracts.availability import WebHelperProcessInfo
from ....contracts.session import WebSessionInfo
from ....contracts.types import WebSurfaceScreenGeometry
from ....runtime.input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource


class GatewayWebHostIMEPort:
    """Default IME port backed by ``nexus_web.runtime.gateway``."""

    def dispatch_ime_input(
        self,
        session_id: str,
        command: WebIMECommand,
    ) -> WebHelperProcessInfo:
        from ....runtime.gateway.sessions import dispatch_ime_input

        return dispatch_ime_input(session_id, command)

    def read_ime_viewport_rect(
        self, session_id: str, *, source_preference: tuple[WebIMEViewportRectSource, ...] = ()
    ) -> WebIMEViewportRect | None:
        from ....runtime.gateway.sessions import read_ime_viewport_rect

        return read_ime_viewport_rect(session_id, source_preference=source_preference)

    def request_ime_viewport_rect_probe(self, session_id: str) -> WebHelperProcessInfo:
        from ....runtime.gateway.sessions import request_ime_viewport_rect_probe

        return request_ime_viewport_rect_probe(session_id)

    def sync_visible_session_surface_geometry(
        self,
        session_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo:
        from ....runtime.gateway.sessions import sync_visible_session_surface_geometry

        return sync_visible_session_surface_geometry(session_id, geometry)

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        from ....runtime.gateway.sessions import get_session

        return get_session(session_id)


__all__ = ["GatewayWebHostIMEPort"]
