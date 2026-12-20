"""Types shared by the Web host draw loop."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ...contracts.availability import WebHelperProcessInfo
from ...contracts.session import WebFrameDrawResult, WebSessionInfo
from ...runtime_downloader.controller import DownloaderPumpResult
from ...runtime_downloader.job_runtime import PanelEventResult
from ...runtime_downloader.model import ErrorCode
from ...runtime_downloader.panel import PanelState
from ..window.area_lifecycle import WebHostWindowLifecycleSnapshot
from ..window.registry import WebHostAreaKey

TimerCallback = Callable[[], float | None]
DrawCallback = Callable[[], object]
DrawVisibleSessionsCallback = Callable[[], tuple[tuple[str, WebFrameDrawResult], ...]]


class WebHostLoopPort(Protocol):
    """Runtime operations needed by the formal Web host loop."""

    def close_session(self, session_id: str) -> WebSessionInfo: ...
    def teardown(self) -> WebHelperProcessInfo: ...
    def prepare_for_file_switch(self) -> WebHelperProcessInfo: ...
    def needs_lifecycle_draw_context(self) -> bool: ...
    def advance_lifecycle_in_draw_context(self) -> None: ...

    def draw_visible_session_results(
        self,
        *,
        session_ids: tuple[str, ...] | None = None,
        display_refresh_hz: float | None = None,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]: ...

    def pump_webui_messages(self, session_id: str) -> int: ...

    def next_webui_flush_delay(self) -> float | None: ...

    def list_active_sessions(self) -> tuple[WebSessionInfo, ...]: ...

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...


class WebHostLoopBackend(Protocol):
    """Blender backend operations consumed by the formal Web host loop."""

    def add_bindable_draw_handlers(
        self,
        callback: DrawCallback,
        args: Sequence[object] = (),
        *,
        region_type: str = "WINDOW",
        draw_type: str = "POST_PIXEL",
    ) -> dict[str, object]: ...

    def raise_bindable_draw_handlers(
        self,
        callback: DrawCallback,
        previous_handles: dict[str, object],
        args: Sequence[object] = (),
        *,
        region_type: str = "WINDOW",
        draw_type: str = "POST_PIXEL",
    ) -> dict[str, object]: ...

    def remove_bindable_draw_handlers(self, handles: dict[str, object], *, region_type: str = "WINDOW") -> None: ...

    def register_timer(
        self,
        callback: TimerCallback,
        *,
        first_interval: float = 0.0,
        persistent: bool = False,
    ) -> object: ...

    def unregister_timer(self, callback: TimerCallback) -> None: ...

    def is_timer_registered(self, callback: TimerCallback) -> bool: ...

    def tag_bindable_redraw(
        self, area_keys: tuple[WebHostAreaKey, ...] | None = None, *, force: bool = False
    ) -> bool: ...

    def run_with_alpha_blend(
        self,
        callback: DrawVisibleSessionsCallback,
    ) -> tuple[tuple[str, WebFrameDrawResult], ...]: ...

    def current_context_area_key(self) -> WebHostAreaKey | None: ...

    def current_context_area_space_pointers(self) -> tuple[int, ...]: ...

    def list_bindable_area_keys(self) -> tuple[WebHostAreaKey, ...]: ...

    def list_window_area_lifecycle_snapshots(self) -> tuple[WebHostWindowLifecycleSnapshot, ...]: ...

    def current_display_refresh_hz(self, *, area_key: WebHostAreaKey | None = None) -> float | None: ...

    def append_app_handler(
        self,
        handler_name: str,
        callback: Callable[..., None],
        *,
        persistent: bool = False,
    ) -> Callable[..., None] | None: ...

    def remove_app_handler(self, handler_name: str, callback: Callable[..., None]) -> None: ...


class WebHostDownloaderPort(Protocol):
    """Downloader activity consumed by the Web host loop and lifecycle."""

    def pump(self) -> DownloaderPumpResult: ...

    def notify_client_bound(self) -> bool: ...

    def notify_runtime_package_required(self) -> bool: ...

    def resume_after_file_load(self) -> bool: ...

    def has_active_work(self) -> bool: ...

    def stop_for_host_deactivation(self) -> None: ...

    def panel_state(self) -> PanelState | None: ...

    def panel_event(
        self, *, window_pointer: int, area_pointer: int, x: float, y: float, kind: str
    ) -> PanelEventResult: ...

    def request_local_install(self, zip_path: Path) -> ErrorCode | None: ...


@dataclass(frozen=True, slots=True)
class WebHostDrawLoopTick:
    """Summary of one draw handler tick."""

    active_session_ids: tuple[str, ...]
    draw_result_count: int
    pumped_messages: int
    failed_draw: bool = False
    failed_pump_sessions: tuple[str, ...] = ()
    tagged_redraw: bool = False


__all__ = [
    "DownloaderPumpResult",
    "DrawCallback",
    "DrawVisibleSessionsCallback",
    "TimerCallback",
    "WebHostDownloaderPort",
    "WebHostDrawLoopTick",
    "WebHostLoopBackend",
    "WebHostLoopPort",
]
