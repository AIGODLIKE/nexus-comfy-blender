"""Input dispatch for active visible Web sessions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ....contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ....contracts.session import WebSessionInfo, WebSessionStatus
from ...helper.ports import HelperInputPort
from ...input.cursor import WebCursorIntent
from ...input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
from ...input.keyboard import WebKeyboardCommand
from ...input.protocol import WebPointerInputCommand


class VisibleInputSessionProvider(Protocol):
    """Narrow lifecycle surface needed by input forwarding."""

    def require_visible_session(self, session_id: str, *, label: str) -> WebSessionInfo: ...

    def helper_for_session(self, session_id: str) -> HelperInputPort: ...


@dataclass(slots=True)
class VisibleInputDispatcher:
    """Forward host-routed input commands to one helper surface."""

    lifecycle: VisibleInputSessionProvider

    def dispatch_pointer_input(
        self,
        session_id: str,
        command: WebPointerInputCommand,
    ) -> WebHelperProcessInfo:
        session = self.lifecycle.require_visible_session(session_id, label="pointer")
        helper_lifecycle = self.lifecycle.helper_for_session(session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING or session.status == WebSessionStatus.WAITING_CREATE_ACK:
            return helper
        return helper_lifecycle.send_pointer_input(session.surface_id, command)

    def dispatch_keyboard_input(
        self,
        session_id: str,
        command: WebKeyboardCommand,
    ) -> WebHelperProcessInfo:
        session = self.lifecycle.require_visible_session(session_id, label="keyboard")
        helper_lifecycle = self.lifecycle.helper_for_session(session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING or session.status == WebSessionStatus.WAITING_CREATE_ACK:
            return helper
        return helper_lifecycle.send_keyboard_input(session.surface_id, command)

    def dispatch_ime_input(
        self,
        session_id: str,
        command: WebIMECommand,
    ) -> WebHelperProcessInfo:
        session = self.lifecycle.require_visible_session(session_id, label="IME")
        helper_lifecycle = self.lifecycle.helper_for_session(session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING or session.status == WebSessionStatus.WAITING_CREATE_ACK:
            return helper
        return helper_lifecycle.send_ime_input(session.surface_id, command)

    def read_ime_viewport_rect(
        self,
        session_id: str,
        *,
        source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    ) -> WebIMEViewportRect | None:
        session = self.lifecycle.require_visible_session(session_id, label="IME")
        helper_lifecycle = self.lifecycle.helper_for_session(session_id)
        return helper_lifecycle.read_ime_viewport_rect(session.surface_id, source_preference=source_preference)

    def read_cursor_intent(self, session_id: str) -> WebCursorIntent | None:
        session = self.lifecycle.require_visible_session(session_id, label="cursor")
        helper_lifecycle = self.lifecycle.helper_for_session(session_id)
        return helper_lifecycle.read_cursor_intent(session.surface_id)

    def request_ime_viewport_rect_probe(self, session_id: str) -> WebHelperProcessInfo:
        session = self.lifecycle.require_visible_session(session_id, label="IME")
        helper_lifecycle = self.lifecycle.helper_for_session(session_id)
        helper = helper_lifecycle.describe()
        if helper.status != WebHelperStatus.RUNNING or session.status == WebSessionStatus.WAITING_CREATE_ACK:
            return helper
        return helper_lifecycle.request_ime_viewport_rect_probe(session.surface_id)


__all__ = ["VisibleInputDispatcher", "VisibleInputSessionProvider"]
