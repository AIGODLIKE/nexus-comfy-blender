"""Visible-session surface geometry synchronization."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from ....cef.args import HelperSurfaceLaunch
from ....contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ....contracts.errors import WebSessionErrorCode
from ....contracts.platform import is_windows
from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo, WebSessionStatus
from ....contracts.types import WebSurfaceScreenGeometry
from ....contracts.window import WebViewportSize
from ...geometry import WebSessionGeometry
from ...helper.ports import HelperSurfacePort, HelperVisibleSessionPort
from ...source.resource_resolver import resource_root_path_for_session
from ..error_codes import helper_status_session_error_code
from ..state.store import WebSessionStore
from ..surface.frame_channel import _frame_channel_config, _geometry_requires_new_frame, _helper_frame_channel
from .startup import SessionStartupCoordinator
from .state import PendingVisibleResize, VisibleSessionState
from .surface_assembly import MarkVisibleSessionError, resolve_surface_launch_or_fail


@dataclass(slots=True)
class VisibleSurfaceGeometry:
    """Commit view geometry and order resize ACKs with screen geometry."""

    startup: SessionStartupCoordinator
    runtime_id: str
    process_token: str | None
    session_store: WebSessionStore
    visible_state: VisibleSessionState
    helper_for_session: Callable[[str], HelperVisibleSessionPort]
    mark_visible_session_error: MarkVisibleSessionError
    slot_epoch: Callable[[str], str]

    def update(
        self,
        session: WebSessionInfo,
        geometry: WebSessionGeometry,
        *,
        web_root: Path,
        on_resize_applied: Callable[[WebSessionInfo], None] | None,
        pending: bool,
    ) -> WebSessionInfo:
        session_id = session.session_id
        requires_new_frame = _geometry_requires_new_frame(session=session, geometry=geometry)
        inflight = self.visible_state.pending_resizes.get(session_id)
        if is_windows() and on_resize_applied is not None and not pending:
            if inflight is not None:
                inflight.target = geometry
                inflight.on_target_applied = on_resize_applied
                return session
            if requires_new_frame:
                return self._request_interactive_resize(
                    session, geometry, web_root=web_root, on_applied=on_resize_applied
                )
        if inflight is not None:
            self._supersede_resize(session, geometry, inflight=inflight, requires_new_frame=requires_new_frame)
        # Pending generations assemble later from this same updated session record.
        if requires_new_frame and not pending:
            resize_error = self._resize_surface_for_geometry(
                session=session,
                css_viewport_size=geometry.css_viewport_size,
                scale_factor=geometry.scale_factor,
                web_root=web_root,
            )
            if resize_error is not None:
                return resize_error
            self.visible_state.begin_geometry_update(session_id)
        return self.session_store.update_geometry(
            session_id,
            geometry,
            requires_new_frame=requires_new_frame,
            message="Nexus UI Web visible session geometry updated.",
        )

    def _request_interactive_resize(
        self,
        session: WebSessionInfo,
        geometry: WebSessionGeometry,
        *,
        web_root: Path,
        on_applied: Callable[[WebSessionInfo], None],
    ) -> WebSessionInfo:
        launch = self._resize_launch(
            session=session,
            css_viewport_size=geometry.css_viewport_size,
            scale_factor=geometry.scale_factor,
            web_root=web_root,
        )
        if isinstance(launch, WebSessionInfo):
            return launch
        helper = self.helper_for_session(session.session_id).request_visible_resize(launch)
        if helper.status != WebHelperStatus.RUNNING:
            return self.mark_visible_session_error(
                session.session_id,
                code=helper_status_session_error_code(helper.status),
                message=helper.message,
            )
        self.visible_state.forget_screen_geometry(session.session_id)
        self.visible_state.pending_resizes[session.session_id] = PendingVisibleResize(
            sent=geometry,
            target=geometry,
            surface=launch,
            web_root=web_root,
            on_applied=on_applied,
            on_target_applied=on_applied,
        )
        return session

    def _supersede_resize(
        self,
        session: WebSessionInfo,
        geometry: WebSessionGeometry,
        *,
        inflight: PendingVisibleResize,
        requires_new_frame: bool,
    ) -> None:
        if requires_new_frame:
            # Explicit size/scale changes still use the ordered synchronous
            # API. Its write follows the already-sent request on the pipe.
            if not inflight.acknowledged:
                self.helper_for_session(session.session_id).forget_visible_resize(session.surface_id)
            self.visible_state.forget_screen_geometry(session.session_id)
            self.visible_state.pending_resizes.pop(session.session_id)
            return
        dx = geometry.rect.x - session.rect.x
        dy = geometry.rect.y - session.rect.y
        inflight.sent = _translated_geometry(inflight.sent, dx, dy)
        inflight.target = _translated_geometry(inflight.target, dx, dy)

    def advance_interactive_resizes(self) -> None:
        for session_id, inflight in tuple(self.visible_state.pending_resizes.items()):
            session = self.session_store.get_session(session_id)
            if session is None or session.status in _TERMINAL_SESSION_STATUSES:
                self.visible_state.pending_resizes.pop(session_id, None)
                continue
            if inflight.acknowledged:
                if session.status == WebSessionStatus.RUNNING:
                    self._complete_interactive_resize(session, inflight)
                continue
            result = self.helper_for_session(session_id).take_visible_resize(inflight.surface)
            if result is None:
                continue
            if not result.ok:
                self.mark_visible_session_error(
                    session_id,
                    code=WebSessionErrorCode.GEOMETRY_UPDATE_FAILED,
                    message=result.message,
                )
                continue
            inflight.acknowledged = True
            self.visible_state.begin_geometry_update(session_id, wait_for_screen_geometry=True)
            applied = self.session_store.update_geometry(
                session_id,
                inflight.sent,
                requires_new_frame=True,
                message="Nexus UI Web interactive resize acknowledged.",
            )
            inflight.on_applied(applied)

    def _complete_interactive_resize(self, session: WebSessionInfo, inflight: PendingVisibleResize) -> None:
        self.visible_state.pending_resizes.pop(session.session_id)
        if _geometry_requires_new_frame(session=session, geometry=inflight.target):
            # CEF holds a resize until the matching paint. The command ACK
            # alone does not mean a subsequent size can safely take effect.
            self._request_interactive_resize(
                session, inflight.target, web_root=inflight.web_root, on_applied=inflight.on_target_applied
            )
        elif inflight.target.rect != session.rect:
            applied = self.session_store.update_geometry(
                session.session_id,
                inflight.target,
                requires_new_frame=False,
                message="Nexus UI Web interactive resize position updated.",
            )
            inflight.on_target_applied(applied)

    def _resize_launch(
        self,
        *,
        session: WebSessionInfo,
        css_viewport_size: WebViewportSize,
        scale_factor: float,
        web_root: Path,
    ) -> HelperSurfaceLaunch | WebSessionInfo:
        resolved = resolve_surface_launch_or_fail(
            startup=self.startup,
            session=session,
            web_root=web_root,
            mark_error=self.mark_visible_session_error,
        )
        if isinstance(resolved, WebSessionInfo):
            return resolved
        frame_channel = _frame_channel_config(
            runtime_id=self.runtime_id,
            process_token=self.process_token,
            helper_key=session.helper_key,
            session_id=session.session_id,
            slot_id=resolved.slot_id,
            surface_id=session.surface_id,
            epoch=self.slot_epoch(session.session_id),
        )
        return HelperSurfaceLaunch(
            surface_id=session.surface_id,
            url=session.source.value,
            frame_channel=_helper_frame_channel(frame_channel),
            width=css_viewport_size.width,
            height=css_viewport_size.height,
            scale_factor=scale_factor,
            cef_target_fps=session.cef_target_fps,
            transparent=session.interaction.transparent,
            resource_root_path=resource_root_path_for_session(session),
        )

    def _resize_surface_for_geometry(
        self,
        *,
        session: WebSessionInfo,
        css_viewport_size: WebViewportSize,
        scale_factor: float,
        web_root: Path,
    ) -> WebSessionInfo | None:
        surface = self._resize_launch(
            session=session, css_viewport_size=css_viewport_size, scale_factor=scale_factor, web_root=web_root
        )
        if isinstance(surface, WebSessionInfo):
            return surface
        helper = self.helper_for_session(session.session_id).resize_surface(session.surface_id, surface)
        if helper.status != WebHelperStatus.RUNNING:
            return self.mark_visible_session_error(
                session.session_id,
                code=helper_status_session_error_code(helper.status),
                message=helper.message,
            )
        return None


def _translated_geometry(geometry: WebSessionGeometry, dx: int, dy: int) -> WebSessionGeometry:
    rect = geometry.rect
    return replace(geometry, rect=replace(rect, x=rect.x + dx, y=rect.y + dy))


class VisibleSurfaceGeometrySessionProvider(Protocol):
    """Narrow surface needed by helper screen-geometry synchronization."""

    def require_visible_session(self, session_id: str, *, label: str) -> WebSessionInfo: ...

    def helper_for_session(self, session_id: str) -> HelperSurfacePort: ...


def sync_visible_session_surface_geometry(
    lifecycle: VisibleSurfaceGeometrySessionProvider,
    session_id: str,
    geometry: WebSurfaceScreenGeometry,
    *,
    state: VisibleSessionState,
) -> WebHelperProcessInfo:
    session = lifecycle.require_visible_session(session_id, label="surface geometry")
    helper_lifecycle = lifecycle.helper_for_session(session_id)
    if state.defer_screen_geometry(session, geometry):
        return helper_lifecycle.describe()
    if state.matches_sent_screen_geometry(session, geometry):
        current = helper_lifecycle.describe()
        if current.status == WebHelperStatus.RUNNING:
            return current
        state.forget_screen_geometry(session_id)
    result = helper_lifecycle.update_surface_geometry(session.surface_id, geometry)
    if result.status == WebHelperStatus.RUNNING:
        state.record_sent_screen_geometry(session, geometry)
    else:
        state.forget_screen_geometry(session_id)
    return result


__all__ = [
    "VisibleSurfaceGeometrySessionProvider",
    "sync_visible_session_surface_geometry",
]
