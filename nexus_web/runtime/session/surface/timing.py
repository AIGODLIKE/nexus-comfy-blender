"""Timing events for visible surface transactions."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ....contracts.errors import WebSessionErrorCode
from ....contracts.session import WebSessionInfo
from ....identity.paths import WebDataScope, timing_log_path_for_scope
from ...timing import WebTimingTracker


@dataclass(slots=True)
class VisibleSurfaceTiming:
    """Write timing events for one visible surface transaction owner."""

    runtime_id: str
    process_token: str | None
    _tracker: WebTimingTracker = field(init=False)

    def __post_init__(self) -> None:
        self._tracker = WebTimingTracker(runtime_id=self.runtime_id)

    def mark_visible_open_begin(self, session: WebSessionInfo) -> None:
        self._tracker.mark(
            self._path(session),
            event="visible_open_begin",
            helper_key=session.helper_key,
            session_id=session.session_id,
            browser_state_key=session.browser_state_key,
            source_kind=session.source.kind.value,
            detail={
                "height": session.css_viewport_size.height,
                "scale_factor": session.scale_factor,
                "width": session.css_viewport_size.width,
            },
        )

    def mark_native_slot_ready(self, session: WebSessionInfo, *, slot_id: int, message: str) -> None:
        self._tracker.mark(
            self._path(session),
            event="native_slot_ready",
            helper_key=session.helper_key,
            session_id=session.session_id,
            browser_state_key=session.browser_state_key,
            source_kind=session.source.kind.value,
            detail={"message": message, "slot_id": slot_id},
        )

    def mark_session_error(self, session: WebSessionInfo, *, code: WebSessionErrorCode, message: str) -> None:
        self._tracker.mark(
            self._path(session),
            event="session_error",
            helper_key=session.helper_key,
            session_id=session.session_id,
            browser_state_key=session.browser_state_key,
            source_kind=session.source.kind.value,
            detail={"code": code.value, "message": message},
        )
        self._tracker.forget(session.session_id)

    def mark_surface_closed(self, session: WebSessionInfo) -> None:
        self._tracker.mark(
            self._path(session),
            event="surface_closed",
            helper_key=session.helper_key,
            session_id=session.session_id,
            browser_state_key=session.browser_state_key,
            source_kind=session.source.kind.value,
            detail={"side": "host"},
        )
        self._tracker.forget(session.session_id)

    def _path(self, session: WebSessionInfo) -> Path:
        return timing_log_path_for_scope(
            WebDataScope(
                runtime_id=self.runtime_id,
                helper_key=session.helper_key,
                browser_state_key=session.browser_state_key,
                process_token=self.process_token,
            )
        )


__all__ = ["VisibleSurfaceTiming"]
