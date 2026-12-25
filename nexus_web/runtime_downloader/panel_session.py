"""Panel-facing state and actions for the runtime downloader controller."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from .controller_contracts import JobNotFoundError, RuntimeServiceGateway, StartupFailure
from .job_runtime import (
    DownloaderTrigger,
    JobSnapshot,
    PanelEventResult,
)
from .model import ErrorCode, TaskStatus, WorkStage
from .panel import PanelModel, PanelState, build_panel_model, panel_contains, panel_hit_button

if TYPE_CHECKING:
    from .controller import DownloaderController
    from .model import RuntimeArtifactTarget


class PanelSession:
    """Owns the in-memory panel view state for one downloader controller."""

    def __init__(
        self,
        host: DownloaderController,
        *,
        services: RuntimeServiceGateway,
        monotonic: Callable[[], float],
    ) -> None:
        self._host = host
        self._services = services
        self._monotonic = monotonic
        self._panel_area: tuple[int, int] | None = None
        self._visible = True
        self._pressed_button: str | None = None
        self._pressed_update_target: RuntimeArtifactTarget | None = None
        self._hovered_button: str | None = None
        self._eta_job_id: str | None = None
        self._eta_started_at: float | None = None
        self._eta_last_bytes: int | None = None
        self._eta_last_progress_at: float | None = None
        self._eta_progressed = False

    @property
    def visible(self) -> bool:
        """Return whether the card is currently shown."""

        return self._visible

    @property
    def drawing(self) -> bool:
        """Return whether the card currently owns a live draw area."""

        return self._visible and self._panel_area is not None

    def _place(self, trigger: DownloaderTrigger) -> None:
        """Place the card in a currently valid Blender window/area."""

        self.clear_area()
        self._panel_area = (trigger.window_pointer, trigger.area_pointer)

    def clear_area(self) -> None:
        """Forget the previous area and any pointer gestures started there."""

        self._panel_area = None
        self._pressed_button = None
        self._pressed_update_target = None
        self._hovered_button = None

    def refresh_for_bindings(self) -> None:
        """Reconcile plugin bindings, prompt state, and a live Blender draw area."""

        host = self._host
        has_bindings = self._services.has_active_plugin_bindings()
        if self._clear_inactive_prompt(has_bindings):
            return
        if not host._binding_observed:
            return
        self._refresh_prompt_state(has_bindings)
        if not host._prompt_pending and host.active_job_id is None and host.update_target is None:
            host._panel_target_pending = False
            self.clear_area()
            return
        if not self._visible:
            host._panel_target_pending = False
            return
        self._refresh_area()

    def reopen_for_runtime_requirement(self) -> None:
        """Allow a newly confirmed runtime-package incident to show the card."""

        self._visible = True
        self._hovered_button = None
        self._pressed_button = None

    def _clear_inactive_prompt(self, has_bindings: bool) -> bool:
        host = self._host
        if has_bindings or host.active_job_id is not None:
            return False
        host._binding_observed = False
        host._prompt_pending = False
        host._repair_required_override = False
        host._panel_target_pending = False
        host._updates.clear_repair_suppression()
        host._updates.clear_offer()
        host._clear_startup_failure()
        self.clear_area()
        return True

    def _refresh_prompt_state(self, has_bindings: bool) -> None:
        host = self._host
        if host.active_job_id is not None:
            return
        if host._recovery.has_work:
            host._prompt_pending = False
            return
        host._prompt_pending = (
            host._runtime_package_repair_required()
            and has_bindings
            and (host._prompt_pending or not host._startup_prompt_consumed)
        )

    def _refresh_area(self) -> None:
        host = self._host
        current = self._panel_area
        if current is not None and self._services.panel_frame(*current) is not None:
            self._accept_area()
            return
        trigger = self._services.preferred_panel_trigger()
        if trigger is None or self._services.panel_frame(trigger.window_pointer, trigger.area_pointer) is None:
            host._panel_target_pending = True
            self.clear_area()
            return
        self._place(trigger)
        self._accept_area()

    def _accept_area(self) -> None:
        host = self._host
        if self._panel_area is None:
            return
        if not self._services.ensure_panel_interaction(self._panel_area[0]):
            host._panel_target_pending = True
            self.clear_area()
            return
        host._panel_target_pending = False
        if host._prompt_pending:
            host._startup_prompt_consumed = True

    def state(self) -> PanelState | None:
        """Return the effective panel view, or None when no card should show."""

        if self._panel_area is None:
            return None
        host = self._host
        if host._prompt_pending:
            return self._prompt_state()
        update_target = host.update_target
        if update_target is not None:
            return self._update_state(update_target.size_bytes)
        job_id = host.active_job_id
        if job_id is None:
            return None
        return self._job_state(job_id)

    def _prompt_state(self) -> PanelState:
        host = self._host
        failure = host.startup_failure_for_prompt()
        assert self._panel_area is not None
        return PanelState(
            status=TaskStatus.PROMPT,
            stage=WorkStage.NONE,
            error_code=None if failure is None else failure.code,
            error_message=None if failure is None else failure.message,
            failure_reason=None if failure is None else failure.reason,
            failure_location=None if failure is None else failure.location,
            source=None if failure is None else failure.source,
            downloaded_bytes=0,
            total_bytes=None,
            speed_bytes_per_second=0.0,
            eta_seconds=None,
            offline_override=host.prompt_offline_override,
            download_cache_present=host.download_cache_present(),
            visible=self._visible,
            window_pointer=self._panel_area[0],
            area_pointer=self._panel_area[1],
            hovered_button=self._hovered_button,
            pressed_button=self._pressed_button,
        )

    def _update_state(self, size_bytes: int) -> PanelState:
        assert self._panel_area is not None
        target = self._host._updates.target
        error, forced_offline = self._host._updates.offer_feedback()
        failure = None if error is not None or target is None else self._host.startup_failure_for_update(target)
        return PanelState(
            status=TaskStatus.UPDATE_AVAILABLE,
            stage=WorkStage.NONE,
            error_code=error if error is not None else (None if failure is None else failure.code),
            error_message=None if failure is None else failure.message,
            failure_reason=None if failure is None else failure.reason,
            failure_location=None if failure is None else failure.location,
            source=None if failure is None else failure.source,
            downloaded_bytes=0,
            total_bytes=size_bytes,
            speed_bytes_per_second=0.0,
            eta_seconds=None,
            offline_override=forced_offline,
            download_cache_present=False,
            visible=self._visible,
            window_pointer=self._panel_area[0],
            area_pointer=self._panel_area[1],
            hovered_button=self._hovered_button,
            pressed_button=self._pressed_button,
            update_version_unknown=self._host._updates.version_unknown,
            current_runtime_version=self._host._updates.current_version,
            target_runtime_version=None if target is None else target.runtime_release_version,
        )

    def _job_state(self, job_id: str) -> PanelState | None:
        host = self._host
        assert self._panel_area is not None
        try:
            snapshot = host._job_snapshot(job_id)
        except JobNotFoundError:
            host._handle_missing_active_job(job_id)
            return self.state()
        failure = host.startup_failure_for_job(job_id)
        if failure is not None:
            return self._job_startup_failure_state(snapshot, failure)
        error_code = (
            ErrorCode.IN_USE
            if snapshot.status is TaskStatus.WAITING
            and snapshot.stage is WorkStage.NONE
            and host.waiting_for_runtime_release(job_id)
            else snapshot.error_code
        )
        approval_app = host._install_orchestrator.approval_app(job_id)
        speed, eta = self._track_download_progress(snapshot)
        return PanelState(
            status=snapshot.status,
            stage=snapshot.stage,
            error_code=error_code,
            error_message=snapshot.error_message,
            failure_reason=snapshot.failure_reason,
            failure_location=str(approval_app.parent) if approval_app is not None else snapshot.failure_location,
            failure_remaining=snapshot.failure_remaining,
            frame_confirmation_pending=host._install_orchestrator.waiting_for_frame(job_id),
            macos_approval_pending=approval_app is not None,
            source=snapshot.source,
            downloaded_bytes=snapshot.downloaded_bytes,
            total_bytes=snapshot.total_bytes,
            speed_bytes_per_second=speed,
            eta_seconds=eta,
            offline_override=False,
            download_cache_present=(
                not snapshot.worker_alive
                and snapshot.status in (TaskStatus.PAUSED, TaskStatus.ERROR)
                and host.download_cache_present()
            ),
            visible=self._visible,
            window_pointer=self._panel_area[0],
            area_pointer=self._panel_area[1],
            hovered_button=self._hovered_button,
            pressed_button=self._pressed_button,
        )

    def _job_startup_failure_state(self, snapshot: JobSnapshot, failure: StartupFailure) -> PanelState:
        assert self._panel_area is not None
        self._reset_eta_tracking()
        return PanelState(
            status=TaskStatus.ERROR,
            stage=snapshot.stage,
            error_code=failure.code,
            error_message=failure.message,
            failure_reason=failure.reason,
            failure_location=failure.location,
            source=failure.source if failure.source is not None else snapshot.source,
            downloaded_bytes=snapshot.downloaded_bytes,
            total_bytes=snapshot.total_bytes,
            speed_bytes_per_second=0.0,
            eta_seconds=None,
            offline_override=self._host.prompt_offline_override,
            download_cache_present=not snapshot.worker_alive and self._host.download_cache_present(),
            visible=self._visible,
            window_pointer=self._panel_area[0],
            area_pointer=self._panel_area[1],
            hovered_button=self._hovered_button,
            pressed_button=self._pressed_button,
        )

    def event(self, *, window_pointer: int, area_pointer: int, x: float, y: float, kind: str) -> PanelEventResult:
        """Handle one mouse event inside the card; returns the consumption result."""

        view = self.state()
        if view is None or not view.visible:
            self._clear_pressed_button(kind)
            return PanelEventResult(consumed=False)
        if (window_pointer, area_pointer) != (view.window_pointer, view.area_pointer):
            self._clear_pressed_button(kind)
            return PanelEventResult(consumed=False)
        frame = self._services.panel_frame(window_pointer, area_pointer)
        if frame is None:
            self._clear_pressed_button(kind)
            return PanelEventResult(consumed=False)
        model = build_panel_model(
            view,
            scale=frame.scale,
            offset_x=frame.offset_x,
            chinese=self._services.panel_uses_chinese(),
            measure=lambda text, size: self._services.measure_panel_text(text, int(size * frame.scale)),
        )
        if not panel_contains(model, x, y):
            self._clear_pressed_button(kind)
            return PanelEventResult(consumed=False)
        if kind == "move":
            self._hovered_button = panel_hit_button(model, x, y)
            return PanelEventResult(consumed=True)
        if kind in {"press", "consume"}:
            self._record_pointer_press(model, x=x, y=y, kind=kind)
            return PanelEventResult(consumed=True)
        if kind == "release":
            return self._release_pressed(panel_hit_button(model, x, y), view)
        return PanelEventResult(consumed=kind == "wheel")

    def _release_pressed(self, button: str | None, view: PanelState) -> PanelEventResult:
        pressed, self._pressed_button = self._pressed_button, None
        target, self._pressed_update_target = self._pressed_update_target, None
        if button is None or pressed != button:
            return PanelEventResult(consumed=True)
        if button == "update_action" and target is not self._host.update_target:
            return PanelEventResult(consumed=True)
        return self._release_action(button, view)

    def _release_action(self, button: str, view: PanelState) -> PanelEventResult:
        if button == "open_location_action":
            return PanelEventResult(consumed=True, open_location=view.failure_location)
        if button == "details_action":
            return PanelEventResult(consumed=True, copy_error=view.error_message)
        return PanelEventResult(consumed=True, open_zip_picker=self._activate(button))

    def _clear_pressed_button(self, kind: str) -> None:
        if kind in {"press", "release", "consume"}:
            self._pressed_button = None

    def _record_pointer_press(self, model: PanelModel, *, x: float, y: float, kind: str) -> None:
        self._pressed_button = panel_hit_button(model, x, y) if kind == "press" else None
        self._pressed_update_target = self._host.update_target if self._pressed_button == "update_action" else None

    def _activate(self, key: str) -> bool:
        """Execute one confirmed button click and report whether to open the ZIP picker."""

        host = self._host
        if key == "close":
            return self._close()
        if key == "download_action":
            host.request_download()
            return False
        if key == "update_action":
            host.request_compatible_update()
            return False
        if key == "later_action":
            host.dismiss_compatible_update()
            return False
        if key == "clear_cache_action":
            host.clear_download_cache()
            return False
        if key == "pause_action":
            host._pause_active_job()
            return False
        if key == "resume_action":
            host._resume_active_job()
            return False
        if key in ("local_action", "reselect_action"):
            return True
        if key == "retry_action":
            host._retry_active_job()
        return False

    def _close(self) -> bool:
        host = self._host
        host._cancel_unconfirmed_start()
        if host.update_target is not None:
            host.dismiss_compatible_update()
        else:
            self._visible = False
        self._hovered_button = None
        return False

    def _reset_eta_tracking(self) -> None:
        self._eta_job_id = None
        self._eta_started_at = None
        self._eta_last_bytes = None
        self._eta_last_progress_at = None
        self._eta_progressed = False

    def _is_active_download(self, snapshot: JobSnapshot) -> bool:
        return (
            snapshot.worker_alive
            and snapshot.status is TaskStatus.RUNNING
            and snapshot.stage is WorkStage.DOWNLOAD
            and snapshot.total_bytes is not None
        )

    def _update_eta_progress(self, snapshot: JobSnapshot, now: float) -> tuple[float, float]:
        if (
            self._eta_job_id != snapshot.job_id
            or self._eta_last_bytes is None
            or snapshot.downloaded_bytes < self._eta_last_bytes
        ):
            self._eta_job_id = snapshot.job_id
            self._eta_started_at = now
            self._eta_last_bytes = snapshot.downloaded_bytes
            self._eta_last_progress_at = now
            self._eta_progressed = False
        elif snapshot.downloaded_bytes > self._eta_last_bytes:
            self._eta_last_bytes = snapshot.downloaded_bytes
            self._eta_last_progress_at = now
            self._eta_progressed = True
        assert self._eta_started_at is not None and self._eta_last_progress_at is not None
        return self._eta_started_at, self._eta_last_progress_at

    def _track_download_progress(self, snapshot: JobSnapshot) -> tuple[float, float | None]:
        if not self._is_active_download(snapshot):
            self._reset_eta_tracking()
            return snapshot.speed_bytes_per_second, None
        now = self._monotonic()
        started_at, last_progress_at = self._update_eta_progress(snapshot, now)
        if now - last_progress_at >= 5.0:
            return 0.0, None
        if now - started_at < 3.0 or not self._eta_progressed:
            return snapshot.speed_bytes_per_second, None
        speed = snapshot.speed_bytes_per_second
        total = snapshot.total_bytes
        if speed <= 0 or total is None or total <= snapshot.downloaded_bytes:
            return speed, None
        return speed, (total - snapshot.downloaded_bytes) / speed


__all__ = ["PanelSession"]
