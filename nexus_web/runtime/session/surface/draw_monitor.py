"""Visible-session draw path and first-frame recovery policy."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ....contracts.errors import WebSessionErrorCode
from ....contracts.session import WebFrameDrawResult, WebSessionInfo, WebSessionStatus
from ....native.abi import NativeTeardownStatus
from ....native.bridge_contract import RouteAImportStatus, WindowsImportStatus
from ..error_codes import first_frame_timeout_session_error_code
from ..state.store import WebSessionStore
from .diagnostics import classify_draw_failure_code
from .native_bridge import SurfaceBridgeCoordinator, WebSessionDrawResult

_FIRST_FRAME_WATCHDOG_SECONDS = 8.0
_FIRST_FRAME_TERMINAL_FAILURES = frozenset(
    {
        WebSessionErrorCode.GPU_COPY_FAILED,
        WebSessionErrorCode.GPU_IMPORT_FAILED,
        WebSessionErrorCode.TEXTURE_FORMAT_UNSUPPORTED,
    }
)
_WRAPPED_TEXTURE_TERMINAL_IMPORT_STATUSES = frozenset(
    {
        int(RouteAImportStatus.WRAPPED_TEXTURE_SENTINEL_CORRUPTED),
        int(RouteAImportStatus.WRAPPED_TEXTURE_HANDLE_MISMATCH),
    }
)


def _first_frame_rebuild_map() -> dict[str, int]:
    return {}


class VisibleSurfaceLifecyclePort(Protocol):
    """Visible-session lifecycle operations needed by the draw policy."""

    def prepare_visible_draw_ids(self, session_ids: tuple[str, ...] | None) -> tuple[str, ...]: ...

    def visible_session_ids(self) -> tuple[str, ...]: ...

    def session_by_id(self, session_id: str) -> WebSessionInfo | None: ...

    def first_frame_wait_started(self, session_id: str) -> float | None: ...

    def mark_visible_session_error(
        self,
        session_id: str,
        *,
        code: WebSessionErrorCode,
        message: str,
    ) -> WebSessionInfo: ...

    def mark_stale_bridge_visible_sessions(self, *, message: str) -> NativeTeardownStatus: ...

    def rebuild_visible_surface(
        self,
        session: WebSessionInfo,
        *,
        web_root: Path,
        reason: str,
    ) -> WebSessionInfo: ...


@dataclass(slots=True)
class VisibleSurfaceDrawMonitor:
    """Draw active visible sessions and apply first-frame watchdog policy."""

    session_store: WebSessionStore
    surface_bridge: SurfaceBridgeCoordinator
    lifecycle: VisibleSurfaceLifecyclePort
    _first_frame_rebuilds: dict[str, int] = field(default_factory=_first_frame_rebuild_map)

    def draw_visible_sessions(
        self,
        *,
        web_root: Path,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[WebFrameDrawResult, ...]:
        """Draw active visible sessions and return results in draw order."""

        return tuple(
            result
            for _session_id, result in self.draw_visible_session_results(
                web_root=web_root,
                session_ids=session_ids,
                display_refresh_hz=display_refresh_hz,
            )
        )

    def draw_visible_session_results(
        self,
        *,
        web_root: Path,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]:
        """Draw active visible sessions while preserving result ownership."""

        visible_session_ids = self.lifecycle.prepare_visible_draw_ids(session_ids)
        self._discard_finished_rebuilds()
        draw_results = self.surface_bridge.draw_visible_session_results(
            store=self.session_store,
            session_ids=visible_session_ids,
            web_root=web_root,
            display_refresh_hz=display_refresh_hz,
        )
        self._process_draw_results(draw_results, web_root=web_root)
        return tuple((item.session_id, item.result) for item in draw_results)

    def _process_draw_results(self, draw_results: tuple[WebSessionDrawResult, ...], *, web_root: Path) -> None:
        if not draw_results:
            return
        now = time.monotonic()
        for item in draw_results:
            if self._process_draw_result(item, web_root=web_root, now=now):
                return

    def _process_draw_result(self, item: WebSessionDrawResult, *, web_root: Path, now: float) -> bool:
        session_id = item.session_id
        result = item.result
        session = self.lifecycle.session_by_id(session_id)
        if session is None:
            return False
        if result.ok and session.status != WebSessionStatus.WAITING_FIRST_FRAME:
            if session.status == WebSessionStatus.RUNNING:
                self._first_frame_rebuilds.pop(session_id, None)
            return False
        if result.import_status == int(WindowsImportStatus.SOURCE_TOKEN_TERMINAL):
            self._process_source_token_terminal(session, result, web_root=web_root)
            return False
        if session.status != WebSessionStatus.WAITING_FIRST_FRAME:
            self._process_running_failure(session, result)
            return False
        category = classify_draw_failure_code(result)
        if category is WebSessionErrorCode.STALE_BRIDGE_SYMBOLS:
            self._first_frame_rebuilds.clear()
            self.lifecycle.mark_stale_bridge_visible_sessions(
                message=result.message or "Nexus UI Web bridge symbol generation no longer matches current Blender.",
            )
            return True
        if category is not None and category in _FIRST_FRAME_TERMINAL_FAILURES:
            self._mark_draw_error(
                session,
                code=category,
                message=result.message or "Nexus UI Web native draw failed before the first frame.",
            )
            return False
        self._process_first_frame_wait(session, result, category=category, web_root=web_root, now=now)
        return False

    def _process_first_frame_wait(
        self,
        session: WebSessionInfo,
        result: WebFrameDrawResult,
        *,
        category: WebSessionErrorCode | None,
        web_root: Path,
        now: float,
    ) -> None:
        session_id = session.session_id
        waiting_since = self.lifecycle.first_frame_wait_started(session_id)
        if waiting_since is None or max(0.0, now - waiting_since) < _FIRST_FRAME_WATCHDOG_SECONDS:
            return
        if self._first_frame_rebuilds.get(session_id, 0) >= 1:
            self._mark_draw_error(
                session,
                code=first_frame_timeout_session_error_code(category),
                message=result.message or "Nexus UI Web first frame did not arrive after one rebuild.",
            )
            return
        self._first_frame_rebuilds[session_id] = 1
        rebuilt = self.lifecycle.rebuild_visible_surface(session, web_root=web_root, reason=result.message)
        if rebuilt.status in {WebSessionStatus.CLOSED, WebSessionStatus.ERROR}:
            self._first_frame_rebuilds.pop(session_id, None)

    def _process_running_failure(
        self,
        session: WebSessionInfo,
        result: WebFrameDrawResult,
    ) -> None:
        if result.import_status not in _WRAPPED_TEXTURE_TERMINAL_IMPORT_STATUSES:
            return
        self._mark_draw_error(
            session,
            code=WebSessionErrorCode.GPU_IMPORT_FAILED,
            message=result.message or "Nexus UI Web native texture wrapper import failed.",
        )

    def _process_source_token_terminal(
        self,
        session: WebSessionInfo,
        result: WebFrameDrawResult,
        *,
        web_root: Path,
    ) -> None:
        if self._first_frame_rebuilds.get(session.session_id, 0) >= 1:
            self._mark_draw_error(
                session,
                code=WebSessionErrorCode.GPU_IMPORT_FAILED,
                message=result.message or "Windows frame source token remained terminal after one rebuild.",
            )
            return
        self._first_frame_rebuilds[session.session_id] = 1
        rebuilt = self.lifecycle.rebuild_visible_surface(
            session,
            web_root=web_root,
            reason=result.message or "Windows frame source token could not be imported.",
        )
        if rebuilt.status in {WebSessionStatus.CLOSED, WebSessionStatus.ERROR}:
            self._first_frame_rebuilds.pop(session.session_id, None)

    def forget_session(self, session_id: str) -> None:
        self._first_frame_rebuilds.pop(session_id, None)

    def forget_all(self) -> None:
        self._first_frame_rebuilds.clear()

    def _mark_draw_error(self, session: WebSessionInfo, *, code: WebSessionErrorCode, message: str) -> None:
        self._first_frame_rebuilds.pop(session.session_id, None)
        self.lifecycle.mark_visible_session_error(
            session.session_id,
            code=code,
            message=message,
        )

    def _discard_finished_rebuilds(self) -> None:
        for session_id in tuple(self._first_frame_rebuilds):
            session = self.lifecycle.session_by_id(session_id)
            # Rebuilding temporarily removes a live session from the visible set.
            if session is None or session.status in {WebSessionStatus.CLOSED, WebSessionStatus.ERROR}:
                self._first_frame_rebuilds.pop(session_id, None)


__all__ = [
    "VisibleSurfaceDrawMonitor",
    "VisibleSurfaceLifecyclePort",
]
