"""Stateful ownership of downloader job directories and worker processes."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import fsync_directory, rename_path
from .controller_contracts import DownloaderError, JobBusyError, JobNotFoundError, WorkerLaunchError, empty_snapshot
from .diagnostics import failure_facts, read_failure, write_failure
from .job_runtime import (
    JobRecoveryScan,
    JobSnapshot,
    WorkerHandle,
    WorkerLauncher,
    assert_no_locked_downloader_jobs,
    build_worker_argv,
    existing_job_ids,
    force_stop_worker_under_install_lock,
    job_dir_is_safe,
    job_storage_lock,
    remove_job_dir_unsafe_only,
    scan_downloader_jobs,
    worker_lock_held,
)
from .model import (
    ControlCommand,
    ErrorCode,
    HostRequirement,
    JobControl,
    JobFileError,
    JobPaths,
    JobPurpose,
    JobRequest,
    JobSource,
    JobState,
    RuntimeArtifactTarget,
    TaskStatus,
    WorkStage,
    generate_job_id,
    job_paths_for,
    read_job_request,
    read_job_state,
    validate_job_id,
    write_job_control,
    write_job_request,
    write_job_state,
)
from .prepared_package import PackageError, PreparedRuntimePackage, read_prepared_package
from .transactions import assert_job_unreferenced, cleanup_job_material, job_has_pending_transaction


class DownloaderJobManager:
    """Own downloader job storage, worker handles, and their shared invariants."""

    def __init__(
        self,
        *,
        jobs_root: Path,
        identity: HostRequirement,
        python_launch: tuple[str, ...],
        launcher: WorkerLauncher,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._jobs_root = jobs_root
        self._identity = identity
        self._python_launch = python_launch
        self._launcher = launcher
        self._clock = clock
        self._monotonic = monotonic
        self._workers: dict[str, WorkerHandle] = {}
        self._accepted_states: dict[str, JobState] = {}
        self._last_exit_codes: dict[str, int] = {}
        self._completed_jobs: set[str] = set()

    def create(
        self,
        *,
        source: JobSource,
        manifest_url: str | None = None,
        local_zip_path: Path | None = None,
        supersedes_job_id: str | None = None,
        target: RuntimeArtifactTarget | None = None,
        confirm_start: bool = False,
        before_supersede: Callable[[str], None] | None = None,
    ) -> str:
        """Persist one immutable job after checking every conflicting worker."""

        with job_storage_lock(self._jobs_root):
            if supersedes_job_id is not None:
                validate_job_id(supersedes_job_id)
            self._assert_can_create(supersedes_job_id=supersedes_job_id)
            if supersedes_job_id is None:
                recovery = self._scan_locked()
                if recovery.resume_candidate is not None:
                    raise JobBusyError(f"unfinished downloader job exists: {recovery.resume_candidate.job_id}")
            elif before_supersede is not None:
                before_supersede(supersedes_job_id)
            job_id = self._write_new_job(
                source=source,
                manifest_url=manifest_url,
                local_zip_path=local_zip_path,
                supersedes_job_id=supersedes_job_id,
                target=target,
                confirm_start=confirm_start,
            )
            if supersedes_job_id is not None and before_supersede is not None:
                self._discard_locked(supersedes_job_id)
            return job_id

    def confirm_repair(
        self, *, source: JobSource, manifest_url: str | None, local_zip_path: Path | None, owner: SystemFileLock
    ) -> str:
        """Resume the original CLI repair or persist the explicitly confirmed replacement."""
        with job_storage_lock(self._jobs_root):
            scan = self._scan_locked()
            if scan.locked_job_ids:
                raise JobBusyError("Another installer is still running")
            job = scan.resume_candidate
            if job is not None:
                original = job.request
                if original.confirm_start or original.purpose is not JobPurpose.REPAIR:
                    raise JobBusyError("An unfinished request must be recovered through its original entry")
                same_input = (
                    original.source is source
                    and original.manifest_url == manifest_url
                    and original.local_zip_path == (str(local_zip_path) if local_zip_path is not None else None)
                )
                if same_input and not job.selection_rejected:
                    return job.job_id
                if not job.failed_before_commit:
                    raise JobBusyError("An unfinished request must be recovered through its original entry")
                if not owner.acquire(blocking=False):
                    raise JobBusyError("Another coordinator owns the runtime installation")
                try:
                    assert_job_unreferenced(self._identity, job.job_id)
                    replacement = self._write_new_job(
                        source=source,
                        manifest_url=manifest_url,
                        local_zip_path=local_zip_path,
                        supersedes_job_id=job.job_id,
                    )
                    self._discard_locked(job.job_id)
                    return replacement
                finally:
                    owner.release()
            return self._write_new_job(source=source, manifest_url=manifest_url, local_zip_path=local_zip_path)

    def _write_new_job(
        self,
        *,
        source: JobSource,
        manifest_url: str | None,
        local_zip_path: Path | None,
        supersedes_job_id: str | None = None,
        target: RuntimeArtifactTarget | None = None,
        confirm_start: bool = False,
    ) -> str:
        job_id = generate_job_id()
        request = JobRequest(
            job_id=job_id,
            created_at_unix_ms=int(self._clock() * 1000),
            source=source,
            identity=self._identity,
            manifest_url=manifest_url,
            local_zip_path=str(local_zip_path) if local_zip_path is not None else None,
            supersedes_job_id=supersedes_job_id,
            purpose=JobPurpose.REPAIR if target is None else JobPurpose.COMPATIBLE_UPDATE,
            target=target,
            confirm_start=confirm_start,
        )
        paths = self._paths(job_id)
        write_job_request(paths.request_path, request)
        write_job_control(paths.control_path, JobControl(ControlCommand.NONE))
        return job_id

    def start(
        self, job_id: str, *, offline_recovery: bool = False, handoff_owner: SystemFileLock | None = None
    ) -> None:
        """Reset worker-facing state and launch a fresh worker for one job."""
        with job_storage_lock(self._jobs_root):
            self._start_locked(job_id, offline_recovery=offline_recovery, handoff_owner=handoff_owner)

    def _start_locked(self, job_id: str, *, offline_recovery: bool, handoff_owner: SystemFileLock | None) -> None:
        paths = self._paths(job_id)
        if not self._job_dir_is_safe(paths):
            raise JobNotFoundError(f"downloader job does not exist: {job_id}")
        if self._worker_alive(job_id, paths):
            raise JobBusyError(f"a worker is still running for downloader job: {job_id}")
        state = self._read_tracked_state(job_id, paths)
        if state is not None and state.awaiting_start:
            # Only the file-only installer may replay an orphaned handoff, under its public lock.
            if handoff_owner is None or not handoff_owner.acquire(blocking=False):
                raise JobBusyError("The installation is waiting for its startup coordinator")
        self._bind_start_coordinator(paths, state, file_only=handoff_owner is not None)
        write_job_control(paths.control_path, JobControl(ControlCommand.NONE))
        argv = build_worker_argv(
            python_launch=self._python_launch,
            job_dir=paths.job_dir,
            parent_pid=os.getpid(),
        )
        if offline_recovery:
            argv = (*argv, "--offline-recovery")
        handle = self._launch_worker(argv, paths)
        self._accepted_states.pop(job_id, None)
        self._workers[job_id] = handle
        self._last_exit_codes.pop(job_id, None)

    def _launch_worker(self, argv: tuple[str, ...], paths: JobPaths) -> WorkerHandle:
        try:
            return self._launcher.launch(argv, job_dir=paths.job_dir, stderr_path=paths.worker_stderr_path)
        except DownloaderError:
            raise
        except OSError as exc:
            filename = os.fsdecode(exc.filename) if exc.filename is not None else None
            if filename is not None and Path(filename) == paths.worker_stderr_path:
                raise
            location = filename if filename is not None else str(paths.job_dir)
            raise WorkerLaunchError(
                f"runtime downloader worker could not start: {exc}", reason="worker", location=location
            ) from exc
        except (ValueError, RuntimeError) as exc:
            raise WorkerLaunchError(
                f"runtime downloader worker could not start: {exc}", reason="worker", location=str(paths.job_dir)
            ) from exc

    def _bind_start_coordinator(self, paths: JobPaths, state: JobState | None, *, file_only: bool) -> None:
        request = self.read_request(paths.job_dir.name)
        if file_only:
            if request.requires_start_confirmation:
                raise JobBusyError("The installation requires its Blender startup coordinator")
            return
        if request.identity.platform != "windows" or request.requires_start_confirmation:
            return
        if state is not None and state.commit_started:
            return
        if not job_has_pending_transaction(request.identity, request.job_id):
            # An older file-only repair is now resumed in Blender. Keep the selected input and job ID.
            write_job_request(paths.request_path, replace(request, confirm_start=True))

    def discard(self, job_id: str) -> None:
        """Delete one safely abandoned job and all of its in-memory facts."""
        with job_storage_lock(self._jobs_root):
            self._discard_locked(job_id)

    def _discard_locked(self, job_id: str) -> None:

        if self.is_worker_alive(job_id):
            raise JobBusyError("cannot discard a running worker")
        cleanup_job_material(self._identity, self._paths(job_id))
        self._remove_job_dir(job_id)
        self._workers.pop(job_id, None)
        self._accepted_states.pop(job_id, None)
        self._last_exit_codes.pop(job_id, None)
        self._completed_jobs.discard(job_id)

    def complete(self, job_id: str) -> None:
        """Retire the whole job before deletion so partial cleanup cannot repeat installation."""
        with job_storage_lock(self._jobs_root):
            self._complete_locked(job_id)

    def _complete_locked(self, job_id: str) -> None:

        paths = self._paths(job_id)
        if self._worker_alive(job_id, paths):
            raise JobBusyError("cannot complete installation while its worker is running")
        cleanup_job_material(self._identity, paths)
        completed = self._completed_paths(job_id)
        if paths.job_dir.exists() or paths.job_dir.is_symlink():
            if not self._job_dir_is_safe(paths) or completed.job_dir.exists() or completed.job_dir.is_symlink():
                raise DownloaderError("cannot retire an unsafe or conflicting completed job")
            completed.job_dir.parent.mkdir(exist_ok=True)
            rename_path(paths.job_dir, completed.job_dir)
            fsync_directory(self._jobs_root)
            fsync_directory(completed.job_dir.parent)
        self._completed_jobs.add(job_id)
        self._remove_completed_job(job_id)
        self._workers.pop(job_id, None)
        self._accepted_states.pop(job_id, None)
        self._last_exit_codes.pop(job_id, None)

    def record_rejected_reuse(self, job_id: str, error: PackageError) -> bool:
        """Publish a pre-commit rejection. A committed job still needs startup recovery."""
        with job_storage_lock(self._jobs_root):
            paths = self._paths(job_id)
            if not self._job_dir_is_safe(paths) or self._worker_alive(job_id, paths):
                return True
            state = read_job_state(paths.state_path)
            if not state.awaiting_start:
                return True
            if state.commit_started:
                return False
            failed = replace(
                state,
                sequence=state.sequence + 1,
                status=TaskStatus.ERROR,
                error_code=error.code,
                error_message=str(error),
            )
            write_job_state(paths.state_path, failed, durable=True)
            self._accepted_states[job_id] = failed
            write_failure(paths.job_dir / "failure.json", failed, failure_facts(error))
            return True

    def record_install_retry(self, job_id: str) -> None:
        """Persist an incomplete installation that can safely launch a fresh worker."""

        paths = self._paths(job_id)
        if self._worker_alive(job_id, paths):
            raise JobBusyError("cannot record rollback while the installer is running")
        state = self._read_tracked_state(job_id, paths)
        if state is None:
            raise DownloaderError("cannot record rollback without the installer state")
        rolled_back = replace(
            state,
            sequence=state.sequence + 1,
            status=TaskStatus.ERROR,
            stage=WorkStage.INSTALL,
            commit_started=False,
            prepared_dir=None,
            error_code=ErrorCode.INSTALL,
            error_message="runtime installation did not complete; retry installation",
        )
        write_job_state(paths.state_path, rolled_back, durable=True)
        self._accepted_states[job_id] = rolled_back

    def pause(self, job_id: str) -> bool:
        """Ask a live download-stage worker to pause."""

        snapshot = self.snapshot(job_id)
        if (
            not snapshot.worker_alive
            or snapshot.status is not TaskStatus.RUNNING
            or snapshot.stage is not WorkStage.DOWNLOAD
        ):
            return False
        write_job_control(self._paths(job_id).control_path, JobControl(ControlCommand.PAUSE))
        return True

    def stop_before_install(self, job_id: str) -> None:
        """Ask the worker to exit safely before an install commit."""

        write_job_control(self._paths(job_id).control_path, JobControl(ControlCommand.STOP_BEFORE_INSTALL))

    def allow_install(self, job_id: str) -> None:
        """Allow the prepared worker to enter the install transaction."""

        write_job_control(self._paths(job_id).control_path, JobControl(ControlCommand.INSTALL_ALLOWED))

    def wait_for_exit(self, job_id: str, *, timeout_seconds: float) -> bool:
        """Wait until both the tracked process and its worker lock are released."""

        deadline = self._monotonic() + timeout_seconds
        while self._monotonic() < deadline:
            if not self.is_worker_alive(job_id):
                return True
            time.sleep(0.05)
        return False

    def force_stop(self, job_id: str) -> bool:
        """Strong-stop an owned worker only under the install safety guard."""

        handle = self._workers.get(job_id)
        if handle is None:
            return False
        snapshot = self.snapshot(job_id)
        owned_exit_code = handle.poll()
        if owned_exit_code is not None:
            self._last_exit_codes[job_id] = owned_exit_code
            return False
        exit_code = force_stop_worker_under_install_lock(
            self._identity,
            commit_started=snapshot.commit_started,
            handle=handle,
        )
        if exit_code is None:
            return False
        if exit_code >= 0:
            self._last_exit_codes[job_id] = exit_code
        return not self.is_worker_alive(job_id)

    def snapshot(self, job_id: str) -> JobSnapshot:
        """Return persisted worker state combined with current process facts."""

        paths = self._paths(job_id)
        if not paths.job_dir.is_dir():
            if job_id in self._completed_jobs:
                return empty_snapshot(
                    job_id,
                    status=TaskStatus.DONE,
                    worker_alive=False,
                    exit_code=self._last_exit_codes.get(job_id),
                )
            raise JobNotFoundError(f"downloader job does not exist: {job_id}")
        worker_alive = self._worker_alive(job_id, paths)
        state = self._read_tracked_state(job_id, paths)
        exit_code = self._last_exit_codes.get(job_id)
        if state is None:
            snapshot = empty_snapshot(
                job_id,
                status=TaskStatus.PROMPT,
                worker_alive=worker_alive,
                exit_code=exit_code,
            )
            if worker_alive:
                return snapshot
            return replace(
                snapshot,
                status=TaskStatus.ERROR,
                error_code=ErrorCode.WORKER,
                error_message=self._worker_exit_message(exit_code),
            )
        return self._snapshot_from_state(job_id, paths, state, worker_alive=worker_alive, exit_code=exit_code)

    def _snapshot_from_state(
        self, job_id: str, paths: JobPaths, state: JobState, *, worker_alive: bool, exit_code: int | None
    ) -> JobSnapshot:
        worker_stopped_early = self._worker_stopped_early(state, worker_alive=worker_alive)
        status = TaskStatus.ERROR if worker_stopped_early else state.status
        error_code = ErrorCode.WORKER if worker_stopped_early else state.error_code
        error_message = self._worker_exit_message(exit_code) if worker_stopped_early else state.error_message
        facts = read_failure(paths.job_dir, state.sequence, state.stage.value) if error_code is not None else None
        if facts is not None:
            error_message = facts.detail
        return JobSnapshot(
            job_id=job_id,
            status=status,
            stage=state.stage,
            source=state.source,
            downloaded_bytes=state.downloaded_bytes,
            total_bytes=state.total_bytes,
            speed_bytes_per_second=state.speed_bytes_per_second,
            error_code=error_code,
            error_message=error_message,
            failure_reason=None if facts is None else facts.reason,
            failure_location=None if facts is None else facts.location,
            failure_remaining=None if facts is None else facts.remaining,
            commit_started=state.commit_started,
            prepared_dir=Path(state.prepared_dir) if state.prepared_dir is not None else None,
            worker_alive=worker_alive,
            last_worker_exit_code=exit_code,
        )

    def scan(self) -> JobRecoveryScan:
        """Select at most one compatible resumable leftover job."""

        with job_storage_lock(self._jobs_root):
            return self._scan_locked()

    def _scan_locked(self) -> JobRecoveryScan:
        for job_id in existing_job_ids(self._jobs_root / "completed"):
            self._remove_completed_job(job_id)
        return scan_downloader_jobs(
            self._jobs_root,
            self._identity,
            worker_alive=self._worker_alive,
            read_tracked_state=self._read_tracked_state,
        )

    def read_request(self, job_id: str) -> JobRequest:
        """Read the immutable request for one job."""

        paths = self._paths(job_id)
        try:
            return read_job_request(paths.request_path)
        except JobFileError:
            if not paths.job_dir.is_dir():
                raise JobNotFoundError(f"downloader job does not exist: {job_id}") from None
            raise

    def read_prepared(self, job_id: str) -> PreparedRuntimePackage:
        """Read the original verified package facts for one job."""
        return read_prepared_package(self._paths(job_id).prepared_path)

    def is_worker_alive(self, job_id: str) -> bool:
        """Return the combined process-handle and worker-lock liveness fact."""

        return self._worker_alive(job_id, self._paths(job_id))

    def assert_no_running_jobs(self) -> None:
        """Reject an operation while any downloader worker is live."""

        self._assert_can_create(supersedes_job_id=None)

    def _paths(self, job_id: str) -> JobPaths:
        return job_paths_for(self._jobs_root, job_id)

    def _completed_paths(self, job_id: str) -> JobPaths:
        root = self._jobs_root / "completed"
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise DownloaderError("completed job storage is unsafe", reason="directory_conflict", location=str(root))
        return job_paths_for(root, job_id)

    def _remove_completed_job(self, job_id: str) -> None:
        paths = self._completed_paths(job_id)
        root = paths.job_dir.parent
        try:
            remove_job_dir_unsafe_only(root, paths)
            if root.is_dir():
                fsync_directory(root)
                if not any(root.iterdir()):
                    root.rmdir()
                    fsync_directory(self._jobs_root)
        except ValueError as exc:
            raise DownloaderError(str(exc)) from exc

    def _assert_can_create(self, *, supersedes_job_id: str | None) -> None:
        locked = assert_no_locked_downloader_jobs(
            self._jobs_root,
            excluding=supersedes_job_id,
            worker_alive=self._worker_alive,
        )
        if locked is not None:
            raise JobBusyError(f"a worker is still running for downloader job: {locked}")
        if supersedes_job_id is not None:
            paths = self._paths(supersedes_job_id)
            if not self._job_dir_is_safe(paths):
                if not paths.job_dir.is_symlink() and not paths.job_dir.exists():
                    raise JobBusyError("Another coordinator has already retired this installation")
                raise DownloaderError(
                    f"refusing to supersede unsafe downloader job directory: {paths.job_dir}",
                    reason="directory_conflict",
                    location=str(paths.job_dir),
                )
            if self._worker_alive(supersedes_job_id, paths):
                raise JobBusyError(f"the superseded downloader job still has a running worker: {supersedes_job_id}")
            state = self._read_tracked_state(supersedes_job_id, paths)
            if state is not None and (state.commit_started or state.awaiting_start):
                raise JobBusyError("The original installation still needs its coordinator")
            assert_job_unreferenced(self._identity, supersedes_job_id)

    def _worker_alive(self, job_id: str, paths: JobPaths) -> bool:
        handle = self._workers.get(job_id)
        if handle is not None:
            exit_code = handle.poll()
            if exit_code is None:
                return True
            self._last_exit_codes[job_id] = exit_code
            return self._worker_lock_held(paths)
        return self._worker_lock_held(paths)

    @staticmethod
    def _worker_lock_held(paths: JobPaths) -> bool:
        return worker_lock_held(paths)

    @staticmethod
    def _worker_stopped_early(state: JobState, *, worker_alive: bool) -> bool:
        return not worker_alive and (
            state.status is TaskStatus.RUNNING
            or (state.status is TaskStatus.WAITING and state.stage is not WorkStage.START)
        )

    @staticmethod
    def _worker_exit_message(exit_code: int | None) -> str:
        message = "runtime downloader worker exited unexpectedly"
        return message if exit_code is None else f"{message} with code {exit_code}"

    def _read_tracked_state(self, job_id: str, paths: JobPaths) -> JobState | None:
        accepted = self._accepted_states.get(job_id)
        try:
            state = read_job_state(paths.state_path)
        except (JobFileError, OSError):
            return accepted
        if accepted is not None and state.sequence <= accepted.sequence:
            return accepted
        self._accepted_states[job_id] = state
        return state

    def _remove_job_dir(self, job_id: str) -> None:
        paths = self._paths(job_id)
        if self._worker_alive(job_id, paths):
            raise JobBusyError(f"a worker is still running for downloader job: {job_id}")
        try:
            remove_job_dir_unsafe_only(self._jobs_root, paths)
        except ValueError as exc:
            raise DownloaderError(str(exc)) from exc

    def _job_dir_is_safe(self, paths: JobPaths) -> bool:
        return job_dir_is_safe(self._jobs_root, paths)


__all__ = ["DownloaderJobManager"]
