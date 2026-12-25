"""Main-process startup flow, failure retention, and stage-aware retry."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ..runtime.availability.package.install_model import PublicRuntimeInstallError
from .controller_contracts import (
    DownloaderError,
    JobBusyError,
    JobNotFoundError,
    RetryStage,
    RuntimeServiceGateway,
    StartupFailure,
)
from .diagnostics import startup_failure_detail
from .job_runtime import JobSnapshot
from .model import (
    ErrorCode,
    JobFileError,
    JobPurpose,
    JobSource,
    RuntimeArtifactTarget,
    WorkStage,
)
from .transactions import local_recovery_material

if TYPE_CHECKING:
    from .controller import DownloaderController

_STARTUP_ERRORS = (DownloaderError, JobFileError, OSError, PublicRuntimeInstallError)


@dataclass(frozen=True, slots=True)
class _FailureContext:
    source: JobSource | None
    retry_stage: RetryStage
    local_zip_path: Path | None = None
    job_id: str | None = None
    offline_recovery: bool = False
    update_target: RuntimeArtifactTarget | None = None


class StartupFailureTracker:
    """In-memory state for actionable main-process startup failures."""

    def __init__(self) -> None:
        self._failure: StartupFailure | None = None
        self.offline_override = False

    @property
    def current(self) -> StartupFailure | None:
        return self._failure

    @property
    def prompt_error(self) -> tuple[ErrorCode, str] | None:
        failure = self._failure
        return None if failure is None else (failure.code, failure.message)

    def clear(self) -> None:
        self._failure = None
        self.offline_override = False

    def clear_for_job(self, job_id: str) -> None:
        if self._failure is not None and self._failure.job_id == job_id:
            self.clear()

    def for_prompt(self) -> StartupFailure | None:
        failure = self._failure
        if failure is None or failure.job_id is not None or failure.update_target is not None:
            return None
        return failure

    def for_update(self, target: RuntimeArtifactTarget) -> StartupFailure | None:
        failure = self._failure
        if failure is None or failure.update_target != target:
            return None
        return failure

    def for_job(self, job_id: str) -> StartupFailure | None:
        failure = self._failure
        if failure is None or failure.job_id != job_id:
            return None
        return failure

    def matches_view(self, *, active_job_id: str | None, update_target: RuntimeArtifactTarget | None) -> bool:
        failure = self._failure
        if failure is None:
            return False
        if failure.update_target is not None:
            return update_target == failure.update_target
        return failure.job_id == active_job_id

    def record_precheck(
        self,
        code: ErrorCode,
        message: str,
        *,
        source: JobSource,
        retry_stage: RetryStage,
        job_id: str | None,
        offline_override: bool = False,
    ) -> ErrorCode:
        self._failure = StartupFailure(
            code=code,
            message=message,
            reason=None,
            location=None,
            source=source,
            retry_stage=retry_stage,
            job_id=job_id,
        )
        self.offline_override = offline_override
        return code

    def record_exception(
        self,
        exc: Exception,
        context: _FailureContext,
        *,
        default_location: Path | None = None,
    ) -> ErrorCode:
        detail = startup_failure_detail(exc, default_location=default_location)
        self._failure = StartupFailure(
            code=detail.code,
            message=detail.message,
            reason=detail.reason,
            location=detail.location,
            source=context.source,
            retry_stage=context.retry_stage,
            local_zip_path=context.local_zip_path,
            job_id=context.job_id,
            offline_recovery=context.offline_recovery,
            update_target=context.update_target,
        )
        self.offline_override = False
        return detail.code


class RequestStartupCoordinator:
    """Own pre-scan, job creation, worker start, and safe-stage retry."""

    def __init__(self, host: DownloaderController, *, services: RuntimeServiceGateway) -> None:
        self._host = host
        self._services = services
        self.failures = StartupFailureTracker()

    def request_download(self) -> ErrorCode | None:
        host = self._host
        try:
            candidate = host._jobs.scan().resume_candidate
            if (
                candidate is not None
                and candidate.request.purpose is JobPurpose.REPAIR
                and candidate.request.source is JobSource.ONLINE
            ):
                if local_recovery_material(candidate.request, host._jobs._paths(candidate.job_id)):
                    return self._resume_selection(
                        candidate.job_id,
                        offline=not self._services.online_state().allowed,
                        source=JobSource.ONLINE,
                    )
        except _STARTUP_ERRORS as exc:
            return self._record_failure(
                exc,
                _FailureContext(source=JobSource.ONLINE, retry_stage=RetryStage.DOWNLOAD, job_id=host._active_job_id),
                default_location=host._jobs_root,
            )
        online = self._services.online_state()
        if not online.allowed:
            return self.failures.record_precheck(
                ErrorCode.OFFLINE,
                "online access is disabled",
                source=JobSource.ONLINE,
                retry_stage=RetryStage.DOWNLOAD,
                job_id=host._active_job_id,
                offline_override=online.override_forced,
            )
        manifest_url = self._services.manifest_url()
        if manifest_url is None:
            return self.failures.record_precheck(
                ErrorCode.NO_PACKAGE,
                "no runtime manifest URL is configured",
                source=JobSource.ONLINE,
                retry_stage=RetryStage.DOWNLOAD,
                job_id=host._active_job_id,
            )
        return self._begin_request(JobSource.ONLINE, manifest_url=manifest_url)

    def request_local_install(self, zip_path: Path) -> ErrorCode | None:
        host = self._host
        superseded_candidate: str | None = None
        try:
            candidate = host._jobs.scan().resume_candidate
        except _STARTUP_ERRORS as exc:
            return self._record_failure(
                exc,
                _FailureContext(
                    source=JobSource.LOCAL,
                    retry_stage=RetryStage.LOCAL,
                    local_zip_path=zip_path,
                    job_id=host._active_job_id,
                ),
                default_location=host._jobs_root,
            )
        if candidate is not None:
            if candidate.request.local_zip_path == str(zip_path) and not candidate.selection_rejected:
                return self._resume_selection(
                    candidate.job_id, offline=True, source=JobSource.LOCAL, local_zip_path=zip_path
                )
            if host.active_job_id is None and candidate.failed_before_commit:
                superseded_candidate = candidate.job_id
        return self._begin_request(JobSource.LOCAL, zip_path=zip_path, superseded_candidate=superseded_candidate)

    def request_compatible_update(self) -> ErrorCode | None:
        host = self._host
        target = host._updates.target
        if target is None:
            return ErrorCode.NO_PACKAGE
        manifest_url = self._services.manifest_url()
        error = host._updates.check_start(manifest_url)
        if error is not None:
            self.failures.clear()
            return error
        assert manifest_url is not None
        return self._begin_request(JobSource.ONLINE, manifest_url=manifest_url, target=target)

    def resume_active_job(self) -> bool:
        job_id = self._host._active_job_id
        if job_id is None:
            return False
        return self._try_start_job(job_id, offline_recovery=not self._services.online_state().allowed)

    def retry_active_job(self) -> bool:
        host = self._host
        failure = self.failures.current
        if failure is not None and self.failures.matches_view(
            active_job_id=host._active_job_id, update_target=host._updates.target
        ):
            return self._retry_startup_failure(failure)
        job_id = host._active_job_id
        return False if job_id is None else self._retry_existing_job(job_id)

    def _resume_selection(
        self, job_id: str, *, offline: bool, source: JobSource, local_zip_path: Path | None = None
    ) -> ErrorCode | None:
        host = self._host
        try:
            host._start_worker(job_id, offline_recovery=offline)
        except _STARTUP_ERRORS as exc:
            if host._active_job_id == job_id and isinstance(exc, JobNotFoundError):
                host._clear_active_job(reopen_prompt=True)
            stage = (
                RetryStage.LOCAL if source is JobSource.LOCAL and local_zip_path is not None else RetryStage.DOWNLOAD
            )
            location = host._jobs._paths(job_id).job_dir if self._job_dir_exists(job_id) else host._jobs_root
            return self._record_failure(
                exc,
                _FailureContext(
                    source=source,
                    retry_stage=stage,
                    local_zip_path=local_zip_path,
                    job_id=host._active_job_id,
                ),
                default_location=location,
            )
        host._adopt_job(job_id)
        self.failures.clear()
        return None

    def _begin_request(
        self,
        source: JobSource,
        *,
        manifest_url: str | None = None,
        zip_path: Path | None = None,
        target: RuntimeArtifactTarget | None = None,
        superseded_candidate: str | None = None,
    ) -> ErrorCode | None:
        host = self._host
        retry_stage = (
            RetryStage.UPDATE
            if target is not None
            else (RetryStage.LOCAL if source is JobSource.LOCAL else RetryStage.DOWNLOAD)
        )
        try:
            job_id = host._jobs.create(
                source=source,
                manifest_url=manifest_url,
                local_zip_path=zip_path,
                supersedes_job_id=self._superseded_active_job_id() or superseded_candidate,
                target=target,
                confirm_start=host._platform == "macos" or (host._platform == "windows" and target is None),
                before_supersede=host._install_orchestrator.abandon_job,
            )
        except _STARTUP_ERRORS as exc:
            if (
                isinstance(exc, JobBusyError)
                and host.active_job_id is None
                and not self._services.has_active_web_sessions()
            ):
                self._services.stop_helper()
            return self._record_failure(
                exc,
                _FailureContext(
                    source=source,
                    retry_stage=retry_stage,
                    local_zip_path=zip_path,
                    job_id=host._active_job_id,
                    update_target=target,
                ),
                default_location=host._jobs_root,
            )
        host._adopt_job(job_id)
        return self._start_created_job(job_id, source=source, zip_path=zip_path, target=target, retry_stage=retry_stage)

    def _start_created_job(
        self,
        job_id: str,
        *,
        source: JobSource,
        zip_path: Path | None,
        target: RuntimeArtifactTarget | None,
        retry_stage: RetryStage,
    ) -> ErrorCode | None:
        host = self._host
        try:
            host._start_worker(job_id)
        except _STARTUP_ERRORS as exc:
            if isinstance(exc, JobNotFoundError) or not self._job_dir_exists(job_id):
                host._clear_active_job(reopen_prompt=target is None and host._runtime_package_repair_required())
                return self._record_failure(
                    exc,
                    _FailureContext(
                        source=source,
                        retry_stage=retry_stage,
                        local_zip_path=zip_path,
                        update_target=target,
                    ),
                    default_location=host._jobs_root,
                )
            if target is not None:
                host._updates.clear_offer()
            return self._record_failure(
                exc,
                _FailureContext(
                    source=source,
                    retry_stage=RetryStage.START_JOB,
                    local_zip_path=zip_path,
                    job_id=job_id,
                ),
                default_location=host._jobs._paths(job_id).job_dir,
            )
        if target is not None:
            host._updates.clear_offer()
        self.failures.clear()
        return None

    def _retry_startup_failure(self, failure: StartupFailure) -> bool:
        if failure.retry_stage is RetryStage.LOCAL and failure.local_zip_path is not None:
            self.request_local_install(failure.local_zip_path)
            return True
        if failure.retry_stage is RetryStage.DOWNLOAD:
            self.request_download()
            return True
        if failure.retry_stage is RetryStage.UPDATE:
            self.request_compatible_update()
            return True
        job_id = self._host._active_job_id
        if job_id is None:
            return False
        if failure.retry_stage is RetryStage.RETRY_JOB:
            self.failures.clear()
            return self._retry_existing_job(job_id)
        return self._try_start_job(
            job_id, offline_recovery=failure.offline_recovery or not self._services.online_state().allowed
        )

    def _retry_existing_job(self, job_id: str) -> bool:
        host = self._host
        try:
            snapshot = host._job_snapshot(job_id)
            if snapshot.error_code is ErrorCode.START:
                host.finalize_service_start(job_id, retry=True)
                return True
            if snapshot.error_code is None:
                return False
            if snapshot.worker_alive:
                raise JobBusyError(f"a worker is still running for downloader job: {job_id}")
            if self._repair_source_changed(snapshot):
                host._restart_changed_update_job(job_id)
                return True
            if snapshot.error_code is ErrorCode.INSTALL and host._jobs.read_request(job_id).confirm_start:
                host._install_orchestrator.abandon_job(job_id)
        except _STARTUP_ERRORS as exc:
            self._record_job_start_failure(job_id, exc, retry_stage=RetryStage.RETRY_JOB)
            return True
        return self._try_start_job(job_id, offline_recovery=not self._services.online_state().allowed)

    def _try_start_job(self, job_id: str, *, offline_recovery: bool) -> bool:
        try:
            self._host._start_worker(job_id, offline_recovery=offline_recovery)
        except _STARTUP_ERRORS as exc:
            self._record_job_start_failure(
                job_id, exc, retry_stage=RetryStage.START_JOB, offline_recovery=offline_recovery
            )
            return True
        self.failures.clear()
        return True

    def _record_failure(
        self,
        exc: Exception,
        context: _FailureContext,
        *,
        default_location: Path | None = None,
    ) -> ErrorCode:
        host = self._host
        attached_job_id = context.job_id
        effective_stage = context.retry_stage
        if attached_job_id is not None and not self._job_dir_exists(attached_job_id):
            reopen_prompt = context.update_target is None and host._runtime_package_repair_required()
            if host._active_job_id == attached_job_id:
                host._clear_active_job(reopen_prompt=reopen_prompt)
            attached_job_id = None
            if not reopen_prompt and context.update_target is None:
                self._services.report_error(f"runtime downloader job storage became unavailable: {exc}")
            if effective_stage in (RetryStage.START_JOB, RetryStage.RETRY_JOB):
                effective_stage = (
                    RetryStage.LOCAL
                    if context.source is JobSource.LOCAL and context.local_zip_path is not None
                    else RetryStage.DOWNLOAD
                )
        updated = replace(context, job_id=attached_job_id, retry_stage=effective_stage)
        return self.failures.record_exception(exc, updated, default_location=default_location)

    def _record_job_start_failure(
        self, job_id: str, exc: Exception, *, retry_stage: RetryStage, offline_recovery: bool = False
    ) -> ErrorCode:
        host = self._host
        origin = host._read_job_origin(job_id) or host._active_job_origin
        location = host._jobs._paths(job_id).job_dir if self._job_dir_exists(job_id) else host._jobs_root
        return self._record_failure(
            exc,
            _FailureContext(
                source=None if origin is None else origin[0],
                retry_stage=retry_stage,
                local_zip_path=None if origin is None else origin[1],
                job_id=job_id,
                offline_recovery=offline_recovery,
            ),
            default_location=location,
        )

    def _repair_source_changed(self, snapshot: JobSnapshot) -> bool:
        host = self._host
        if snapshot.worker_alive or snapshot.commit_started:
            return False
        request = host._jobs.read_request(snapshot.job_id)
        if (
            request.purpose is not JobPurpose.REPAIR
            or request.source is not JobSource.ONLINE
            or not self._services.online_state().allowed
            or self._services.manifest_url() == request.manifest_url
        ):
            return False
        if snapshot.error_code is ErrorCode.INCOMPATIBLE:
            return True  # The original input was rejected, including during install or handoff.
        return snapshot.stage not in (WorkStage.INSTALL, WorkStage.START) and not local_recovery_material(
            request, host._jobs._paths(snapshot.job_id)
        )

    def _superseded_active_job_id(self) -> str | None:
        host = self._host
        job_id = host._active_job_id
        if job_id is None:
            return None
        try:
            snapshot = host._job_snapshot(job_id)
        except JobNotFoundError:
            host._clear_active_job()
            return None
        if snapshot.worker_alive or snapshot.commit_started:
            raise JobBusyError(f"the active downloader job is still running: {job_id}")
        return job_id

    def _job_dir_exists(self, job_id: str) -> bool:
        try:
            return self._host._jobs._paths(job_id).job_dir.is_dir()
        except OSError:
            return False


__all__ = ["RequestStartupCoordinator", "StartupFailureTracker"]
