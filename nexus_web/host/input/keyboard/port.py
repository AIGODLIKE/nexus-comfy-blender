"""Runtime port for formal Web host keyboard forwarding."""

from __future__ import annotations

from typing import Protocol

from ....contracts.availability import WebHelperProcessInfo
from ....contracts.session import WebSessionInfo
from ....runtime.input.keyboard import WebKeyboardCommand


class WebHostKeyboardPort(Protocol):
    """Runtime operations needed by formal Web host keyboard forwarding."""

    def dispatch_keyboard_input(
        self,
        session_id: str,
        command: WebKeyboardCommand,
    ) -> WebHelperProcessInfo: ...

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


class GatewayWebHostKeyboardPort:
    """Default keyboard port backed by ``nexus_web.runtime.gateway``."""

    def dispatch_keyboard_input(
        self,
        session_id: str,
        command: WebKeyboardCommand,
    ) -> WebHelperProcessInfo:
        from ....runtime.gateway.sessions import dispatch_keyboard_input

        return dispatch_keyboard_input(session_id, command)

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        from ....runtime.gateway.sessions import get_session

        return get_session(session_id)


__all__ = ["GatewayWebHostKeyboardPort", "WebHostKeyboardPort"]
