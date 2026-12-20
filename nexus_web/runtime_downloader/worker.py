"""Unique runtime downloader worker process entry.

The worker owns only atomic state.json writes, the control-command pump, and
the single linear pipeline.  It never talks to Blender APIs; the parent PID is
passed as a launch argument and checked through the shared pid_is_alive helper.
"""

from __future__ import annotations

import os
import sys
import time
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

_EXTENSION_ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    if str(_EXTENSION_ROOT) not in sys.path:
        sys.path.insert(0, str(_EXTENSION_ROOT))
    __package__ = "nexus_web.runtime_downloader"

from ..cef.process_control import pid_is_alive
from ..identity.paths import runtime_cache_root
from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import filesystem_path, fsync_tree
from ..runtime.availability.package.install import public_runtime_layout
from ..runtime.availability.package.install_model import PublicRuntimeInstallError
from ..runtime.availability.package.inventory import inspect_runtime_versions
from ..runtime.availability.package.public_runtime import PublicRuntimePackageLayout
from .artifact_download import download_artifact
from .diagnostics import failure_facts, redact_detail, write_failure
from .install import InstallHooks, run_install_stage
from .job_runtime import job_storage_lock
from .model import (
    ControlCommand,
    ErrorCode,
    JobFileError,
    JobPaths,
    JobRequest,
    JobSource,
    JobState,
    ParentGone,
    PauseRequested,
    StopRequested,
    TaskStatus,
    WorkStage,
    read_job_control,
    read_job_request,
    read_job_state,
    write_job_state,
)
from .package import (
    PackageArtifactInput,
    PackageError,
    PackageHooks,
    PreparedRuntimePackage,
    assert_online_transfer_space,
    prepare_runtime_package,
    read_prepared_package,
    validate_prepared_runtime_package,
    write_prepared_package,
)
from .selection import check_prepared_selection, remember_selection, select_job_artifact
from .transactions import cleanup_failed_preparation, recover_transaction_package
from .transfer import (
    RemoteArtifact,
    TransferError,
    TransferHooks,
    fetch_manifest,
    source_key_for_manifest_url,
)
from .update_model import compatibility_identity

_EXIT_OK = 0
_EXIT_REQUEST_INVALID = 3
_EXIT_LOCK_HELD = 5

_CONTROL_POLL_INTERVAL_SECONDS = 0.1


class JobStateWriter:
    """Single-writer state.json owner with a monotonic sequence."""

    def __init__(self, path: Path, *, initial_sequence: int = 0) -> None:
        self._path = path
        self._sequence = initial_sequence

    @property
    def sequence(self) -> int:
        return self._sequence

    def write(self, state: JobState, *, durable: bool) -> JobState:
        """Persist the next snapshot with an incremented sequence."""

        self._sequence += 1
        next_state = replace(state, sequence=self._sequence)
        write_job_state(self._path, next_state, durable=durable)
        return next_state


class _PipelineReporter:
    """Tracks the newest job snapshot so the pipeline only reports changes."""

    def __init__(self, writer: JobStateWriter, initial_state: JobState) -> None:
        self._writer = writer
        self._state = initial_state
        self._lock_wait_reported = False

    def begin_stage(self, stage: WorkStage) -> None:
        if self._state.status is TaskStatus.RUNNING and self._state.stage is stage:
            return
        self._state = self._writer.write(
            replace(self._state, status=TaskStatus.RUNNING, stage=stage),
            durable=True,
        )

    def begin_download(self, artifact: RemoteArtifact) -> None:
        self._state = self._writer.write(
            replace(
                self._state,
                status=TaskStatus.RUNNING,
                stage=WorkStage.DOWNLOAD,
                artifact_id=artifact.artifact_id,
                artifact_url=artifact.url,
                total_bytes=artifact.size_bytes,
            ),
            durable=True,
        )

    def report_progress(self, downloaded: int, total: int | None, speed: float) -> None:
        self._state = self._writer.write(
            replace(
                self._state,
                status=TaskStatus.RUNNING,
                downloaded_bytes=downloaded,
                total_bytes=total,
                speed_bytes_per_second=speed,
            ),
            durable=False,
        )

    def report_lock_wait(self) -> None:
        if self._lock_wait_reported:
            return
        self._lock_wait_reported = True
        self._state = self._writer.write(
            replace(self._state, status=TaskStatus.WAITING, stage=WorkStage.DOWNLOAD),
            durable=True,
        )

    def prepared(self, prepared_dir: Path) -> None:
        self._state = self._writer.write(
            replace(self._state, status=TaskStatus.WAITING, stage=WorkStage.NONE, prepared_dir=str(prepared_dir)),
            durable=True,
        )

    def waiting_install(self) -> None:
        self._state = self._writer.write(
            replace(self._state, status=TaskStatus.WAITING, stage=WorkStage.INSTALL),
            durable=True,
        )

    def commit_started(self) -> None:
        self._state = self._writer.write(replace(self._state, commit_started=True), durable=True)

    def waiting_start(self) -> None:
        self._state = self._writer.write(
            replace(self._state, status=TaskStatus.WAITING, stage=WorkStage.START),
            durable=True,
        )

    def paused(self) -> None:
        self._state = self._writer.write(replace(self._state, status=TaskStatus.PAUSED), durable=True)

    def error(self, code: ErrorCode, message: str) -> None:
        self._state = self._writer.write(
            replace(self._state, status=TaskStatus.ERROR, error_code=code, error_message=redact_detail(message)),
            durable=True,
        )

    def flush(self) -> None:
        self._state = self._writer.write(self._state, durable=True)


def check_work_control(*, control_path: Path, parent_pid: int, stage: WorkStage) -> None:
    """Apply control commands and the parent-liveness rule between work chunks."""

    if not pid_is_alive(parent_pid):
        raise ParentGone
    try:
        control = read_job_control(control_path)
    except (JobFileError, OSError):
        control = None
    if control is None:
        return
    if control.command is ControlCommand.PAUSE and stage is WorkStage.DOWNLOAD:
        raise PauseRequested
    if control.command is ControlCommand.STOP_BEFORE_INSTALL:
        raise StopRequested


def wait_for_install_allowed(*, control_path: Path, parent_pid: int, stage: WorkStage) -> None:
    """Block the pipeline after prepared until install is allowed, stopped, or orphaned."""

    while True:
        if not pid_is_alive(parent_pid):
            raise ParentGone
        try:
            control = read_job_control(control_path)
        except (JobFileError, OSError):
            control = None
        if control is not None:
            if control.command is ControlCommand.INSTALL_ALLOWED:
                return
            if control.command is ControlCommand.STOP_BEFORE_INSTALL:
                raise StopRequested
        time.sleep(_CONTROL_POLL_INTERVAL_SECONDS)


def run_worker(job_dir: Path, parent_pid: int, *, allow_network: bool = True) -> int:
    """Run the single pipeline for one job directory under its worker lock."""

    job_dir = filesystem_path(job_dir)
    paths = JobPaths(job_dir)
    lock = SystemFileLock(paths.worker_lock_path, diagnostics={"pid": os.getpid(), "schema_version": 1})
    with job_storage_lock(job_dir.parent):
        if not job_dir.is_dir() or job_dir.is_symlink() or not paths.request_path.is_file():
            return _EXIT_REQUEST_INVALID
        if not lock.acquire(blocking=False):
            sys.stderr.write(f"worker lock is already held for job {job_dir}; exiting without touching state\n")
            return _EXIT_LOCK_HELD
    try:
        return _run_locked(paths, parent_pid, allow_network=allow_network)
    finally:
        lock.release()


def main(argv: list[str] | None = None) -> int:
    """Script entry: worker.py <job_dir> <parent_pid>."""

    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (2, 3) or (len(args) == 3 and args[2] != "--offline-recovery"):
        sys.stderr.write("usage: worker.py <job_dir> <parent_pid>\n")
        return 2
    try:
        parent_pid = int(args[1])
    except ValueError:
        sys.stderr.write(f"invalid parent pid: {args[1]!r}\n")
        return 2
    return run_worker(Path(args[0]).resolve(), parent_pid, allow_network=len(args) == 2)


def _run_locked(paths: JobPaths, parent_pid: int, *, allow_network: bool = True) -> int:
    try:
        request = read_job_request(paths.request_path)
    except (JobFileError, OSError) as exc:
        sys.stderr.write(f"cannot read the immutable job request: {exc}\n")
        return _EXIT_REQUEST_INVALID
    if paths.job_dir.name != request.job_id:
        sys.stderr.write(
            f"immutable job request id does not match its directory: {request.job_id!r} != {paths.job_dir.name!r}\n"
        )
        return _EXIT_REQUEST_INVALID
    if not pid_is_alive(parent_pid):
        sys.stderr.write("parent process is already gone; exiting before any work\n")
        return _EXIT_OK
    writer = JobStateWriter(paths.state_path, initial_sequence=_resume_sequence(paths))
    initial = JobState(
        sequence=0,
        status=TaskStatus.RUNNING,
        stage=_first_stage(request),
        source=request.source,
        artifact_id=None,
        artifact_url=request.manifest_url if request.source is JobSource.ONLINE else None,
        local_zip_path=request.local_zip_path,
        downloaded_bytes=0,
        total_bytes=None,
        speed_bytes_per_second=0.0,
        prepared_dir=None,
        commit_started=False,
        error_code=None,
        error_message=None,
    )
    reporter = _PipelineReporter(writer, writer.write(initial, durable=True))
    try:
        _run_pipeline(request, paths, reporter, parent_pid, allow_network=allow_network)
    except PauseRequested:
        reporter.paused()
        sys.stderr.write("paused by user; resumable snapshot persisted\n")
        return _EXIT_OK
    except StopRequested:
        reporter.flush()
        sys.stderr.write("stopped before install by the main process\n")
        return _EXIT_OK
    except ParentGone:
        reporter.flush()
        sys.stderr.write("parent process disappeared; exiting safely\n")
        return _EXIT_OK
    except (TransferError, PackageError) as exc:
        _record_failure(paths, request, reporter, exc)
    return _EXIT_OK


def _record_failure(
    paths: JobPaths, request: JobRequest, reporter: _PipelineReporter, exc: TransferError | PackageError
) -> None:
    reporter.error(exc.code, str(exc))
    state = read_job_state(paths.state_path)
    facts = failure_facts(exc)
    directory_conflict = (
        isinstance(exc.__cause__, PublicRuntimeInstallError) and exc.__cause__.reason == "directory_conflict"
    )
    if not state.commit_started and not directory_conflict:
        try:
            cleanup_failed_preparation(request.identity, request.job_id)
        except (OSError, PublicRuntimeInstallError) as cleanup_error:
            facts = replace(
                facts, reason="cleanup", detail=redact_detail(f"{exc}; staging cleanup failed: {cleanup_error}")
            )
    write_failure(paths.job_dir / "failure.json", state, facts)
    sys.stderr.write(f"work failed with code {exc.code}: {redact_detail(str(exc))}\n")


def _run_pipeline(
    request: JobRequest, paths: JobPaths, reporter: _PipelineReporter, parent_pid: int, *, allow_network: bool = True
) -> None:
    """Single linear pipeline; the install transaction lands with its own commit."""

    layout = public_runtime_layout(request.identity.platform, request.identity.arch)
    package_hooks = PackageHooks(
        check_control=lambda stage: check_work_control(
            control_path=paths.control_path,
            parent_pid=parent_pid,
            stage=stage,
        ),
        report_stage=reporter.begin_stage,
    )
    try:
        inspect_runtime_versions(layout).require_clear()
        prepared = recover_transaction_package(request, paths, layout)
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        raise PackageError(ErrorCode.INSTALL, str(exc)) from exc
    if prepared is None:
        prepared = _recover_prepared(request, paths, layout, package_hooks)
    if prepared is None:
        with ExitStack() as leases:
            if request.source is JobSource.ONLINE:
                if not allow_network:
                    raise PackageError(
                        ErrorCode.OFFLINE, "Local recovery materials are insufficient; online access is disabled"
                    )
                zip_path, online_artifact, zip_sha256 = _fetch_and_download(
                    request,
                    paths,
                    reporter,
                    parent_pid,
                    layout.root,
                    leases,
                )
            else:
                if request.local_zip_path is None:
                    raise PackageError(ErrorCode.INVALID_PACKAGE, "the job request carries no local ZIP path")
                zip_path, online_artifact, zip_sha256 = Path(request.local_zip_path), None, None
            prepared = prepare_runtime_package(
                zip_path=zip_path,
                source=request.source,
                layout=layout,
                job_id=request.job_id,
                identity=request.identity,
                artifact=PackageArtifactInput(
                    online_artifact=online_artifact,
                    zip_sha256=zip_sha256,
                    remember_local=lambda digest: remember_selection(request, paths, digest),
                    manifest_source_key=(
                        None if request.manifest_url is None else source_key_for_manifest_url(request.manifest_url)
                    ),
                ),
                hooks=package_hooks,
            )
        try:
            fsync_tree(prepared.staging_path)
            write_prepared_package(paths.prepared_path, prepared)
        except OSError as exc:
            raise PackageError(ErrorCode.INSTALL, f"The prepared runtime could not be persisted: {exc}") from exc
    check_prepared_selection(request, paths, prepared, layout)
    reporter.prepared(prepared.staging_path)
    wait_for_install_allowed(control_path=paths.control_path, parent_pid=parent_pid, stage=WorkStage.NONE)
    run_install_stage(
        layout=layout,
        prepared=prepared,
        transaction_id=request.job_id,
        purpose=request.purpose,
        requirement=request.identity,
        target=request.target,
        confirm_start=request.confirm_start,
        hooks=_install_hooks(paths, reporter, parent_pid),
    )


def _install_hooks(paths: JobPaths, reporter: _PipelineReporter, parent_pid: int) -> InstallHooks:
    return InstallHooks(
        check_control=lambda stage: check_work_control(
            control_path=paths.control_path,
            parent_pid=parent_pid,
            stage=stage,
        ),
        report_stage=reporter.begin_stage,
        report_lock_wait=reporter.waiting_install,
        report_commit_started=reporter.commit_started,
        report_installed=reporter.waiting_start,
        sleep=time.sleep,
        monotonic=time.monotonic,
    )


def _fetch_and_download(
    request: JobRequest,
    paths: JobPaths,
    reporter: _PipelineReporter,
    parent_pid: int,
    public_root: Path,
    leases: ExitStack,
) -> tuple[Path, RemoteArtifact, str]:
    """Fetch the manifest, select the artifact, and return the verified ZIP."""

    if request.manifest_url is None:
        raise TransferError(ErrorCode.NO_PACKAGE, "the job request carries no manifest URL")
    hooks = TransferHooks(
        check_control=lambda stage: check_work_control(
            control_path=paths.control_path,
            parent_pid=parent_pid,
            stage=stage,
        ),
        report_stage=reporter.begin_stage,
        report_progress=reporter.report_progress,
        report_lock_wait=reporter.report_lock_wait,
        sleep=time.sleep,
        monotonic=time.monotonic,
    )
    manifest = fetch_manifest(request.manifest_url, hooks)
    artifact = select_job_artifact(request, paths, manifest)
    cache_root = runtime_cache_root()
    source_key = source_key_for_manifest_url(request.manifest_url)
    reporter.begin_download(artifact)
    try:
        result = download_artifact(
            artifact=artifact,
            identity=compatibility_identity(artifact),
            cache_root=cache_root,
            source_key=source_key,
            hooks=hooks,
            check_space=lambda remaining: assert_online_transfer_space(
                cache_root=cache_root,
                public_root=public_root,
                remaining_download_bytes=remaining,
                unpacked_size_bytes=artifact.unpacked_size_bytes,
            ),
            retain_lock=True,
        )
    except TransferError as exc:
        if exc.http_status in (404, 410):
            refreshed = fetch_manifest(request.manifest_url, hooks)
            if artifact not in refreshed.packages:
                raise TransferError(ErrorCode.TARGET_CHANGED, "The accepted runtime was withdrawn") from exc
        raise
    if result.lease is not None:
        leases.callback(result.lease.release)
    return result.zip_path, artifact, result.sha256


def _recover_prepared(
    request: JobRequest,
    paths: JobPaths,
    layout: PublicRuntimePackageLayout,
    hooks: PackageHooks,
) -> PreparedRuntimePackage | None:
    if not paths.prepared_path.is_file():
        return None
    try:
        prepared = read_prepared_package(paths.prepared_path)
        return validate_prepared_runtime_package(
            prepared,
            source=request.source,
            layout=layout,
            job_id=request.job_id,
            identity=request.identity,
            hooks=hooks,
        )
    except PackageError:
        return None


def _first_stage(request: JobRequest) -> WorkStage:
    return WorkStage.FETCH if request.source is JobSource.ONLINE else WorkStage.VERIFY


def _resume_sequence(paths: JobPaths) -> int:
    try:
        return read_job_state(paths.state_path).sequence
    except (JobFileError, OSError):
        return 0


if __name__ == "__main__":
    os.chdir(_EXTENSION_ROOT)
    raise SystemExit(main())


__all__ = [
    "JobStateWriter",
    "check_work_control",
    "main",
    "run_worker",
    "wait_for_install_allowed",
]
