"""Gateway-backed host loop port."""

from __future__ import annotations

from ...contracts.availability import WebHelperProcessInfo
from ...contracts.session import WebFrameDrawResult, WebSessionInfo
from ...runtime.helper.frame_ready import HelperFrameReady


class GatewayWebHostLoopPort:
    """Default loop port backed by ``nexus_web.runtime.gateway``."""

    def draw_visible_session_results(
        self,
        *,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]:
        from ...runtime.gateway.sessions import draw_visible_session_results

        return draw_visible_session_results(session_ids=session_ids, display_refresh_hz=display_refresh_hz)

    def close_session(self, session_id: str) -> WebSessionInfo:
        from ...runtime.gateway.sessions import close_session

        return close_session(session_id)

    def needs_lifecycle_draw_context(self) -> bool:
        from ...runtime.gateway.sessions import needs_lifecycle_draw_context

        return needs_lifecycle_draw_context()

    def advance_lifecycle_in_draw_context(self) -> None:
        from ...runtime.gateway.sessions import advance_lifecycle_in_draw_context

        advance_lifecycle_in_draw_context()

    def teardown(self) -> WebHelperProcessInfo:
        from ...runtime.gateway.helper import teardown

        return teardown()

    def prepare_for_file_switch(self) -> WebHelperProcessInfo:
        from ...runtime.gateway.helper import prepare_for_file_switch

        return prepare_for_file_switch()

    def pump_webui_messages(self, session_id: str) -> int:
        from ...runtime.gateway.sessions import pump_webui_messages

        return pump_webui_messages(session_id)

    def take_frame_ready(self, session_id: str) -> HelperFrameReady | None:
        from ...runtime.gateway.sessions import take_frame_ready

        return take_frame_ready(session_id)

    def next_webui_flush_delay(self) -> float | None:
        from ...runtime.gateway.sessions import next_webui_flush_delay

        return next_webui_flush_delay()

    def list_active_sessions(self) -> tuple[WebSessionInfo, ...]:
        from ...runtime.gateway.sessions import list_active_sessions

        return list_active_sessions()

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        from ...runtime.gateway.sessions import get_session

        return get_session(session_id)


__all__ = ["GatewayWebHostLoopPort"]
