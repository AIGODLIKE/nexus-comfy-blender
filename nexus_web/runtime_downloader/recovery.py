"""Recovery of downloader jobs and interrupted compatible updates."""

from __future__ import annotations

from .controller_contracts import JobBusyError, RuntimeServiceGateway
from .install import COMPATIBLE_UPDATE_UNUSABLE_MESSAGE
from .install_orchestration import InstallOrchestrator
from .job_manager import DownloaderJobManager
from .job_runtime import RecoveredJob
from .model import ErrorCode, JobPurpose, TaskStatus


class DownloaderRecovery:
    """Own deferred disk recovery and observation of inherited worker locks."""

    def __init__(
        self,
        *,
        jobs: DownloaderJobManager,
        install: InstallOrchestrator,
        services: RuntimeServiceGateway,
    ) -> None:
        self._jobs = jobs
        self._install = install
        self._services = services
        self._pending = False
        self._locked_observed: set[str] = set()
        self._repair_fallback_triggered = False

    @property
    def has_work(self) -> bool:
        return self._pending or bool(self._locked_observed)

    def prepare(self) -> None:
        self._pending = True

    def consume_repair_fallback(self) -> bool:
        """Return once whether recovery retired an unusable compatible-update job."""

        triggered = self._repair_fallback_triggered
        self._repair_fallback_triggered = False
        return triggered

    def pump(self, *, active_job_id: str | None) -> str | None:
        if self._pending:
            self._pending = False
            return self._recover_disk_jobs()
        if self._locked_observed:
            return self._refresh_observed_locks(active_job_id=active_job_id)
        return None

    def _recover_disk_jobs(self) -> str | None:
        try:
            scan = self._jobs.scan()
            self._locked_observed = set(scan.locked_job_ids)
            if self._locked_observed:
                return None
            confirmed_job_id = self._install.recover_pending_update()
        except JobBusyError:
            self._pending = True
            return None
        except (OSError, ValueError, RuntimeError) as exc:
            self._services.report_error(f"compatible update recovery failed: {exc}")
            return None
        try:
            scan = self._jobs.scan()
        except (OSError, ValueError, RuntimeError) as exc:
            self._services.report_error(f"downloader job recovery scan failed: {exc}")
            return None
        self._locked_observed = set(scan.locked_job_ids)
        candidate = scan.resume_candidate
        if candidate is None:
            return None
        if self._jobs.is_worker_alive(candidate.job_id):
            return candidate.job_id
        return self._recover_stopped_job(candidate, confirmed_job_id=confirmed_job_id)

    def _recover_stopped_job(self, job: RecoveredJob, *, confirmed_job_id: str | None) -> str | None:
        """Finish a confirmed job or restore the services of an incomplete installation."""

        request, state = job.request, job.last_state
        try:
            committed = state is not None and state.commit_started
            if request.requires_start_confirmation and (
                request.job_id == confirmed_job_id
                or (committed and self._install.confirmed_target_is_current(request, original_install=True))
            ):
                self._jobs.complete(request.job_id)
                self._pending = True
                return None
            if request.requires_start_confirmation and committed:
                self._jobs.record_install_retry(request.job_id)
            if request.snapshots_macos_service:
                self._services.restore_frame_broker(request.job_id)
            if self._is_unusable_precommit_compatible_update(job, committed=committed):
                self._install.abandon_job(job.job_id)
                self._jobs.discard(job.job_id)
                self._repair_fallback_triggered = True
                return None
        except JobBusyError:
            self._pending = True
            return None
        except (OSError, ValueError, RuntimeError) as exc:
            self._services.report_error(f"runtime installation recovery failed: {exc}")
            return None
        return job.job_id

    def _is_unusable_precommit_compatible_update(self, job: RecoveredJob, *, committed: bool) -> bool:
        if committed or job.request.purpose is not JobPurpose.COMPATIBLE_UPDATE:
            return False
        if not self._services.public_runtime_available():
            return True
        state = job.last_state
        return (
            state is not None
            and state.status is TaskStatus.ERROR
            and state.error_code is ErrorCode.INSTALL
            and state.error_message == COMPATIBLE_UPDATE_UNUSABLE_MESSAGE
        )

    def _refresh_observed_locks(self, *, active_job_id: str | None) -> str | None:
        locked = {job_id for job_id in self._locked_observed if self._jobs.is_worker_alive(job_id)}
        if locked == self._locked_observed:
            return None
        self._locked_observed = locked
        if active_job_id is None:
            return self._recover_disk_jobs()
        return None


__all__ = ["DownloaderRecovery"]
