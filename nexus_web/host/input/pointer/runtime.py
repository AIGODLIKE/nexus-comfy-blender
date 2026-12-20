"""Runtime adapters and IO wrappers for Web host pointer routing."""

from __future__ import annotations

from functools import partial

from ....contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ....contracts.errors import WebSessionError, ignore_exception
from ....contracts.session import _INACTIVE_SESSION_STATUSES, WebSessionInfo
from ....contracts.types import WebSurfaceScreenGeometry
from ....contracts.window import WebBackingPixelSize, WebViewportSize, WebWindowRect
from ....runtime.helper.control_results import HelperControlBackpressure
from ....runtime.input.protocol import WebPointerInputCommand
from ..._port_helpers import active_session_by_id as _shared_active_session_by_id
from ..._port_helpers import no_helper_result
from ...window.registry import WebWindowRecord
from ...window.surface_geometry import sync_helper_surface_geometry as _sync_helper_surface_geometry
from .types import CommandDispatch, GeometryUpdate, WebHostPointerPort

_NO_HELPER_RESULT = no_helper_result("No Web pointer command was dispatched.")


class GatewayWebHostPointerPort:
    """Default pointer port backed by ``nexus_web.runtime.gateway``."""

    def dispatch_pointer_input(
        self,
        session_id: str,
        command: WebPointerInputCommand,
    ) -> WebHelperProcessInfo:
        from ....runtime.gateway.sessions import dispatch_pointer_input

        return dispatch_pointer_input(session_id, command)

    def update_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
    ) -> WebSessionInfo:
        from ....runtime.gateway.sessions import update_visible_session_geometry

        return update_visible_session_geometry(
            session_id,
            rect=rect,
            css_viewport_size=css_viewport_size,
            pixel_size=pixel_size,
            scale_factor=scale_factor,
        )

    def resize_visible_session_geometry(
        self,
        session_id: str,
        *,
        rect: WebWindowRect,
        css_viewport_size: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
        resize_direction: tuple[int, int] = (0, 0),
    ) -> WebSessionInfo:
        from ....runtime.gateway.sessions import update_visible_session_geometry

        return update_visible_session_geometry(
            session_id,
            rect=rect,
            css_viewport_size=css_viewport_size,
            pixel_size=pixel_size,
            scale_factor=scale_factor,
            on_resize_applied=partial(self._apply_acknowledged_resize, direction=resize_direction),
        )

    def _apply_acknowledged_resize(self, session: WebSessionInfo, *, direction: tuple[int, int] = (0, 0)) -> None:
        from ...window.registry import get_web_window_registry
        from .resize import apply_resize_geometry

        if session.window_key is None:
            return
        registry = get_web_window_registry()
        record = registry.get(plugin_id=session.plugin_id, window_key=session.window_key)
        if record is None or record.session_id != session.session_id:
            return
        updated = apply_resize_geometry(registry, record, session, direction=direction)
        sync_helper_surface_geometry(self, updated)

    def visible_resize_pending(self, session_id: str) -> bool:
        from ....runtime.gateway.sessions import visible_resize_pending

        return visible_resize_pending(session_id)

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


def active_session_by_id(runtime: WebHostPointerPort, session_id: str) -> WebSessionInfo | None:
    return _shared_active_session_by_id(runtime, session_id, label="WebHostPointer", subject="pointer")


def dispatch_pointer_command(
    runtime: WebHostPointerPort,
    session_id: str,
    command: WebPointerInputCommand,
) -> CommandDispatch:
    try:
        result = runtime.dispatch_pointer_input(session_id, command)
        return CommandDispatch(result=result, failed=result.status != WebHelperStatus.RUNNING)
    except HelperControlBackpressure:
        return CommandDispatch(result=_NO_HELPER_RESULT, failed=True)
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostPointer",
            exc,
            "failed to forward Web host pointer input",
            throttle_key=f"WebHostPointer:dispatch:{session_id}:{command.kind.value}",
        )
        return CommandDispatch(result=_NO_HELPER_RESULT, failed=True)


def update_visible_geometry(
    runtime: WebHostPointerPort,
    record: WebWindowRecord,
    *,
    rect: WebWindowRect,
) -> GeometryUpdate:
    if record.session_id is None:
        return GeometryUpdate(session=None, failed=True)
    try:
        session = runtime.update_visible_session_geometry(
            record.session_id,
            rect=rect,
            css_viewport_size=record.viewport,
            pixel_size=record.pixel_size,
            scale_factor=record.scale_factor,
        )
    except (RuntimeError, WebSessionError) as exc:
        ignore_exception(
            "WebHostPointer",
            exc,
            "failed to update dragged Web host geometry",
            throttle_key=f"WebHostPointer:geometry:{record.session_id}",
        )
        return GeometryUpdate(session=None, failed=True)
    return GeometryUpdate(session=session, failed=session.status in _INACTIVE_SESSION_STATUSES)


def sync_helper_surface_geometry(runtime: WebHostPointerPort, record: WebWindowRecord) -> WebHelperProcessInfo | None:
    return _sync_helper_surface_geometry(runtime, record, owner_label="WebHostPointer")


__all__ = ["GatewayWebHostPointerPort", "sync_helper_surface_geometry"]
