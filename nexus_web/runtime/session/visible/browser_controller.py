"""Browser-control use cases for visible Web windows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ....contracts.availability import WebHelperStatus
from ....contracts.browser import WebBrowserOperation, WebBrowserOperationKind
from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.session import WebSessionInfo
from ...helper.ports import HelperBrowserWebUIPort
from ...source.permissions import validate_browser_navigation_url
from ...window_target import WebWindowTarget, create_web_window_target
from ..state.store import WebSessionStore
from ..webui.event_pump import WebUIEventPump


class VisibleBrowserSessionProvider(Protocol):
    """Narrow lifecycle surface needed by browser controls."""

    def require_active_window_browser_session(
        self,
        target: WebWindowTarget,
        *,
        label: str,
    ) -> WebSessionInfo: ...

    def helper_for_session(self, session_id: str) -> HelperBrowserWebUIPort: ...


@dataclass(slots=True)
class VisibleBrowserController:
    """Route plugin-scoped browser commands to the active helper surface."""

    lifecycle: VisibleBrowserSessionProvider
    session_store: WebSessionStore
    webui_pump: WebUIEventPump

    def browser_operation(self, operation: WebBrowserOperation) -> WebSessionInfo:
        """Apply one browser operation to the active helper surface."""

        target = create_web_window_target(plugin_id=operation.plugin_id, window_key=operation.window_key)
        if operation.kind == WebBrowserOperationKind.STATE:
            return self._browser_state(target)
        if operation.kind == WebBrowserOperationKind.NAVIGATE:
            url = operation.url
            if url is None:
                raise WebSessionError(
                    WebSessionErrorCode.INVALID_NAVIGATION_URL,
                    "Browser navigate operation requires a URL.",
                )
            return self._browser_navigate(target, url=url)
        if operation.kind == WebBrowserOperationKind.BACK:
            return self._browser_back(target)
        if operation.kind == WebBrowserOperationKind.FORWARD:
            return self._browser_forward(target)
        if operation.kind == WebBrowserOperationKind.RELOAD:
            return self._browser_reload(target, ignore_cache=False)
        if operation.kind == WebBrowserOperationKind.RELOAD_IGNORE_CACHE:
            return self._browser_reload(target, ignore_cache=True)
        if operation.kind == WebBrowserOperationKind.STOP:
            return self._browser_stop(target)
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            f"Unsupported browser operation kind: {operation.kind}.",
        )

    def _browser_state(self, target: WebWindowTarget) -> WebSessionInfo:
        session = self.lifecycle.require_active_window_browser_session(
            target,
            label="state",
        )
        self._pump_webui_messages(session)
        refreshed = self.session_store.get_session(session.session_id)
        if refreshed is None:
            raise WebSessionError(
                WebSessionErrorCode.TARGET_SESSION_NOT_FOUND,
                "Web browser state target window was not found.",
            )
        return refreshed

    def _browser_navigate(self, target: WebWindowTarget, *, url: str) -> WebSessionInfo:
        session = self.lifecycle.require_active_window_browser_session(
            target,
            label="navigate",
        )
        normalized_url = validate_browser_navigation_url(url)
        helper_lifecycle = self.lifecycle.helper_for_session(session.session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING:
            return session
        helper_lifecycle.navigate_browser(session.surface_id, normalized_url)
        return self.session_store.update_browser_state(
            session.session_id,
            current_url=normalized_url,
            loading=True,
        )

    def _browser_back(self, target: WebWindowTarget) -> WebSessionInfo:
        session = self.lifecycle.require_active_window_browser_session(
            target,
            label="back",
        )
        helper_lifecycle = self.lifecycle.helper_for_session(session.session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING:
            return session
        helper_lifecycle.back_browser(session.surface_id)
        return self.session_store.update_browser_state(session.session_id, loading=True)

    def _browser_forward(self, target: WebWindowTarget) -> WebSessionInfo:
        session = self.lifecycle.require_active_window_browser_session(
            target,
            label="forward",
        )
        helper_lifecycle = self.lifecycle.helper_for_session(session.session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING:
            return session
        helper_lifecycle.forward_browser(session.surface_id)
        return self.session_store.update_browser_state(session.session_id, loading=True)

    def _browser_reload(self, target: WebWindowTarget, *, ignore_cache: bool) -> WebSessionInfo:
        session = self.lifecycle.require_active_window_browser_session(
            target,
            label="reload",
        )
        helper_lifecycle = self.lifecycle.helper_for_session(session.session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING:
            return session
        result = (
            helper_lifecycle.reload_browser_ignore_cache(session.surface_id)
            if ignore_cache
            else helper_lifecycle.reload_browser(session.surface_id)
        )
        if result.status != WebHelperStatus.RUNNING:
            return session
        return self.session_store.update_browser_state(session.session_id, loading=True)

    def _browser_stop(self, target: WebWindowTarget) -> WebSessionInfo:
        session = self.lifecycle.require_active_window_browser_session(
            target,
            label="stop",
        )
        helper_lifecycle = self.lifecycle.helper_for_session(session.session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING:
            return session
        helper_lifecycle.stop_browser(session.surface_id)
        return self.session_store.update_browser_state(session.session_id, loading=False)

    def _pump_webui_messages(self, session: WebSessionInfo) -> int:
        helper_lifecycle = self.lifecycle.helper_for_session(session.session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING:
            return 0
        return self.webui_pump.pump_session(session, helper_lifecycle)


__all__ = ["VisibleBrowserController", "VisibleBrowserSessionProvider"]
