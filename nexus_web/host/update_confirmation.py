"""Verify a real frame and a scoped page round trip before retiring a working runtime."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from ..backend.runtime_downloader.blender import probe_area_context
from ..runtime.gateway.sessions import get_draw_diagnostics, list_sessions
from .window.registry import get_web_window_registry

if TYPE_CHECKING:
    from ..app import WebPlugin
    from ..public import WebBridgeContext, WebJSONValue
    from ..runtime_downloader.job_runtime import DownloaderTrigger

_PAGE = Path(__file__).with_name("update_check_page")


class UpdateConfirmation:
    def __init__(self, job_id: str, pid: int) -> None:
        self.job_id = job_id
        self.pid = pid
        self.plugin: WebPlugin | None = None
        self.key = uuid.uuid4().hex
        self.client_id = "nexus.install." + self.key
        self.confirmed = False
        self.deadline = 0.0

    def poll(self, trigger: DownloaderTrigger | None) -> bool:
        if self.plugin is None:
            if trigger is None:
                return False
            with probe_area_context(trigger) as available:
                if not available:
                    return False
                self._open()
        if time.monotonic() > self.deadline:
            raise RuntimeError("Runtime did not deliver a new frame and page response before timeout")
        record = get_web_window_registry().get(plugin_id=self.client_id, window_key=self.key)
        if record is None or record.session_id is None:
            raise RuntimeError("Runtime confirmation window closed before completion")
        running = any(s.session_id == record.session_id and s.status.value == "running" for s in list_sessions())
        return (
            self.confirmed
            and running
            and any(
                d.session_id == record.session_id and d.fresh_frame_count > 0 for d in get_draw_diagnostics().sessions
            )
        )

    def _open(self) -> None:
        from .. import web
        from ..app import bind

        self.plugin = bind(self.client_id, root=_PAGE)
        token = uuid.uuid4().hex

        def challenge(_payload: WebJSONValue, _context: WebBridgeContext) -> WebJSONValue:
            return token

        def acknowledge(payload: WebJSONValue, _context: WebBridgeContext) -> WebJSONValue:
            self.confirmed = isinstance(payload, dict) and payload.get("token") == token
            return self.confirmed

        self.plugin.bridge().action("plugin.runtime.challenge", challenge)
        self.plugin.bridge().action("plugin.runtime.confirm", acknowledge)
        result = self.plugin.open_window(
            self.key,
            web.window(
                web.local_app("index.html"),
                size=web.window_size((180, 72)),
                title="Nexus UI Web",
                browser_state=web.browser_state("ephemeral"),
            ),
        )
        if not result.ok:
            raise RuntimeError(result.message or "Runtime confirmation window could not open")
        self.key = result.window_key
        self.deadline = time.monotonic() + 35

    def close(self) -> None:
        if self.plugin is not None:
            self.plugin.dispose()
            self.plugin = None
