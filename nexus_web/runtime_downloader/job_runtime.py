"""Worker runtime facts: launch protocols, snapshots, and the disk-job recovery scan."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import remove_tree
from .model import (
    ErrorCode,
    HostRequirement,
    JobFileError,
    JobPaths,
    JobRequest,
    JobSource,
    JobState,
    TaskStatus,
    WorkStage,
    job_paths_for,
    read_job_request,
    validate_job_id,
)
from .update_model import RuntimeRequirement, runtime_requirement


class WorkerHandle(Protocol):
    """Minimal live view of one spawned worker process."""

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...

    def kill(self) -> None: ...

    def wait(self, timeout_seconds: float) -> int | None: ...


class WorkerLauncher(Protocol):
    """Thin spawn adapter supplied by the Blender backend or by tests."""

    def launch(self, argv: tuple[str, ...], *, job_dir: Path, stderr_path: Path) -> WorkerHandle: ...


def build_worker_argv(*, python_launch: tuple[str, ...], job_dir: Path, parent_pid: int) -> tuple[str, ...]:
    """Return the worker command line without importing the worker entry module."""

    worker_path = Path(__file__).resolve().with_name("worker.py")
    return (*python_launch, str(worker_path), str(job_dir), str(parent_pid))


@dataclass(frozen=True, slots=True)
class DownloaderTrigger:
    """Blender window/area selected to host the downloader panel."""

    window_pointer: int
    area_pointer: int


@dataclass(frozen=True, slots=True)
class DownloaderPumpResult:
    """Timer-facing result of one downloader pump."""

    keep_timer: bool
    interval_seconds: float


@dataclass(frozen=True, slots=True)
class DownloaderOnlineState:
    """Blender online-access snapshot taken when the user clicks download."""

    allowed: bool
    override_forced: bool


@dataclass(frozen=True, slots=True)
class DownloaderStoragePaths:
    """Writable job and cache roots for one downloader session."""

    jobs_root: Path
    cache_root: Path


@dataclass(frozen=True, slots=True)
class PanelEventResult:
    """Result of dispatching one mouse event to the download card."""

    consumed: bool
    open_zip_picker: bool = False
    open_location: str | None = None
    copy_error: str | None = None


@dataclass(frozen=True, slots=True)
class DownloaderPanelFrame:
    """Current UI scale and content offset in a valid area."""

    scale: float
    offset_x: float = 0.0


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    """Main-process view of one job: persisted state plus worker facts."""

    job_id: str
    status: TaskStatus
    stage: WorkStage
    source: JobSource | None
    downloaded_bytes: int
    total_bytes: int | None
    speed_bytes_per_second: float
    error_code: ErrorCode | None
    error_message: str | None
    commit_started: bool
    prepared_dir: Path | None
    worker_alive: bool
    last_worker_exit_code: int | None
    failure_reason: str | None = None
    failure_location: str | None = None
    failure_remaining: int | None = None


@dataclass(frozen=True, slots=True)
class RecoveredJob:
    """One resumable leftover job selected by the deterministic recovery scan."""

    job_id: str
    request: JobRequest
    last_state: JobState | None

    @property
    def failed_before_commit(self) -> bool:
        state = self.last_state
        return state is not None and state.status is TaskStatus.ERROR and not state.commit_started

    @property
    def selection_rejected(self) -> bool:
        state = self.last_state
        if state is None or not self.failed_before_commit:
            return False
        return state.error_code in (ErrorCode.TARGET_CHANGED, ErrorCode.INCOMPATIBLE) or (
            self.request.source is JobSource.LOCAL and state.error_code is ErrorCode.INVALID_PACKAGE
        )


@dataclass(frozen=True, slots=True)
class JobRecoveryScan:
    """Recovery verdict for every job directory found on disk."""

    resume_candidate: RecoveredJob | None
    locked_job_ids: tuple[str, ...]
    skipped_job_ids: tuple[str, ...]


class SubprocessWorkerLauncher:
    """Production launcher: detached, console-free worker subprocess."""

    def launch(self, argv: tuple[str, ...], *, job_dir: Path, stderr_path: Path) -> WorkerHandle:
        del job_dir
        with stderr_path.open("wb") as stderr_handle:
            if os.name == "nt":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                process = subprocess.Popen(
                    argv,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_handle,
                    creationflags=creationflags,
                )
            else:
                process = subprocess.Popen(
                    argv,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_handle,
                    start_new_session=True,
                )
        return _PopenWorkerHandle(process)


@dataclass(slots=True)
class _PopenWorkerHandle:
    _process: subprocess.Popen[bytes]

    @property
    def pid(self) -> int:
        return self._process.pid

    def poll(self) -> int | None:
        return self._process.poll()

    def kill(self) -> None:
        self._process.kill()

    def wait(self, timeout_seconds: float) -> int | None:
        try:
            return self._process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            return None


def force_stop_worker_under_install_lock(
    identity: HostRequirement,
    *,
    commit_started: bool,
    handle: WorkerHandle | None,
) -> int | None:
    """Strong-stop one worker only under the state+install-lock double condition.

    Returns the worker exit code when a tracked worker was stopped, and
    ``None`` when the double condition does not hold or no handle is owned.
    """

    from ..runtime.availability.package.install import public_runtime_layout
    from ..runtime.availability.package.install_model import PublicRuntimeInstallError

    if commit_started:
        return None
    try:
        layout = public_runtime_layout(identity.platform, identity.arch)
    except PublicRuntimeInstallError:
        return None
    install_lock = SystemFileLock(layout.lock_path, write_diagnostics=False)
    if not install_lock.acquire(blocking=False):
        return None
    try:
        if handle is None:
            return None
        handle.kill()
        return handle.wait(timeout_seconds=5)
    finally:
        install_lock.release()


def worker_lock_held(paths: JobPaths) -> bool:
    """Return whether the job worker lock is held by any process."""

    if not paths.job_dir.is_dir() or paths.job_dir.is_symlink():
        return False
    lock = SystemFileLock(paths.worker_lock_path, write_diagnostics=False)
    try:
        acquired = lock.acquire(blocking=False, existing_only=True)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not acquired:
        return True
    lock.release()
    return False


def job_storage_lock(jobs_root: Path) -> SystemFileLock:
    """Serialize worker entry and record retirement without deleting the lock."""
    if jobs_root.is_symlink() or (jobs_root.exists() and not jobs_root.is_dir()):
        raise JobFileError("downloader job storage is unsafe", reason="directory_conflict", path=jobs_root)
    path = jobs_root / ".lifecycle.lock"
    if path.is_symlink():
        raise JobFileError("downloader lifecycle lock is unsafe", reason="directory_conflict", path=path)
    return SystemFileLock(path, write_diagnostics=False)


def assert_no_locked_downloader_jobs(
    jobs_root: Path,
    *,
    excluding: str | None,
    worker_alive: Callable[[str, JobPaths], bool],
) -> str | None:
    """Return the first job id with a live worker, or None when all are free."""

    for job_id in existing_job_ids(jobs_root):
        if job_id == excluding:
            continue
        try:
            validated = validate_job_id(job_id)
        except ValueError:
            continue
        paths = job_paths_for(jobs_root, validated)
        if job_dir_is_safe(jobs_root, paths) and worker_alive(validated, paths):
            return job_id
    return None


def existing_job_ids(jobs_root: Path) -> tuple[str, ...]:
    """Return every directory entry below the jobs root."""

    if not jobs_root.is_dir():
        return ()
    return tuple(sorted(entry.name for entry in jobs_root.iterdir() if entry.is_dir()))


def remove_job_dir_unsafe_only(jobs_root: Path, paths: JobPaths) -> None:
    """Remove one job directory after the safety shape check."""

    job_dir = paths.job_dir
    if not job_dir.exists() and not job_dir.is_symlink():
        return
    if not job_dir_is_safe(jobs_root, paths):
        raise ValueError(f"refusing to remove unsafe downloader job directory: {job_dir}")
    remove_tree(job_dir)


def job_dir_is_safe(jobs_root: Path, paths: JobPaths) -> bool:
    """Return whether the job directory is a real directory directly below the jobs root."""

    job_dir = paths.job_dir
    if job_dir.is_symlink() or not job_dir.is_dir():
        return False
    return job_dir.resolve(strict=False).parent == jobs_root.resolve(strict=False)


def scan_downloader_jobs(
    jobs_root: Path,
    identity: HostRequirement,
    *,
    worker_alive: Callable[[str, JobPaths], bool],
    read_tracked_state: Callable[[str, JobPaths], JobState | None],
) -> JobRecoveryScan:
    """Deterministically select at most one compatible resumable leftover job."""

    requests, skipped = _scan_valid_requests(jobs_root, identity)
    superseded = {request.supersedes_job_id for request in requests.values() if request.supersedes_job_id is not None}
    locked: list[str] = []
    candidates: list[RecoveredJob] = []
    for skipped_job_id in skipped:
        try:
            validated = validate_job_id(skipped_job_id)
        except ValueError:
            continue
        skipped_paths = job_paths_for(jobs_root, validated)
        if job_dir_is_safe(jobs_root, skipped_paths) and worker_alive(validated, skipped_paths):
            locked.append(validated)
    for job_id, request in requests.items():
        paths = job_paths_for(jobs_root, job_id)
        if worker_alive(job_id, paths):
            locked.append(job_id)
            continue
        if job_id in superseded:
            continue
        candidates.append(RecoveredJob(job_id=job_id, request=request, last_state=read_tracked_state(job_id, paths)))
    candidate = min(candidates, key=lambda job: (job.request.created_at_unix_ms, job.job_id)) if candidates else None
    return JobRecoveryScan(
        resume_candidate=candidate,
        locked_job_ids=tuple(sorted(locked)),
        skipped_job_ids=tuple(sorted(skipped)),
    )


def _scan_valid_requests(jobs_root: Path, identity: HostRequirement) -> tuple[dict[str, JobRequest], list[str]]:
    """Read every leftover job request, skipping invalid or incompatible ones."""

    requests: dict[str, JobRequest] = {}
    skipped: list[str] = []
    if not jobs_root.is_dir():
        return requests, skipped
    for entry in sorted(jobs_root.iterdir(), key=lambda path: path.name):
        if entry.name == ".lifecycle.lock":
            continue
        if entry.is_symlink() or not entry.is_dir():
            skipped.append(entry.name)
            continue
        try:
            job_id = validate_job_id(entry.name)
        except ValueError:
            skipped.append(entry.name)
            continue
        try:
            request = read_job_request(job_paths_for(jobs_root, job_id).request_path)
        except (JobFileError, OSError):
            skipped.append(job_id)
            continue
        required = (
            runtime_requirement(request.identity) if isinstance(identity, RuntimeRequirement) else request.identity
        )
        if request.job_id != job_id or required != identity:
            skipped.append(job_id)
            continue
        requests[job_id] = request
    return requests, skipped


__all__ = [
    "DownloaderOnlineState",
    "force_stop_worker_under_install_lock",
    "DownloaderPumpResult",
    "DownloaderTrigger",
    "JobRecoveryScan",
    "JobSnapshot",
    "RecoveredJob",
    "SubprocessWorkerLauncher",
    "WorkerHandle",
    "WorkerLauncher",
    "assert_no_locked_downloader_jobs",
    "build_worker_argv",
    "existing_job_ids",
    "job_dir_is_safe",
    "remove_job_dir_unsafe_only",
    "scan_downloader_jobs",
    "worker_lock_held",
]
