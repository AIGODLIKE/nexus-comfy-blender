"""Main-process application flow for runtime downloader jobs and panels."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from .controller_contracts import (
    RUNTIME_PACKAGE_REPAIR_BLOCKER_CODES,
    DownloaderError,
    InstallGate,
    JobBusyError,
    JobNotFoundError,
    RetryStage,
    RuntimeServiceGateway,
    StartupFailure,
)
from .download_cache import artifact_download_cache_present, clear_artifact_download_cache
from .install import COMPATIBLE_UPDATE_UNUSABLE_MESSAGE, COMPATIBLE_UPDATE_UNUSABLE_REASON
from .install_orchestration import InstallOrchestrator
from .job_manager import DownloaderJobManager
from .job_runtime import (
    DownloaderOnlineState,
    DownloaderPumpResult,
    DownloaderStoragePaths,
    DownloaderTrigger,
    JobRecoveryScan,
    JobSnapshot,
    PanelEventResult,
    RecoveredJob,
    SubprocessWorkerLauncher,
    WorkerHandle,
    WorkerLauncher,
)
from .model import (
    ErrorCode,
    HostRequirement,
    JobFileError,
    JobPurpose,
    JobSource,
    RuntimeArtifactTarget,
    TaskStatus,
    WorkStage,
)
from .panel import PanelState, panel_refresh_interval_seconds
from .panel_session import PanelSession
from .recovery import DownloaderRecovery
from .request_startup import RequestStartupCoordinator
from .update_coordinator import UpdateCoordinator


class DownloaderController:
    """Coordinate downloader use cases for one Blender main-process session."""

    def __init__(
        self,
        *,
        storage: DownloaderStoragePaths,
        identity: HostRequirement,
        python_launch: tuple[str, ...],
        launcher: WorkerLauncher,
        services: RuntimeServiceGateway,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._jobs_root = storage.jobs_root
        self._cache_root = storage.cache_root
        self._services = services
        self._platform = identity.platform
        self._jobs = DownloaderJobManager(
            jobs_root=storage.jobs_root,
            identity=identity,
            python_launch=python_launch,
            launcher=launcher,
            clock=clock,
            monotonic=monotonic,
        )
        self._active_job_id: str | None = None
        self._active_job_origin: tuple[JobSource, Path | None] | None = None
        self._prompt_pending = False
        self._panel_target_pending = False
        self._startup_prompt_consumed = False
        self._binding_observed = False
        self._repair_required_override = False
        self._install_orchestrator = InstallOrchestrator(
            jobs=self._jobs,
            identity=identity,
            services=services,
        )
        self._recovery = DownloaderRecovery(
            jobs=self._jobs,
            install=self._install_orchestrator,
            services=services,
        )
        self._updates = UpdateCoordinator(
            cache_root=self._cache_root,
            identity=identity,
            python_launch=python_launch,
            launcher=launcher,
            services=services,
        )
        self._requests = RequestStartupCoordinator(self, services=services)
        self._panel_session = PanelSession(self, services=services, monotonic=monotonic)

    @property
    def active_job_id(self) -> str | None:
        """Return the single active job tracked by this controller."""

        return self._active_job_id

    @property
    def prompt_error(self) -> tuple[ErrorCode, str] | None:
        """Return the last pre-job or startup error."""

        return self._requests.failures.prompt_error

    @property
    def prompt_offline_override(self) -> bool:
        """Return whether the offline prompt comes from a command-line override."""

        return self._requests.failures.offline_override

    def startup_failure_for_prompt(self) -> StartupFailure | None:
        return self._requests.failures.for_prompt()

    def startup_failure_for_update(self, target: RuntimeArtifactTarget) -> StartupFailure | None:
        return self._requests.failures.for_update(target)

    def startup_failure_for_job(self, job_id: str) -> StartupFailure | None:
        return self._requests.failures.for_job(job_id)

    @property
    def update_target(self) -> RuntimeArtifactTarget | None:
        """Return the compatible server target currently offered to the user."""

        return self._updates.target

    def prepare_recovery(self) -> None:
        """Defer disk-job recovery to the first pump after activation commits."""

        self._recovery.prepare()

    def notify_client_bound(self) -> bool:
        """Wake the downloader after a plugin successfully binds to Nexus Web."""

        if not self._services.has_active_plugin_bindings():
            return False
        self._binding_observed = True
        self._panel_target_pending = True
        if self._updates.start_if_ready(
            binding_observed=self._binding_observed,
            active_job_id=self._active_job_id,
        ):
            self._panel_target_pending = True
        self._panel_session.refresh_for_bindings()
        return self.has_active_work()

    def notify_runtime_package_required(self) -> bool:
        """Re-arm the card after a later event confirms package repair is required."""

        if not self._services.has_active_plugin_bindings() or not self._runtime_package_repair_required():
            return False
        self._binding_observed = True
        self._startup_prompt_consumed = False
        self._panel_target_pending = True
        self._panel_session.reopen_for_runtime_requirement()
        self._panel_session.refresh_for_bindings()
        return self.has_active_work()

    def resume_after_file_load(self) -> bool:
        """Rebind the card on the next pump and finish any interrupted handoff."""

        self._panel_session.clear_area()
        # Even a hidden job whose worker just exited needs a final service handoff.
        return self.notify_runtime_package_required() or self._active_job_id is not None or self.has_active_work()

    def panel_state(self) -> PanelState | None:
        """Return the effective panel view, or None when no card should show."""

        return self._panel_session.state()

    def panel_event(self, *, window_pointer: int, area_pointer: int, x: float, y: float, kind: str) -> PanelEventResult:
        """Handle one mouse event inside the card; returns the consumption result."""

        return self._panel_session.event(window_pointer=window_pointer, area_pointer=area_pointer, x=x, y=y, kind=kind)

    def request_download(self) -> ErrorCode | None:
        """Create the online job and start the worker after the download click."""

        return self._requests.request_download()

    def request_local_install(self, zip_path: Path) -> ErrorCode | None:
        """Create the local job and start the worker after a ZIP was chosen."""

        return self._requests.request_local_install(zip_path)

    def request_compatible_update(self) -> ErrorCode | None:
        """Start the immutable target currently displayed by the update card."""

        return self._requests.request_compatible_update()

    def dismiss_compatible_update(self) -> None:
        """Suppress this check key until the next Blender process."""

        self._updates.dismiss()
        self._clear_startup_failure()
        self._panel_session.refresh_for_bindings()

    def download_cache_present(self) -> bool:
        """Return whether the runtime downloader currently has cached files."""

        return artifact_download_cache_present(self._cache_root)

    def clear_download_cache(self) -> bool:
        """Clear the runtime-download cache when no worker is using it."""

        try:
            self._jobs.assert_no_running_jobs()
            return clear_artifact_download_cache(self._cache_root)
        except (DownloaderError, OSError) as exc:
            self._services.report_error(f"runtime download cache cleanup failed: {exc}")
            return False

    def pump(self) -> DownloaderPumpResult:
        """Poll the active job, finish service handoffs, and report timer needs."""

        recovered_job_id = self._recovery.pump(active_job_id=self._active_job_id)
        if self._recovery.consume_repair_fallback():
            self._activate_repair_fallback()
        if recovered_job_id is not None and self._active_job_id is None:
            self._adopt_job(recovered_job_id)
        if self._updates.pump(
            binding_observed=self._binding_observed,
            active_job_id=self._active_job_id,
        ):
            self._panel_target_pending = True
        self._panel_session.refresh_for_bindings()
        job_id = self._active_job_id
        if job_id is None:
            return DownloaderPumpResult(
                keep_timer=self.has_active_work(),
                interval_seconds=0.5,
            )
        try:
            snapshot = self._job_snapshot(job_id)
            self._pump_active_job(job_id, snapshot)
        except JobNotFoundError:
            self._handle_missing_active_job(job_id)
            return DownloaderPumpResult(keep_timer=self.has_active_work(), interval_seconds=0.5)
        interval_seconds = panel_refresh_interval_seconds(
            drawing=self._panel_session.drawing,
            worker_alive=snapshot.worker_alive,
            status=snapshot.status,
            stage=snapshot.stage,
            total_bytes=snapshot.total_bytes,
        )
        return DownloaderPumpResult(
            keep_timer=self.has_active_work(),
            interval_seconds=interval_seconds,
        )

    def _pump_active_job(self, job_id: str, snapshot: JobSnapshot) -> None:
        if snapshot.worker_alive:
            if snapshot.status is TaskStatus.WAITING and snapshot.stage is WorkStage.NONE:
                self.allow_install_when_ready(job_id)
            return
        if snapshot.status is TaskStatus.DONE:
            self.finalize_service_start(job_id)
            return
        self.reconcile_worker_exit(job_id)
        if self._is_unusable_compatible_update_failure(job_id, snapshot):
            self._fallback_unusable_compatible_update(job_id)
            return
        if snapshot.error_code is ErrorCode.TARGET_CHANGED and snapshot.source is JobSource.ONLINE:
            self._restart_changed_update_job(job_id)
            return
        if snapshot.status is TaskStatus.WAITING and snapshot.stage is WorkStage.START:
            self.finalize_service_start(job_id)

    def has_active_work(self) -> bool:
        """Return whether the downloader still needs the draw loop or timer."""

        if self._recovery.has_work:
            return True
        if self._panel_target_pending:
            return True
        if self._updates.has_active_work:
            return True
        if self._prompt_pending and self._panel_session.visible:
            return True
        job_id = self._active_job_id
        if job_id is None:
            return False
        try:
            snapshot = self._job_snapshot(job_id)
        except JobNotFoundError:
            return False
        return (
            snapshot.worker_alive
            or snapshot.status in (TaskStatus.WAITING, TaskStatus.DONE)
            or self._panel_session.visible
        )

    def stop_for_host_deactivation(self) -> None:
        try:
            self._stop_for_host_deactivation()
        finally:
            self._install_orchestrator.release_transaction()

    def _stop_for_host_deactivation(self) -> None:
        """Pause or stop the active worker following the deactivation ladder."""

        self._updates.stop()
        job_id = self._active_job_id
        if job_id is None:
            return
        if self._install_orchestrator.has_unconfirmed_start(job_id):
            self._cancel_unconfirmed_start()
            return
        try:
            snapshot = self._job_snapshot(job_id)
        except JobNotFoundError:
            return
        if not snapshot.worker_alive:
            return
        if snapshot.commit_started:
            self._jobs.wait_for_exit(job_id, timeout_seconds=15.0)
            return
        if snapshot.status is TaskStatus.RUNNING and snapshot.stage is WorkStage.DOWNLOAD:
            self._jobs.pause(job_id)
        else:
            self._jobs.stop_before_install(job_id)
        if not self._jobs.wait_for_exit(job_id, timeout_seconds=2.0):
            self._jobs.force_stop(job_id)

    def allow_install_when_ready(self, job_id: str) -> InstallGate:
        """Authorize install after session/occupancy checks and local service stops."""

        return self._install_orchestrator.allow_install_when_ready(
            job_id,
            force_service_stop=self._repair_required_override,
        )

    def waiting_for_runtime_release(self, job_id: str) -> bool:
        """Return whether install is genuinely blocked by a live runtime user."""

        return self._install_orchestrator.waiting_for_runtime_release(job_id)

    def finalize_service_start(self, job_id: str, *, retry: bool = False) -> bool:
        """Refresh availability, activate platform services, and start the helper."""

        started = self._install_orchestrator.finalize_service_start(job_id, retry=retry)
        if started and self._active_job_id == job_id:
            self._repair_required_override = False
            self._updates.clear_repair_suppression()
            self._clear_active_job()
            self._clear_startup_failure()
        return started

    def _cancel_unconfirmed_start(self) -> None:
        job_id = self._active_job_id
        if job_id is None or not self._install_orchestrator.has_unconfirmed_start(job_id):
            return
        self._install_orchestrator.abandon_job(job_id)
        self._jobs.discard(job_id)
        self._clear_active_job()
        self._clear_startup_failure()

    def reconcile_worker_exit(self, job_id: str) -> None:
        """Restore the temporarily stopped frame broker when the install never committed."""

        self._install_orchestrator.reconcile_worker_exit(job_id)

    def _restart_changed_update_job(self, job_id: str) -> None:
        """Discard a stale target and check the current manifest again."""

        request = self._jobs.read_request(job_id)
        try:
            self._install_orchestrator.abandon_job(job_id)
            self._jobs.discard(job_id)
        except JobBusyError:
            return
        if self._active_job_id == job_id:
            self._clear_active_job()
        if request.purpose is JobPurpose.REPAIR:
            self._requests.failures.record_precheck(
                ErrorCode.TARGET_CHANGED,
                "The previously accepted component is no longer available",
                source=JobSource.ONLINE,
                retry_stage=RetryStage.DOWNLOAD,
                job_id=None,
            )
            self._prompt_pending = True
            return
        self._clear_startup_failure()
        self._updates.restart_for_changed_target(
            binding_observed=self._binding_observed,
            active_job_id=self._active_job_id,
        )

    def _adopt_job(self, job_id: str) -> None:
        if self._active_job_id != job_id:
            self._clear_startup_failure()
        self._active_job_id = job_id
        self._active_job_origin = self._read_job_origin(job_id)
        self._prompt_pending = False

    def _clear_active_job(self, *, reopen_prompt: bool = False) -> None:
        self._active_job_id = None
        self._active_job_origin = None
        if reopen_prompt:
            self._prompt_pending = True

    def _handle_missing_active_job(self, job_id: str) -> None:
        if self._active_job_id == job_id:
            self._clear_active_job()
            self._requests.failures.clear_for_job(job_id)
        self._panel_session.refresh_for_bindings()

    def _clear_startup_failure(self) -> None:
        self._requests.failures.clear()

    def _read_job_origin(self, job_id: str) -> tuple[JobSource, Path | None] | None:
        try:
            request = self._jobs.read_request(job_id)
        except (DownloaderError, JobFileError, OSError):
            return None
        return request.source, (Path(request.local_zip_path) if request.local_zip_path is not None else None)

    def _job_snapshot(self, job_id: str) -> JobSnapshot:
        snapshot = self._jobs.snapshot(job_id)
        service_failure = self._install_orchestrator.service_failure(job_id)
        if service_failure is None:
            return snapshot
        reason = self._install_orchestrator.service_failure_reason(job_id)
        code = ErrorCode.INSTALL if snapshot.error_code is ErrorCode.INSTALL else ErrorCode.START
        return replace(
            snapshot,
            status=TaskStatus.ERROR,
            error_code=code,
            error_message=service_failure,
            failure_reason=reason,
        )

    def _start_worker(self, job_id: str, *, offline_recovery: bool = False) -> None:
        self._jobs.start(job_id, offline_recovery=offline_recovery)
        self._install_orchestrator.clear_service_failure(job_id)

    def _pause_active_job(self) -> bool:
        job_id = self._active_job_id
        paused = False if job_id is None else self._jobs.pause(job_id)
        if paused:
            self._clear_startup_failure()
        return paused

    def _resume_active_job(self) -> bool:
        return self._requests.resume_active_job()

    def _retry_active_job(self) -> bool:
        return self._requests.retry_active_job()

    def _is_unusable_compatible_update_failure(self, job_id: str, snapshot: JobSnapshot) -> bool:
        if (
            snapshot.worker_alive
            or snapshot.commit_started
            or snapshot.status is not TaskStatus.ERROR
            or snapshot.error_code is not ErrorCode.INSTALL
        ):
            return False
        if (
            snapshot.failure_reason != COMPATIBLE_UPDATE_UNUSABLE_REASON
            and snapshot.error_message != COMPATIBLE_UPDATE_UNUSABLE_MESSAGE
        ):
            return False
        try:
            return self._jobs.read_request(job_id).purpose is JobPurpose.COMPATIBLE_UPDATE
        except (DownloaderError, JobFileError, OSError):
            return False

    def _fallback_unusable_compatible_update(self, job_id: str) -> None:
        """Retire a dead compatible-update job and guide the user into normal repair."""

        try:
            self._install_orchestrator.abandon_job(job_id)
            self._jobs.discard(job_id)
        except JobBusyError:
            return
        if self._active_job_id == job_id:
            self._clear_active_job()
        self._clear_startup_failure()
        self._activate_repair_fallback()
        self._panel_session.refresh_for_bindings()

    def _activate_repair_fallback(self) -> None:
        self._updates.suppress_for_repair()
        self._repair_required_override = True
        self._startup_prompt_consumed = False
        self._prompt_pending = True
        self._panel_target_pending = True
        self._services.invalidate_availability_cache()
        self._panel_session.reopen_for_runtime_requirement()

    def _runtime_package_repair_required(self) -> bool:
        if self._repair_required_override:
            return True
        blockers = self._services.runtime_package_blocker_codes()
        return any(code in RUNTIME_PACKAGE_REPAIR_BLOCKER_CODES for code in blockers)


__all__ = [
    "DownloaderController",
    "DownloaderError",
    "DownloaderOnlineState",
    "DownloaderPumpResult",
    "DownloaderTrigger",
    "InstallGate",
    "JobBusyError",
    "JobNotFoundError",
    "JobRecoveryScan",
    "JobSnapshot",
    "RecoveredJob",
    "RuntimeServiceGateway",
    "SubprocessWorkerLauncher",
    "WorkerHandle",
    "WorkerLauncher",
]
