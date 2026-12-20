"""Single authority for physical visible-surface generations."""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ....contracts.availability import WebRuntimePackageInfo
from ....contracts.errors import WebSessionErrorCode, ignore_exception
from ....contracts.session import (
    _TERMINAL_SESSION_STATUSES,
    WebSessionInfo,
    WebSessionRequest,
    WebSessionStatus,
)
from ....native.abi import NativeTeardownStatus
from ....native.platforms import NativeBridgePlatform
from ...helper.ports import HelperSessionRegistryPort
from ..state.store import WebSessionStore
from .model import (
    AssembleVisibleSurface,
    PendingSurfaceRebuild,
    PendingVisibleOpen,
    PhysicalSurfaceDiagnostic,
    PhysicalSurfaceGeneration,
    PhysicalSurfaceState,
    begin_physical_drain,
    drain_watchdog_expired,
    new_diagnostics,
    new_generation_map,
    new_pending_queue,
    new_pending_rebuilds,
    physical_diagnostic,
    terminal_physical_message,
    transition_physical,
)
from .native_bridge import SurfaceBridgeCoordinator

_LIFECYCLE_TICK_SECONDS = 0.05
_MACOS_RUNTIME_IDLE_SECONDS = 60.0

HelperCloseStatus = Literal["complete", "pending", "terminal"]
LifecycleTimerCallback = Callable[[], float | None]
LifecycleScheduler = Callable[[LifecycleTimerCallback], None]


@dataclass(slots=True)
class VisibleSurfaceLifecycle:
    session_store: WebSessionStore
    helper_registry: HelperSessionRegistryPort
    surface_bridge: SurfaceBridgeCoordinator
    assemble: AssembleVisibleSurface
    scheduler: LifecycleScheduler | None = None
    clock: Callable[[], float] = time.monotonic
    on_generation_finished: Callable[[str], None] | None = None
    poll_helpers: Callable[[], None] | None = None
    on_generation_terminal: Callable[[str, WebSessionErrorCode, str], None] | None = None
    _quarantined_sessions: set[str] = field(default_factory=set[str])
    _generations: dict[str, PhysicalSurfaceGeneration] = field(default_factory=new_generation_map)
    _pending: OrderedDict[tuple[str, str], PendingVisibleOpen] = field(default_factory=new_pending_queue)
    _pending_rebuilds: dict[str, PendingSurfaceRebuild] = field(default_factory=new_pending_rebuilds)
    _diagnostics: deque[PhysicalSurfaceDiagnostic] = field(default_factory=new_diagnostics)
    _timer_scheduled: bool = False
    _timer_callback: LifecycleTimerCallback | None = None
    _idle_deadline_monotonic: float | None = None
    _last_platform_name: str | None = None
    _idle_helper_stop_requested: bool = False
    _force_runtime_release: bool = False
    _bridge_shutdown_in_progress: bool = False

    def pending_session_for_window(self, request: WebSessionRequest) -> str | None:
        key = self._queue_key(request)
        pending = self._pending.get(key)
        return None if pending is None else pending.session_id

    def enqueue(
        self,
        session: WebSessionInfo,
        *,
        generation: str,
        web_root: Path,
        layout: NativeBridgePlatform,
        runtime_package: WebRuntimePackageInfo,
        create_requested_message: str,
    ) -> WebSessionInfo:
        """Append one intent, or update the same window without changing its order."""

        self._cancel_idle_release()
        queue_key = self._queue_key(session)
        entry = PendingVisibleOpen(
            session_id=session.session_id,
            queue_key=queue_key,
            generation=generation,
            web_root=web_root,
            layout=layout,
            runtime_package=runtime_package,
            create_requested_message=create_requested_message,
        )
        self._pending[queue_key] = entry
        self._last_platform_name = layout.platform_name
        self._drain_one_pending()
        self._ensure_timer()
        return self.session_store.get_session(session.session_id) or session

    def update_pending(
        self,
        session_id: str,
        request: WebSessionRequest,
        *,
        generation: str,
        web_root: Path,
        layout: NativeBridgePlatform,
        runtime_package: WebRuntimePackageInfo,
        create_requested_message: str,
    ) -> WebSessionInfo:
        session = self.session_store.update_slot_pending_request(session_id, request)
        queue_key = self._queue_key(request)
        existing_key = self._pending_key_for_session(session_id)
        if existing_key is None:
            return session
        replacement = PendingVisibleOpen(
            session_id=session_id,
            queue_key=queue_key,
            generation=generation,
            web_root=web_root,
            layout=layout,
            runtime_package=runtime_package,
            create_requested_message=create_requested_message,
        )
        if existing_key != queue_key:
            raise RuntimeError("A queued Web window intent cannot change its FIFO identity.")
        self._pending[existing_key] = replacement
        self._last_platform_name = layout.platform_name
        return session

    def activate(self, session_id: str) -> None:
        generation = self._generations.get(session_id)
        if generation is None:
            return
        if generation.state is PhysicalSurfaceState.PREPARING:
            self._transition(generation, PhysicalSurfaceState.ACTIVE)

    def contains_rebuild(self, session_id: str) -> bool:
        return session_id in self._pending_rebuilds

    def has_pending_surface(self, session_id: str) -> bool:
        return self._pending_key_for_session(session_id) is not None or self.contains_rebuild(session_id)

    def rebuild(
        self,
        session_id: str,
        *,
        helper_close_status: HelperCloseStatus,
        generation: str,
        web_root: Path,
        layout: NativeBridgePlatform,
        runtime_package: WebRuntimePackageInfo,
        create_requested_message: str,
    ) -> WebSessionInfo:
        """Drain the old generation before rebuilding the same logical session."""

        session = self.session_store.get_session(session_id)
        current = self._generations.get(session_id)
        if session is None or current is None:
            raise RuntimeError(f"Visible surface generation was not found for rebuild: {session_id}")
        if current.state in {PhysicalSurfaceState.PREPARING, PhysicalSurfaceState.ACTIVE}:
            begin_physical_drain(current, now=self.clock())
        self._pending_rebuilds[session_id] = PendingSurfaceRebuild(
            session_id=session_id,
            generation=generation,
            web_root=web_root,
            layout=layout,
            runtime_package=runtime_package,
            create_requested_message=create_requested_message,
        )
        current.helper_close_complete = current.helper_close_complete or helper_close_status == "complete"
        if helper_close_status == "terminal":
            self._quarantine(current, "Visible surface rebuild teardown reached a terminal state.")
        self._ensure_timer()
        return self.session_store.get_session(session_id) or session

    def retire(
        self,
        session_id: str,
        *,
        helper_close_status: HelperCloseStatus,
        error_code: WebSessionErrorCode | None = None,
        message: str = "Web session closed.",
        stop_idle_helper: bool = False,
    ) -> WebSessionInfo:
        """Logically terminate now while retaining the physical slot until safe."""

        session = self.session_store.get_session(session_id)
        if session is None:
            raise RuntimeError(f"Unknown Web session generation: {session_id}")
        pending_key = self._pending_key_for_session(session_id)
        retired_pending = pending_key is not None
        if pending_key is not None:
            self._pending.pop(pending_key, None)
            self._drain_one_pending()
        self._pending_rebuilds.pop(session_id, None)
        generation = self._generations.get(session_id)
        if generation is None or session.slot.slot_id is None:
            terminal = self._mark_logical_terminal(
                session_id,
                error_code=error_code,
                message=message,
                release_slot=True,
            )
            if retired_pending and self.on_generation_finished is not None:
                self.on_generation_finished(session_id)
            self._idle_helper_stop_requested = self._idle_helper_stop_requested or stop_idle_helper
            self._maybe_begin_idle_release()
            return terminal

        if generation.state in {PhysicalSurfaceState.PREPARING, PhysicalSurfaceState.ACTIVE}:
            begin_physical_drain(generation, now=self.clock())
        generation.helper_close_complete = generation.helper_close_complete or helper_close_status == "complete"
        generation.stop_idle_helper = generation.stop_idle_helper or stop_idle_helper
        terminal = self._mark_logical_terminal(
            session_id,
            error_code=error_code,
            message=message,
            release_slot=False,
        )
        if helper_close_status == "terminal":
            self._quarantine(generation, "Web physical slot teardown reached a terminal state.")
        self._ensure_timer()
        return self.session_store.get_session(session_id) or terminal

    def advance(self, *, valid_gpu_context: bool, helpers_synced: bool = False) -> None:
        """Perform bounded progress; valid draw calls count as GPU cleanup attempts."""

        if self.poll_helpers is not None and not helpers_synced:
            self.poll_helpers()
        for generation in tuple(self._generations.values()):
            if generation.state is PhysicalSurfaceState.PREPARING:
                session = self.session_store.get_session(generation.session_id)
                if session is not None and session.status is WebSessionStatus.RUNNING:
                    self._transition(generation, PhysicalSurfaceState.ACTIVE)
            elif generation.state is PhysicalSurfaceState.DRAINING:
                self._advance_generation(generation, valid_gpu_context=valid_gpu_context)
        self._drain_one_pending()
        self._advance_idle_release()

    def has_pending_work(self) -> bool:
        return self.has_pending_transitions() or bool(self.helper_registry.read_page_faults())

    def has_pending_transitions(self) -> bool:
        return bool(
            self._pending
            or self._pending_rebuilds
            or any(
                generation.state in {PhysicalSurfaceState.PREPARING, PhysicalSurfaceState.DRAINING}
                for generation in self._generations.values()
            )
            or self._idle_deadline_monotonic is not None
            or self.helper_registry.has_stopping_helpers()
        )

    def can_acknowledge_page_fault(self, session_id: str) -> bool:
        return session_id not in self.owned_session_ids() and session_id not in self._quarantined_sessions

    def needs_draw_context(self) -> bool:
        return any(
            generation.state is PhysicalSurfaceState.DRAINING
            and (not generation.native_stop_requested or generation.native_status is NativeTeardownStatus.PENDING)
            for generation in self._generations.values()
        )

    def snapshot(self) -> tuple[PhysicalSurfaceGeneration, ...]:
        return tuple(self._generations.values())

    def diagnostics(self) -> tuple[PhysicalSurfaceDiagnostic, ...]:
        return tuple(self._diagnostics)

    def owned_session_ids(self) -> tuple[str, ...]:
        pending_ids = tuple(item.session_id for item in self._pending.values())
        generation_ids = tuple(self._generations)
        return tuple(dict.fromkeys((*pending_ids, *generation_ids)))

    def request_runtime_release(self, *, immediate: bool) -> NativeTeardownStatus:
        """Release the physical runtime after every owned generation drains."""

        self._force_runtime_release = self._force_runtime_release or immediate
        self._maybe_begin_idle_release()
        self._ensure_timer()
        if self._generations or self._pending_rebuilds or self._idle_deadline_monotonic is not None:
            return NativeTeardownStatus.PENDING
        return self.surface_bridge.prepare_for_slot_start()

    def _drain_one_pending(self) -> None:
        if not self._pending:
            return
        queue_key, pending = next(iter(self._pending.items()))
        session = self.session_store.get_session(pending.session_id)
        if session is None or session.status in _TERMINAL_SESSION_STATUSES:
            self._pending.pop(queue_key, None)
            if self.on_generation_finished is not None:
                self.on_generation_finished(pending.session_id)
            return
        bridge_status = self.surface_bridge.prepare_for_slot_start()
        if bridge_status is NativeTeardownStatus.PENDING:
            return
        if bridge_status is NativeTeardownStatus.TERMINAL:
            for waiting in tuple(self._pending.values()):
                self.session_store.mark_session_error(
                    waiting.session_id,
                    code=WebSessionErrorCode.NATIVE_BRIDGE_NOT_READY,
                    message="Native Web bridge teardown is terminal; the pending window cannot open.",
                )
                if self.on_generation_finished is not None:
                    self.on_generation_finished(waiting.session_id)
            self._pending.clear()
            return
        assigned = self.session_store.reserve_pending_slot(
            pending.session_id,
            unavailable_slot_ids=self.surface_bridge.unavailable_slot_ids(),
        )
        if assigned is None or assigned.slot.slot_id is None:
            self._fail_queue_if_capacity_exhausted()
            return
        self._pending.pop(queue_key, None)
        now = self.clock()
        generation = PhysicalSurfaceGeneration(
            session_id=assigned.session_id,
            slot_id=assigned.slot.slot_id,
            generation=pending.generation,
            state=PhysicalSurfaceState.FREE,
            started_monotonic=now,
            last_progress_monotonic=now,
        )
        self._generations[assigned.session_id] = generation
        self._transition(generation, PhysicalSurfaceState.PREPARING)
        result = self.assemble(
            assigned,
            slot_id=generation.slot_id,
            web_root=pending.web_root,
            layout=pending.layout,
            runtime_package=pending.runtime_package,
            create_requested_message=pending.create_requested_message,
        )
        if result.status in _TERMINAL_SESSION_STATUSES:
            return

    def _advance_generation(
        self,
        generation: PhysicalSurfaceGeneration,
        *,
        valid_gpu_context: bool,
    ) -> None:
        now = self.clock()
        if not generation.helper_close_complete:
            helper_status = self.helper_registry.poll_session_close(generation.session_id)
            if helper_status == "complete":
                generation.helper_close_complete = True
                generation.last_progress_monotonic = now
            elif helper_status == "terminal":
                self._quarantine(
                    generation,
                    "CEF surface close could not be confirmed; physical slot quarantined.",
                    error_code=WebSessionErrorCode.HELPER_UNAVAILABLE,
                )
                return

        if valid_gpu_context or self._force_runtime_release:
            previous_native = generation.native_status
            if generation.native_stop_requested:
                generation.native_status = self.surface_bridge.slot_teardown_status(slot_id=generation.slot_id)
            else:
                generation.native_stop_requested = True
                generation.native_status = self.surface_bridge.stop_slot(slot_id=generation.slot_id)
            if generation.native_status != previous_native:
                generation.last_progress_monotonic = now
        if generation.native_status is NativeTeardownStatus.TERMINAL:
            self._quarantine(
                generation,
                "Native GPU teardown reached a terminal state; physical slot quarantined.",
                error_code=WebSessionErrorCode.NATIVE_BRIDGE_NOT_READY,
            )
            return
        if generation.helper_close_complete and generation.native_status is NativeTeardownStatus.COMPLETE:
            self._complete(generation)
            return

        if drain_watchdog_expired(generation, now=now, valid_gpu_context=valid_gpu_context):
            error_code = (
                WebSessionErrorCode.HELPER_UNAVAILABLE
                if not generation.helper_close_complete and generation.native_status is NativeTeardownStatus.COMPLETE
                else WebSessionErrorCode.NATIVE_BRIDGE_NOT_READY
            )
            self._quarantine(
                generation,
                "Physical slot made no progress after bounded helper, transport and GPU cleanup rechecks.",
                error_code=error_code,
            )

    def _complete(self, generation: PhysicalSurfaceGeneration) -> None:
        if self.poll_helpers is not None:
            self.poll_helpers()
        rebuild = self._pending_rebuilds.pop(generation.session_id, None)
        if rebuild is not None:
            self._restart_after_drain(generation, rebuild)
            return
        self._transition(generation, PhysicalSurfaceState.FREE)
        self.session_store.finish_physical_slot(
            generation.session_id,
            message="Web session closed; physical slot teardown completed.",
        )
        self._record_diagnostic(generation, "Physical generation teardown completed.")
        self._idle_helper_stop_requested = self._idle_helper_stop_requested or generation.stop_idle_helper
        self._forget_generation(generation)
        self._maybe_begin_idle_release()
        self._drain_one_pending()

    def _restart_after_drain(
        self,
        previous: PhysicalSurfaceGeneration,
        rebuild: PendingSurfaceRebuild,
    ) -> None:
        session = self.session_store.get_session(previous.session_id)
        if session is None or session.status in _TERMINAL_SESSION_STATUSES:
            self._transition(previous, PhysicalSurfaceState.FREE)
            self.session_store.finish_physical_slot(
                previous.session_id,
                message="Web surface rebuild was cancelled after physical teardown.",
            )
            self._record_diagnostic(previous, "Surface rebuild was cancelled after teardown.")
            self._forget_generation(previous)
            self._maybe_begin_idle_release()
            return
        now = self.clock()
        self._transition(previous, PhysicalSurfaceState.FREE)
        self._record_diagnostic(previous, "Old surface generation drained before rebuild.")
        replacement = PhysicalSurfaceGeneration(
            session_id=previous.session_id,
            slot_id=previous.slot_id,
            generation=rebuild.generation,
            state=PhysicalSurfaceState.FREE,
            started_monotonic=now,
            last_progress_monotonic=now,
        )
        self._generations[replacement.session_id] = replacement
        self._transition(replacement, PhysicalSurfaceState.PREPARING)
        result = self.assemble(
            session,
            slot_id=replacement.slot_id,
            web_root=rebuild.web_root,
            layout=rebuild.layout,
            runtime_package=rebuild.runtime_package,
            create_requested_message=rebuild.create_requested_message,
            reset_diagnostics_on_success=True,
        )
        if result.status in _TERMINAL_SESSION_STATUSES:
            return

    def _quarantine(
        self,
        generation: PhysicalSurfaceGeneration,
        message: str,
        *,
        error_code: WebSessionErrorCode = WebSessionErrorCode.NATIVE_BRIDGE_NOT_READY,
    ) -> None:
        self._quarantined_sessions.add(generation.session_id)
        if generation.state is not PhysicalSurfaceState.QUARANTINED:
            self._transition(generation, PhysicalSurfaceState.QUARANTINED)
        session = self.session_store.get_session(generation.session_id)
        should_report_terminal = session is not None and session.error_code is None
        if session is not None and session.status not in _TERMINAL_SESSION_STATUSES:
            self.session_store.mark_session_error(
                generation.session_id,
                code=error_code,
                message=message,
                release_slot=False,
            )
        self._pending_rebuilds.pop(generation.session_id, None)
        detailed_message = self._terminal_message(generation, message)
        if should_report_terminal and self.on_generation_terminal is not None:
            self.on_generation_terminal(generation.session_id, error_code, detailed_message)
        self.session_store.finish_physical_slot(
            generation.session_id,
            quarantined=True,
            terminal_error_code=error_code,
            message=detailed_message,
        )
        self._record_diagnostic(generation, detailed_message)
        self._idle_helper_stop_requested = self._idle_helper_stop_requested or generation.stop_idle_helper
        self._forget_generation(generation)
        self._fail_queue_if_capacity_exhausted()
        self._maybe_begin_idle_release()
        self._drain_one_pending()

    def _forget_generation(self, generation: PhysicalSurfaceGeneration) -> None:
        self._generations.pop(generation.session_id, None)
        if self.on_generation_finished is not None:
            self.on_generation_finished(generation.session_id)

    def _mark_logical_terminal(
        self,
        session_id: str,
        *,
        error_code: WebSessionErrorCode | None,
        message: str,
        release_slot: bool,
    ) -> WebSessionInfo:
        if error_code is None:
            return self.session_store.close(session_id, release_slot=release_slot)
        return self.session_store.mark_session_error(
            session_id,
            code=error_code,
            message=message,
            release_slot=release_slot,
        )

    def _fail_queue_if_capacity_exhausted(self) -> None:
        capacity = self.session_store.summary().max_slots
        if self.session_store.quarantined_slot_count() < capacity:
            return
        for pending in tuple(self._pending.values()):
            self.session_store.mark_session_error(
                pending.session_id,
                code=WebSessionErrorCode.NATIVE_BRIDGE_NOT_READY,
                message="All physical Web slots are quarantined; the pending window cannot open.",
            )
            if self.on_generation_finished is not None:
                self.on_generation_finished(pending.session_id)
        self._pending.clear()

    def _maybe_begin_idle_release(self) -> None:
        if self._generations or self._pending_rebuilds:
            return
        if self._pending and not self._force_runtime_release:
            return
        if self._idle_helper_stop_requested and not self._pending:
            self.helper_registry.begin_stop_idle_helpers()
            self._idle_helper_stop_requested = False
        if self.helper_registry.has_stopping_helpers():
            self._ensure_timer()
        if self._force_runtime_release:
            status = self.surface_bridge.shutdown_bridge()
            self._bridge_shutdown_in_progress = status is NativeTeardownStatus.PENDING
            self._idle_deadline_monotonic = self.clock() if status is NativeTeardownStatus.PENDING else None
            if status is not NativeTeardownStatus.PENDING:
                self._force_runtime_release = False
            if self._idle_deadline_monotonic is not None:
                self._ensure_timer()
            return
        if self._last_platform_name == "macos":
            self._idle_deadline_monotonic = self.clock() + _MACOS_RUNTIME_IDLE_SECONDS
            self._ensure_timer()
            return
        # Windows keeps the process-owned bridge ready until explicit runtime release.

    def _advance_idle_release(self) -> None:
        deadline = self._idle_deadline_monotonic
        pending_open_blocks_release = (
            self._pending and not self._force_runtime_release and not self._bridge_shutdown_in_progress
        )
        if deadline is None or self._generations or pending_open_blocks_release or self.clock() < deadline:
            return
        status = self.surface_bridge.shutdown_bridge()
        self._bridge_shutdown_in_progress = status is NativeTeardownStatus.PENDING
        if status is NativeTeardownStatus.COMPLETE:
            self._idle_deadline_monotonic = None
            self._force_runtime_release = False
            self._drain_one_pending()
        elif status is NativeTeardownStatus.TERMINAL:
            self._idle_deadline_monotonic = None
            self._force_runtime_release = False
            self._drain_one_pending()

    def _cancel_idle_release(self) -> None:
        if self._bridge_shutdown_in_progress:
            self._idle_deadline_monotonic = self.clock()
            return
        self._idle_deadline_monotonic = None

    def _ensure_timer(self) -> None:
        if self.scheduler is None or self._timer_scheduled:
            return
        if self._timer_callback is None:
            self._timer_callback = self._timer_tick
        try:
            self.scheduler(self._timer_callback)
        except RuntimeError as exc:
            ignore_exception(
                "WebSurfaceLifecycle",
                exc,
                "failed to schedule visible-surface lifecycle progression",
                throttle_key="WebSurfaceLifecycle:schedule",
            )
            return
        self._timer_scheduled = True

    def _timer_tick(self) -> float | None:
        self.advance(valid_gpu_context=False)
        self.helper_registry.poll_stopping_helpers()
        if self.has_pending_work():
            return _LIFECYCLE_TICK_SECONDS
        self._timer_scheduled = False
        return None

    def _pending_key_for_session(self, session_id: str) -> tuple[str, str] | None:
        return next((key for key, pending in self._pending.items() if pending.session_id == session_id), None)

    @staticmethod
    def _queue_key(request: WebSessionRequest | WebSessionInfo) -> tuple[str, str]:
        return request.plugin_id, request.window_key or request.client_key

    @staticmethod
    def _transition(
        generation: PhysicalSurfaceGeneration,
        target: PhysicalSurfaceState,
    ) -> None:
        transition_physical(generation, target)

    def _record_diagnostic(
        self,
        generation: PhysicalSurfaceGeneration,
        message: str,
    ) -> None:
        self._diagnostics.append(physical_diagnostic(generation, now=self.clock(), message=message))

    def _terminal_message(
        self,
        generation: PhysicalSurfaceGeneration,
        message: str,
    ) -> str:
        capacity = self.session_store.summary().max_slots
        remaining = max(0, capacity - self.session_store.quarantined_slot_count() - 1)
        return terminal_physical_message(
            generation,
            now=self.clock(),
            remaining_slots=remaining,
            message=message,
        )


__all__ = [
    "PendingVisibleOpen",
    "PhysicalSurfaceDiagnostic",
    "PhysicalSurfaceGeneration",
    "PhysicalSurfaceState",
    "VisibleSurfaceLifecycle",
]
