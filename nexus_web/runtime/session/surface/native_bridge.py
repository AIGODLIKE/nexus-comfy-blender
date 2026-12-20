"""Native surface bridge adapter and draw coordination."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ....cef.protocol import expected_surface_frame_size
from ....contracts.errors import ignore_exception
from ....contracts.native_surface import WebFrameChannelConfig, WebSlotStartResult
from ....contracts.session import (
    _TERMINAL_SESSION_STATUSES,
    WebDrawDiagnosticsSnapshot,
    WebFrameDrawResult,
    WebSessionInfo,
    WebSessionStatus,
)
from ....identity.paths import WebDataScope, timing_log_path_for_scope
from ....native.abi import NativeTeardownStatus
from ....native.platforms import NativeBridgePlatform, current_native_bridge_platform
from ...timing import TimingDetail, WebTimingEvent, write_session_timing_summary, write_timing_event
from ..state.store import WebSessionStore
from .diagnostics import WebDrawDiagnosticsStore

_BRIDGE_RELEASE_EXCEPTIONS = (RuntimeError, OSError)
TeardownTimerCallback = Callable[[], float | None]
TeardownScheduler = Callable[[TeardownTimerCallback], None]


class NativeSessionBridge(Protocol):
    """Operations and symbol identity required by session orchestration."""

    symbol_pdb_guid: str | None
    symbol_pdb_age: int | None
    symbol_target_set: str | None
    symbol_required_set_hash: int | None

    def start_slot(
        self,
        *,
        slot_id: int,
        frame_channel: WebFrameChannelConfig,
    ) -> WebSlotStartResult: ...

    def stop_slot(self, *, slot_id: int) -> NativeTeardownStatus: ...

    def shutdown(self) -> NativeTeardownStatus: ...

    def draw_slot(
        self,
        *,
        slot_id: int,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> WebFrameDrawResult: ...


NativeBridgeLoader = Callable[[Path, NativeBridgePlatform], NativeSessionBridge]
NativeBridgeSymbolMatcher = Callable[[NativeSessionBridge, Path, NativeBridgePlatform], bool]


def _new_draw_log_counts() -> dict[str, int]:
    return {}


def _new_pending_stop_slots() -> set[int]:
    return set()


def _new_terminal_stop_slots() -> set[int]:
    return set()


@dataclass(frozen=True, slots=True)
class WebSessionDrawResult:
    """One draw result paired with its owning session."""

    session_id: str
    result: WebFrameDrawResult


@dataclass(slots=True)
class SurfaceBridgeCoordinator:
    """Own the native Route A bridge and draw Web slots."""

    runtime_id: str
    bridge_loader: NativeBridgeLoader
    bridge_symbol_matcher: NativeBridgeSymbolMatcher
    process_token: str | None = None
    teardown_scheduler: TeardownScheduler | None = None
    _surface_bridge: NativeSessionBridge | None = None
    _draw_diagnostics: WebDrawDiagnosticsStore = field(default_factory=WebDrawDiagnosticsStore)
    _draw_log_counts: dict[str, int] = field(default_factory=_new_draw_log_counts)
    _pending_stop_slots: set[int] = field(default_factory=_new_pending_stop_slots)
    _terminal_stop_slots: set[int] = field(default_factory=_new_terminal_stop_slots)
    _teardown_terminal_reported: bool = False
    _shutdown_requested: bool = False
    _shutdown_terminal: bool = False

    def start_slot(
        self,
        *,
        web_root: Path,
        layout: NativeBridgePlatform,
        slot_id: int,
        frame_channel: WebFrameChannelConfig,
    ) -> WebSlotStartResult:
        """Create the native receive endpoint for one slot."""

        # validate_symbols=True at slot creation: if the loaded bridge's PDB
        # fingerprint no longer matches Blender's GPU symbols we need to know
        # before the surface is wired up, not at the first draw call.
        shutdown_status = self.prepare_for_slot_start()
        if shutdown_status is not NativeTeardownStatus.COMPLETE:
            return WebSlotStartResult(
                ok=False,
                status=1,
                message=(
                    "Native Web bridge shutdown is still pending."
                    if shutdown_status is NativeTeardownStatus.PENDING
                    else "Native Web bridge shutdown reached a terminal GPU state."
                ),
            )
        if slot_id in self._pending_stop_slots:
            return WebSlotStartResult(
                ok=False,
                status=1,
                message="Native Web slot teardown is still pending.",
            )
        if slot_id in self._terminal_stop_slots:
            return WebSlotStartResult(
                ok=False,
                status=1,
                message="Native Web slot teardown reached a terminal GPU state.",
            )
        bridge = self._bridge_for(web_root, layout, validate_symbols=True)
        if bridge is None:
            return WebSlotStartResult(
                ok=False,
                status=1,
                message="Native Web bridge replacement is blocked by incomplete GPU teardown.",
            )
        return bridge.start_slot(
            slot_id=slot_id,
            frame_channel=frame_channel,
        )

    def stop_slot(self, *, slot_id: int) -> NativeTeardownStatus:
        """Release one native slot when the bridge has been loaded."""

        if slot_id in self._terminal_stop_slots:
            return NativeTeardownStatus.TERMINAL
        bridge = self._surface_bridge
        if bridge is None:
            return NativeTeardownStatus.COMPLETE
        try:
            status = bridge.stop_slot(slot_id=slot_id)
            self._record_stop_status(slot_id, status)
            return status
        except _BRIDGE_RELEASE_EXCEPTIONS as exc:
            ignore_exception(
                "WebBridge",
                exc,
                f"failed to stop native Web slot {slot_id}",
                throttle_key=f"WebBridge:stop_slot:{slot_id}",
            )
            self._record_stop_status(slot_id, NativeTeardownStatus.TERMINAL)
            return NativeTeardownStatus.TERMINAL

    def unavailable_slot_ids(self) -> frozenset[int]:
        """Return slots that still cannot be reused without advancing GPU work."""

        return frozenset(self._pending_stop_slots | self._terminal_stop_slots)

    def prepare_for_slot_start(self) -> NativeTeardownStatus:
        """Report whether new slots may start without advancing GPU teardown."""

        if self._shutdown_terminal:
            return NativeTeardownStatus.TERMINAL
        if not self._shutdown_requested:
            return NativeTeardownStatus.COMPLETE
        return NativeTeardownStatus.PENDING

    def slot_teardown_status(self, *, slot_id: int) -> NativeTeardownStatus:
        """Advance and report teardown for one previously stopped slot."""

        if slot_id in self._terminal_stop_slots:
            return NativeTeardownStatus.TERMINAL
        if slot_id not in self._pending_stop_slots:
            return NativeTeardownStatus.COMPLETE
        return self.stop_slot(slot_id=slot_id)

    def shutdown_bridge(self) -> NativeTeardownStatus:
        """Release every native endpoint owned by the loaded bridge."""

        bridge = self._surface_bridge
        if bridge is None:
            self._shutdown_requested = False
            self._shutdown_terminal = False
            return NativeTeardownStatus.COMPLETE
        self._shutdown_requested = True
        self._shutdown_terminal = False
        try:
            self._reap_stopped_slots()
            status = bridge.shutdown()
        except _BRIDGE_RELEASE_EXCEPTIONS as exc:
            ignore_exception(
                "WebBridge",
                exc,
                "failed to shutdown native Web bridge",
                throttle_key="WebBridge:shutdown",
            )
            self._shutdown_requested = False
            self._shutdown_terminal = True
            return NativeTeardownStatus.TERMINAL
        if status is NativeTeardownStatus.COMPLETE:
            self._surface_bridge = None
            self._pending_stop_slots.clear()
            self._terminal_stop_slots.clear()
            self._teardown_terminal_reported = False
            self._shutdown_requested = False
            self._shutdown_terminal = False
        elif status is NativeTeardownStatus.TERMINAL:
            self._shutdown_requested = False
            self._shutdown_terminal = True
            self._report_teardown_terminal("native Web bridge shutdown reached a terminal GPU state")
        return status

    def draw_visible_session_results(
        self,
        *,
        store: WebSessionStore,
        session_ids: tuple[str, ...],
        web_root: Path,
        display_refresh_hz: float | None = None,
    ) -> tuple[WebSessionDrawResult, ...]:
        """Draw visible sessions and keep each result paired with its session."""

        self._reap_stopped_slots()
        if self._shutdown_requested or self._shutdown_terminal:
            return ()
        layout = current_native_bridge_platform()
        if layout is None or not session_ids:
            return ()
        # validate_symbols=False: symbol staleness is checked at slot creation;
        # re-checking every draw frame would probe the PDB on every Blender redraw.
        bridge = self._bridge_for(web_root, layout, validate_symbols=False)
        assert bridge is not None
        results: list[WebSessionDrawResult] = []
        for session_id in session_ids:
            # Direct O(1) lookup per visible id: list_sessions() also snapshots
            # every retained closed-session diagnostic, so rebuilding the full map
            # each draw frame just to pick session_ids wastes per-frame allocation.
            session = store.get_session(session_id)
            if session is None or session.slot.slot_id is None or session.status in _TERMINAL_SESSION_STATUSES:
                continue
            attempt_index = self._next_draw_log_index(session_id)
            self._record_draw_attempt(
                session,
                attempt_index=attempt_index,
                draw_path="visible",
                rect=f"{session.rect.x},{session.rect.y} {session.rect.width}x{session.rect.height}",
            )
            result = bridge.draw_slot(
                slot_id=session.slot.slot_id,
                x=session.rect.x,
                y=session.rect.y,
                width=session.rect.width,
                height=session.rect.height,
            )
            results.append(WebSessionDrawResult(session_id=session_id, result=result))
            self._draw_diagnostics.record_session_draw_result(
                session_id,
                result,
                display_refresh_hz=session.display_refresh_hz or display_refresh_hz,
                cef_target_fps=session.cef_target_fps,
            )
            self._record_draw_result(
                session,
                result,
                attempt_index=attempt_index,
                draw_path="visible",
            )
            self._accept_fresh_frame(store, session, result)
        return tuple(results)

    def _accept_fresh_frame(self, store: WebSessionStore, session: WebSessionInfo, result: WebFrameDrawResult) -> None:
        if result.ok and result.fresh_frame:
            store.record_geometry_frame_progress(session.session_id)
        if (
            result.ok
            and result.fresh_frame
            and (result.surface_width, result.surface_height)
            == expected_surface_frame_size(
                session.css_viewport_size.width,
                session.css_viewport_size.height,
                session.scale_factor,
            )
        ):
            promoted = store.mark_first_frame_ready(session.session_id, result.message) is not None
            self._record_first_frame_if_needed(session, result, session_running=promoted)

    def draw_diagnostics_snapshot(self) -> WebDrawDiagnosticsSnapshot:
        """Return runtime-owned Web draw diagnostics."""

        return self._draw_diagnostics.snapshot()

    def reset_draw_diagnostics(self, session_id: str | None = None) -> None:
        """Clear runtime-owned Web draw diagnostics."""

        self._draw_diagnostics.reset(session_id)
        if session_id is None:
            self._draw_log_counts.clear()
        else:
            self._draw_log_counts.pop(session_id, None)

    def loaded_bridge_matches_current_symbols(self, web_root: Path, layout: NativeBridgePlatform) -> bool:
        """Return whether the already-loaded bridge still matches current symbols."""

        bridge = self._surface_bridge
        if bridge is None:
            return True
        return self.bridge_symbol_matcher(bridge, web_root, layout)

    def _bridge_for(
        self,
        web_root: Path,
        layout: NativeBridgePlatform,
        *,
        validate_symbols: bool,
    ) -> NativeSessionBridge | None:
        bridge = self._surface_bridge
        if bridge is not None and validate_symbols and not self.bridge_symbol_matcher(bridge, web_root, layout):
            status = self.shutdown_bridge()
            if status is not NativeTeardownStatus.COMPLETE:
                return None
            bridge = None
        if bridge is None:
            bridge = self.bridge_loader(web_root, layout)
            self._surface_bridge = bridge
        return bridge

    def _record_stop_status(self, slot_id: int, status: NativeTeardownStatus) -> None:
        if status is NativeTeardownStatus.COMPLETE:
            self._pending_stop_slots.discard(slot_id)
            self._terminal_stop_slots.discard(slot_id)
            return
        if status is NativeTeardownStatus.PENDING:
            self._pending_stop_slots.add(slot_id)
            return
        self._pending_stop_slots.discard(slot_id)
        self._terminal_stop_slots.add(slot_id)
        self._report_teardown_terminal(f"native Web slot {slot_id} reached a terminal GPU state")

    def _reap_stopped_slots(self) -> None:
        bridge = self._surface_bridge
        if bridge is None or not self._pending_stop_slots:
            return
        for slot_id in tuple(self._pending_stop_slots):
            try:
                status = bridge.stop_slot(slot_id=slot_id)
            except _BRIDGE_RELEASE_EXCEPTIONS as exc:
                ignore_exception(
                    "WebBridge",
                    exc,
                    f"failed to reap native Web slot {slot_id}",
                    throttle_key=f"WebBridge:reap_slot:{slot_id}",
                )
                self._record_stop_status(slot_id, NativeTeardownStatus.TERMINAL)
                continue
            self._record_stop_status(slot_id, status)

    def _report_teardown_terminal(self, message: str) -> None:
        if self._teardown_terminal_reported:
            return
        self._teardown_terminal_reported = True
        ignore_exception(
            "WebBridge",
            RuntimeError(message),
            message,
            throttle_key="WebBridge:teardown_terminal",
        )

    def _record_first_frame_if_needed(
        self,
        session: WebSessionInfo,
        result: WebFrameDrawResult,
        *,
        session_running: bool,
    ) -> None:
        if session.status != WebSessionStatus.WAITING_FIRST_FRAME:
            return
        helper_key = session.helper_key
        browser_state_key = session.browser_state_key
        source_kind = session.source.kind.value
        path = timing_log_path_for_scope(
            WebDataScope(
                runtime_id=self.runtime_id,
                helper_key=helper_key,
                browser_state_key=browser_state_key,
                process_token=self.process_token,
            )
        )
        detail: TimingDetail = {
            "message": result.message,
            "native_surface_id": result.native_surface_id,
            "surface_height": result.surface_height,
            "surface_width": result.surface_width,
        }
        write_timing_event(
            path,
            WebTimingEvent(
                event="host_first_frame_received",
                runtime_id=self.runtime_id,
                helper_key=helper_key,
                session_id=session.session_id,
                browser_state_key=browser_state_key,
                source_kind=source_kind,
                detail=detail,
            ),
        )
        if session_running:
            write_timing_event(
                path,
                WebTimingEvent(
                    event="session_running",
                    runtime_id=self.runtime_id,
                    helper_key=helper_key,
                    session_id=session.session_id,
                    browser_state_key=browser_state_key,
                    source_kind=source_kind,
                    detail={"message": result.message},
                ),
            )
        write_session_timing_summary(
            path,
            runtime_id=self.runtime_id,
            helper_key=helper_key,
            session_id=session.session_id,
            browser_state_key=browser_state_key,
            source_kind=source_kind,
        )

    def _next_draw_log_index(self, session_id: str) -> int:
        count = self._draw_log_counts.get(session_id, 0) + 1
        self._draw_log_counts[session_id] = count
        return count

    def _should_log_draw_attempt(self, attempt_index: int) -> bool:
        # Log every attempt for the first 20 draws (covers startup) and avoid
        # periodic synchronous disk I/O during ongoing interaction.
        return attempt_index <= 20

    def _should_log_draw_result(self, attempt_index: int, result: WebFrameDrawResult) -> bool:
        return (not result.ok) or attempt_index <= 20

    def _record_draw_attempt(
        self,
        session: WebSessionInfo,
        *,
        attempt_index: int,
        draw_path: str,
        rect: str,
    ) -> None:
        if not self._should_log_draw_attempt(attempt_index):
            return
        self._write_draw_event(
            session,
            event="native_draw_attempt",
            detail={
                "attempt": attempt_index,
                "draw_path": draw_path,
                "slot_id": -1 if session.slot.slot_id is None else session.slot.slot_id,
                "rect": rect,
                "css_viewport": f"{session.css_viewport_size.width}x{session.css_viewport_size.height}",
                "pixel_size": f"{session.pixel_size.width}x{session.pixel_size.height}",
                "scale_factor": session.scale_factor,
                "status": session.status.value,
            },
        )

    def _record_draw_result(
        self,
        session: WebSessionInfo,
        result: WebFrameDrawResult,
        *,
        attempt_index: int,
        draw_path: str,
    ) -> None:
        if not self._should_log_draw_result(attempt_index, result):
            return
        self._write_draw_event(
            session,
            event="native_draw_result",
            detail={
                "attempt": attempt_index,
                "draw_path": draw_path,
                "ok": result.ok,
                "status": result.status,
                "receive_status": result.receive_status,
                "import_status": result.import_status,
                "draw_status": result.draw_status,
                "native_surface_id": result.native_surface_id,
                "surface_size": f"{result.surface_width}x{result.surface_height}",
                "texture_size": f"{result.texture_size[0]}x{result.texture_size[1]}",
                "texture_ptr": result.texture_ptr,
                "draw_rect": (
                    f"{result.draw_rect[0]},{result.draw_rect[1]} {result.draw_rect[2]}x{result.draw_rect[3]}"
                ),
                "viewport": (f"{result.viewport[0]},{result.viewport[1]} {result.viewport[2]}x{result.viewport[3]}"),
                "message": result.message[:180],
            },
        )

    def _write_draw_event(
        self,
        session: WebSessionInfo,
        *,
        event: str,
        detail: TimingDetail,
    ) -> None:
        path = timing_log_path_for_scope(
            WebDataScope(
                runtime_id=self.runtime_id,
                helper_key=session.helper_key,
                browser_state_key=session.browser_state_key,
                process_token=self.process_token,
            )
        )
        write_timing_event(
            path,
            WebTimingEvent(
                event=event,
                runtime_id=self.runtime_id,
                helper_key=session.helper_key,
                session_id=session.session_id,
                browser_state_key=session.browser_state_key,
                source_kind=session.source.kind.value,
                detail=detail,
            ),
        )


__all__ = [
    "NativeSessionBridge",
    "SurfaceBridgeCoordinator",
    "WebSessionDrawResult",
]
