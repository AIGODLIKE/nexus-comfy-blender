"""Install authorization, service handoff, and compatible-update recovery."""

from __future__ import annotations

from pathlib import Path

from ..identity.runtime import MACOS_RUNTIME_EXECUTABLE_NAME
from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import filesystem_path
from ..runtime.availability.package.install import public_runtime_layout
from ..runtime.availability.package.install_model import read_install_pending_marker
from ..runtime.availability.package.macos import read_macos_download_marker
from ..runtime.availability.package.origin import RuntimeOriginSource, RuntimePackageOrigin, read_runtime_origin
from ..runtime.availability.package.ownership import runtime_transaction_lock
from ..runtime.availability.package.public_runtime import read_current_pointer
from ..runtime.availability.package.windows import WINDOWS_HELPER_EXE_NAME
from .compatible_update import (
    ConfirmedUpdateCleanupError,
    compatible_update_confirmation_committed,
    compatible_update_pending,
    confirm_compatible_update,
    installed_runtime_matches_target,
    read_compatible_update_marker,
    recover_pending_compatible_update,
    rollback_compatible_update,
)
from .controller_contracts import DownloaderError, InstallGate, JobBusyError, JobNotFoundError, RuntimeServiceGateway
from .job_manager import DownloaderJobManager
from .model import ErrorCode, HostRequirement, JobPurpose, JobRequest, JobSource, TaskStatus, WorkStage
from .prepared_package import PackageError, require_original_repair_identity
from .update_model import RuntimeCompatibilityIdentity, accepts_artifact, compatibility_identity


def _matches_process_image(platform: str, pid: int, reported: str, expected: Path) -> bool:
    from ..cef.process_control import macos_process_executable
    from ..cef.windows_lifecycle import windows_process_executable

    image = macos_process_executable(pid) if platform == "macos" else windows_process_executable(pid)
    if image is None:
        return False
    try:
        # A signed macOS clone can be another hard link to the selected executable.
        return filesystem_path(Path(reported)).resolve() == filesystem_path(expected).resolve() and filesystem_path(
            Path(image)
        ).samefile(filesystem_path(expected))
    except OSError:
        return False


def _matches_installed_identity(
    request: JobRequest, installed: RuntimeCompatibilityIdentity, origin: RuntimePackageOrigin
) -> bool:
    return installed == compatibility_identity(origin) and accepts_artifact(request.identity, installed)


class InstallOrchestrator:
    """Owns the install-authorization gate and the service-start handoff."""

    def __init__(
        self,
        *,
        jobs: DownloaderJobManager,
        identity: HostRequirement,
        services: RuntimeServiceGateway,
    ) -> None:
        self._jobs = jobs
        self._identity = identity
        self._services = services
        self._install_gates: dict[str, InstallGate] = {}
        self._broker_stop_ledger: set[str] = set()
        self._service_failures: dict[str, str] = {}
        self._service_reasons: dict[str, str] = {}
        self._macos_approval_jobs: dict[str, Path] = {}
        self._macos_confirmation_jobs: dict[str, bool] = {}
        self._frame_job: str | None = None
        self._transaction_owner: SystemFileLock | None = None
        self._owner_job: str | None = None

    def claim_transaction(self, job_id: str | None) -> bool:
        if self._transaction_owner is not None:
            return self._owner_job == job_id
        owner = runtime_transaction_lock(public_runtime_layout(self._identity.platform, self._identity.arch))
        if not owner.acquire(blocking=False):
            return False
        self._transaction_owner = owner
        self._owner_job = job_id
        return True

    def release_transaction(self) -> None:
        if self._transaction_owner is not None:
            self._transaction_owner.release()
        self._transaction_owner = None
        self._owner_job = None

    def allow_install_when_ready(self, job_id: str, *, force_service_stop: bool = False) -> InstallGate:
        """Authorize install after session/occupancy checks and local service stops."""

        snapshot = self._jobs.snapshot(job_id)
        if (
            snapshot.status is not TaskStatus.WAITING
            or snapshot.stage is not WorkStage.NONE
            or not snapshot.worker_alive
        ):
            return self._record_gate(job_id, InstallGate.WORKER_NOT_READY)
        request = self._jobs.read_request(job_id)
        if not self.claim_transaction(job_id):
            return self._wait_for_other_coordinator(job_id)
        if self._can_reuse_without_service_snapshot(request, force_service_stop=force_service_stop):
            self._jobs.allow_install(job_id)
            return self._record_gate(job_id, InstallGate.ALLOWED)
        if self._services.has_active_web_sessions():
            return self._record_gate(job_id, InstallGate.WAITING_FOR_SESSIONS)
        self._services.stop_helper()
        if self._services.runtime_package_in_use():
            return self._record_gate(job_id, InstallGate.WAITING_FOR_USAGE)
        if job_id in self._broker_stop_ledger:
            self._jobs.allow_install(job_id)
            return self._record_gate(job_id, InstallGate.ALLOWED)
        if request.snapshots_macos_service:
            self._services.snapshot_frame_broker(job_id)
        self._broker_stop_ledger.add(job_id)
        if not self._services.stop_frame_broker():
            if request.snapshots_macos_service:
                self._services.restore_frame_broker(job_id)
            else:
                self._services.activate_frame_broker()
            self._broker_stop_ledger.discard(job_id)
            raise DownloaderError("frame broker could not be stopped before the install")
        self._jobs.allow_install(job_id)
        return self._record_gate(job_id, InstallGate.ALLOWED)

    def _wait_for_other_coordinator(self, job_id: str) -> InstallGate:
        # The lock holder may be waiting for this process's warm, idle Helper lease.
        if self._owner_job is None and not self._services.has_active_web_sessions():
            self._services.stop_helper()
        return self._record_gate(job_id, InstallGate.WAITING_FOR_USAGE)

    def _can_reuse_without_service_snapshot(self, request: JobRequest, *, force_service_stop: bool = False) -> bool:
        if force_service_stop:
            return False
        if request.purpose is JobPurpose.COMPATIBLE_UPDATE:
            return self.confirmed_target_is_current(request)
        return (
            request.purpose is JobPurpose.REPAIR
            and not request.snapshots_macos_service
            and self._services.public_runtime_available()
        )

    def waiting_for_runtime_release(self, job_id: str) -> bool:
        """Return whether install is blocked by a live runtime user."""

        return self._install_gates.get(job_id) in {
            InstallGate.WAITING_FOR_SESSIONS,
            InstallGate.WAITING_FOR_USAGE,
        }

    def service_failure(self, job_id: str) -> str | None:
        """Return the platform-service failure layered over one worker snapshot."""

        return self._service_failures.get(job_id)

    def service_failure_reason(self, job_id: str) -> str | None:
        return self._service_reasons.get(job_id)

    def clear_service_failure(self, job_id: str) -> None:
        self._service_failures.pop(job_id, None)
        self._service_reasons.pop(job_id, None)

    def waiting_for_macos_approval(self, job_id: str) -> bool:
        """Return whether the same installed copy is awaiting the user's retry."""

        return job_id in self._macos_approval_jobs

    def approval_app(self, job_id: str) -> Path | None:
        return self._macos_approval_jobs.get(job_id)

    def waiting_for_frame(self, job_id: str) -> bool:
        return self._frame_job == job_id

    def has_unconfirmed_start(self, job_id: str) -> bool:
        """Return whether cancellation must restore an unconfirmed transaction."""

        return (
            job_id in self._macos_approval_jobs or job_id in self._macos_confirmation_jobs or self._frame_job == job_id
        )

    def finalize_service_start(self, job_id: str, *, retry: bool = False) -> bool:
        """Refresh availability, activate platform services, and start the helper."""

        already_owned = self._owner_job == job_id
        if not self.claim_transaction(job_id):
            return False
        try:
            snapshot = self._jobs.snapshot(job_id)
        except JobNotFoundError:
            self.release_transaction()
            return False
        if snapshot.status is TaskStatus.DONE:
            self._complete_job(job_id)
            return True
        if not self._ready_to_start(snapshot.status, snapshot.stage, snapshot.worker_alive):
            if not already_owned:
                self.release_transaction()
            return False
        if self.waiting_for_macos_approval(job_id) and not retry:
            return False
        request = self._jobs.read_request(job_id)
        if self._service_reasons.get(job_id) == "cleanup":
            return self._finish_update(job_id, request, cleanup_only=True)
        if (
            self._frame_job != job_id
            and job_id not in self._macos_confirmation_jobs
            and not self._start_services(job_id, request, retry=retry)
        ):
            return False
        return self._confirm_started_runtime(job_id, request)

    def _start_services(self, job_id: str, request: JobRequest, *, retry: bool) -> bool:
        approval_app = self._macos_approval_jobs.pop(job_id, None)
        self.clear_service_failure(job_id)
        self._services.invalidate_availability_cache()
        self._broker_stop_ledger.discard(job_id)
        if not self._services.activate_frame_broker():
            self._record_start_failure(job_id, request)
            return False
        if not self._services.start_helper():
            if (
                not retry or (approval_app is not None and self._services.macos_execution_denied(approval_app))
            ) and self._wait_for_macos_approval(job_id, request):
                return False
            self._record_start_failure(job_id, request)
            return False
        if request.snapshots_macos_service:
            # AMFI may still report its temporary code-sign clone at launch.
            # Verify the executable file on the next pump without restarting or relaxing its identity.
            self._macos_confirmation_jobs[job_id] = False
            self._service_failures.pop(job_id, None)
            return False
        return True

    def _confirm_started_runtime(self, job_id: str, request: JobRequest) -> bool:
        process = self._services.helper_process_identity()
        if not self._started_helper_matches_current(request, process):
            if self._macos_confirmation_jobs.get(job_id) is False:
                # The first kernel path query can itself race the code-sign clone's removal.
                # Recheck once on the next pump; neither path nor identity requirements change.
                self._macos_confirmation_jobs[job_id] = True
                return False
            self._macos_confirmation_jobs.pop(job_id, None)
            self._close_confirmation()
            self._services.stop_helper()
            self._record_start_failure(job_id, request)
            return False
        self._macos_confirmation_jobs.pop(job_id, None)
        if (
            request.purpose is JobPurpose.REPAIR
            and request.identity != self._identity
            and not self._verify_original_repair(request)
        ):
            return False
        if self._requires_frame_confirmation(request):
            self._frame_job = job_id
            pid, _ = process
            try:
                if pid is None:
                    raise DownloaderError("Runtime disappeared during frame confirmation")
                if not self._services.poll_update_confirmation(job_id, pid):
                    return False
                self._close_confirmation()
            except (OSError, ValueError, RuntimeError) as exc:
                self._services.report_error(f"Runtime frame confirmation failed: {exc}")
                self._close_confirmation()
                self._services.stop_helper()
                self._record_start_failure(job_id, request)
                return False
        return self._finish_update(job_id, request)

    def _requires_frame_confirmation(self, request: JobRequest) -> bool:
        return request.purpose is JobPurpose.COMPATIBLE_UPDATE or (
            request.confirm_start
            and request.identity.platform == "windows"
            and self._jobs.snapshot(request.job_id).commit_started
        )

    def _verify_original_repair(self, request: JobRequest) -> bool:
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            require_original_repair_identity(layout, read_current_pointer(layout).package_id, request.identity)
            return True
        except (PackageError, OSError, ValueError) as exc:
            error = exc if isinstance(exc, PackageError) else PackageError(ErrorCode.INVALID_PACKAGE, str(exc))
        job_id = request.job_id
        try:
            if not self._jobs.record_rejected_reuse(job_id, error):
                self._service_failures[job_id] = str(error)
                self._service_reasons[job_id] = error.reason or "invalid_package"
                return False
        except (OSError, ValueError) as exc:
            self._service_failures[job_id] = f"Could not save repair failure: {exc}"
            self._service_reasons[job_id] = "write"
        self.release_transaction()
        return False

    def _close_confirmation(self) -> None:
        if self._frame_job is not None:
            self._services.close_update_confirmation()
            self._frame_job = None

    @staticmethod
    def _ready_to_start(status: TaskStatus, stage: WorkStage, worker_alive: bool) -> bool:
        return status is TaskStatus.WAITING and stage is WorkStage.START and not worker_alive

    def _wait_for_macos_approval(self, job_id: str, request: JobRequest) -> bool:
        if not request.snapshots_macos_service:
            return False
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            marker = read_compatible_update_marker(layout)
            if marker is None or marker.transaction_id != job_id or marker.phase != "switched":
                return False
            package_id = read_current_pointer(layout).package_id
            if (
                package_id != marker.new_package_id
                or read_macos_download_marker(layout.package_root(package_id)) is None
            ):
                return False
        except (OSError, ValueError, RuntimeError) as exc:
            self._services.report_error(f"Cannot check the installed Mac runtime's download marker: {exc}")
            return False
        self._macos_approval_jobs[job_id] = layout.package_root(package_id)
        self._service_failures[job_id] = "runtime startup needs macOS approval; approve this copy and retry"
        return True

    def _record_start_failure(self, job_id: str, request: JobRequest) -> bool:
        if not request.requires_start_confirmation:
            self._service_failures[job_id] = "runtime installed, but platform services or helper did not start"
            return False
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            protected = (
                self._services.runtime_package_in_use()
                or compatible_update_confirmation_committed(
                    layout, transaction_id=job_id, expected_target=request.target
                )
                or self.confirmed_target_is_current(request)
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self._service_failures[job_id] = f"runtime startup failed; its recovery state cannot be verified: {exc}"
            return False
        if protected:
            self._service_failures[job_id] = (
                "runtime startup failed; the installed runtime remains protected from rollback"
            )
            return False
        restored = self._restore_previous_runtime(job_id)
        self._record_restored_job(job_id, restored)
        self._service_failures[job_id] = (
            "compatible update failed to start; the previous runtime was restored"
            if restored
            else "compatible update failed to start and automatic rollback needs recovery"
        )
        return restored

    def _record_restored_job(self, job_id: str, restored: bool) -> None:
        if restored:
            self._jobs.record_install_retry(job_id)
            self._service_reasons[job_id] = "rolled_back"
            self.release_transaction()

    def _finish_update(self, job_id: str, request: JobRequest, *, cleanup_only: bool = False) -> bool:
        if request.requires_start_confirmation and not self._confirm_update(job_id, request, cleanup_only=cleanup_only):
            return False
        self._complete_job(job_id)
        return True

    def _confirm_update(self, job_id: str, request: JobRequest, *, cleanup_only: bool) -> bool:
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            confirmed = confirm_compatible_update(
                layout,
                transaction_id=request.job_id,
                expected_target=request.target,
                cleanup_only=cleanup_only,
            )
            if not confirmed and not self.confirmed_target_is_current(request):
                # With no update marker, an uncommitted repair reused worker-verified current.
                reused_current = (
                    request.purpose is JobPurpose.REPAIR
                    and not self._jobs.snapshot(job_id).commit_started
                    and read_install_pending_marker(layout) is None
                )
                if not reused_current:
                    raise DownloaderError("The runtime installation no longer has a matching startup transaction.")
        except (OSError, ValueError, RuntimeError) as exc:
            try:
                committed = compatible_update_confirmation_committed(
                    layout,
                    transaction_id=request.job_id,
                    expected_target=request.target,
                )
            except (OSError, ValueError, RuntimeError):
                committed = False
            if cleanup_only or committed or isinstance(exc, ConfirmedUpdateCleanupError):
                self._service_reasons[job_id] = "cleanup"
                self._service_failures[job_id] = (
                    f"runtime update is active, but confirmation cleanup is incomplete and will be retried: {exc}"
                )
                return False
            restored = self._restore_previous_runtime(job_id)
            self._record_restored_job(job_id, restored)
            self._service_failures[job_id] = (
                "compatible update confirmation failed; the previous runtime was restored"
                if restored
                else "compatible update confirmation failed and automatic rollback needs recovery"
            )
            return False
        return True

    def _started_helper_matches_current(self, request: JobRequest, process: tuple[int | None, str | None]) -> bool:
        if request.identity.platform not in {"windows", "macos"}:
            return True
        pid, executable = process
        if not isinstance(pid, int) or pid <= 0 or not isinstance(executable, str) or not executable:
            return False
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            package_id = read_current_pointer(layout).package_id
        except (OSError, ValueError, RuntimeError):
            return False
        expected = layout.package_root(package_id) / (
            "Contents/MacOS/" + MACOS_RUNTIME_EXECUTABLE_NAME
            if request.identity.platform == "macos"
            else WINDOWS_HELPER_EXE_NAME
        )
        return _matches_process_image(request.identity.platform, pid, executable, expected)

    def _complete_job(self, job_id: str) -> None:
        self._macos_approval_jobs.pop(job_id, None)
        self._macos_confirmation_jobs.pop(job_id, None)
        self._service_failures.pop(job_id, None)
        self._service_reasons.pop(job_id, None)
        self._jobs.complete(job_id)
        self._install_gates.pop(job_id, None)
        self._broker_stop_ledger.discard(job_id)

        self.release_transaction()

    def _restore_previous_runtime(self, job_id: str) -> bool:
        request = self._jobs.read_request(job_id)
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            marker = read_compatible_update_marker(layout)
            if marker is None or marker.phase == "confirmed":
                return False
            self._services.stop_helper()
            if not self._services.stop_frame_broker():
                return False
            restored = rollback_compatible_update(
                layout,
                transaction_id=request.job_id,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self._services.report_error(f"compatible update rollback failed: {exc}")
            return False
        if not restored:
            return False
        self._services.invalidate_availability_cache()
        if request.identity.platform == "macos" or (
            request.purpose is JobPurpose.REPAIR and not self._services.public_runtime_available()
        ):
            return True
        if not (self._services.activate_frame_broker() and self._services.start_helper()):
            self._services.report_error("Previous runtime files were restored, but its services did not start.")
        return True

    def confirmed_target_is_current(self, request: JobRequest, *, original_install: bool = False) -> bool:
        """Match a settled target, binding recovery to this job's exact published package."""
        target = request.target
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            if compatible_update_pending(layout) or read_install_pending_marker(layout) is not None:
                return False
            package_id = read_current_pointer(layout).package_id
            origin = read_runtime_origin(layout, package_id)
            if target is not None:
                if not installed_runtime_matches_target(layout, origin, target):
                    return False
                if not original_install:
                    return True
            prepared = self._jobs.read_prepared(request.job_id)
            source = (
                RuntimeOriginSource.LOCAL_ZIP if request.source is JobSource.LOCAL else RuntimeOriginSource.ONLINE_ZIP
            )
            return (
                package_id == prepared.package_id
                and prepared.staging_path == layout.staging_path(request.job_id)
                and _matches_installed_identity(request, prepared.identity, origin)
                and prepared.source is request.source
                and (
                    origin.source,
                    origin.zip_sha256,
                    origin.artifact_id,
                    origin.artifact_url,
                    origin.manifest_source_key,
                    origin.runtime_revision,
                )
                == (
                    source,
                    prepared.zip_sha256,
                    prepared.artifact_id,
                    prepared.artifact_url,
                    prepared.manifest_source_key,
                    prepared.runtime_revision,
                )
            )
        except (OSError, ValueError, PackageError):
            return False

    def recover_pending_update(self) -> str | None:
        """Recover a pending transaction and identify an already confirmed job."""

        if not self.claim_transaction(None):
            raise JobBusyError("Another coordinator owns runtime recovery")
        try:
            self._jobs.assert_no_running_jobs()
            layout = public_runtime_layout(self._identity.platform, self._identity.arch)
            marker = read_compatible_update_marker(layout)
            if marker is not None and marker.phase != "confirmed":
                if self._services.has_active_web_sessions():
                    raise JobBusyError("Active Web sessions prevent runtime recovery")
                # Startup warmup must not pin an unconfirmed candidate before disk recovery.
                self._services.stop_helper()
                if self._services.runtime_package_in_use():
                    raise JobBusyError("Another runtime user prevents recovery")
            outcome = recover_pending_compatible_update(layout)
            if outcome.value == "rolled_back":
                self._services.invalidate_availability_cache()
            if outcome.value == "confirmed" and marker is not None and marker.phase == "confirmed":
                return marker.transaction_id
            return None
        finally:
            self.release_transaction()

    def reconcile_worker_exit(self, job_id: str) -> None:
        """Restore the temporarily stopped frame broker when the install never committed."""

        snapshot = self._jobs.snapshot(job_id)
        if snapshot.worker_alive:
            return
        interrupted = snapshot.error_code in (ErrorCode.WORKER, ErrorCode.INSTALL)
        if not interrupted and job_id not in self._broker_stop_ledger:
            if snapshot.status not in (TaskStatus.ERROR, TaskStatus.PAUSED) or self.has_unconfirmed_start(job_id):
                return
            if self._owner_job == job_id:
                self.release_transaction()
            return
        if not self.claim_transaction(job_id):
            return
        try:
            if interrupted:
                self._recover_interrupted_worker(job_id)
            self._restore_precommit_broker(job_id, committed=snapshot.commit_started)
        finally:
            if snapshot.status in (TaskStatus.PAUSED, TaskStatus.ERROR) and not self.has_unconfirmed_start(job_id):
                self.release_transaction()

    def _recover_interrupted_worker(self, job_id: str) -> None:
        request = self._jobs.read_request(job_id)
        if not request.requires_start_confirmation:
            return
        layout = public_runtime_layout(request.identity.platform, request.identity.arch)
        try:
            marker = read_compatible_update_marker(layout)
            if marker is None or marker.transaction_id != job_id or marker.phase == "confirmed":
                return
            restored = self._restore_previous_runtime(job_id)
            if restored:
                self._record_restored_job(job_id, restored)
            else:
                self._services.report_error("Interrupted runtime installation still needs recovery.")
        except (OSError, ValueError, RuntimeError) as exc:
            self._services.report_error(f"Interrupted runtime installation recovery failed: {exc}")

    def abandon_job(self, job_id: str) -> None:
        """Restore pre-commit services and discard all install state for one job."""

        if not self.claim_transaction(job_id):
            raise JobBusyError("Another coordinator owns the runtime installation")
        if self.has_unconfirmed_start(job_id):
            self._close_confirmation()
            self._services.stop_helper()
            if not self._record_start_failure(job_id, self._jobs.read_request(job_id)):
                raise DownloaderError(
                    "Runtime installation could not be cancelled; rollback still needs recovery.",
                    reason="transaction_conflict",
                )
            self._macos_approval_jobs.pop(job_id, None)
            self._macos_confirmation_jobs.pop(job_id, None)
        try:
            snapshot = self._jobs.snapshot(job_id)
        except JobNotFoundError:
            snapshot = None
        self._restore_precommit_broker(job_id, committed=snapshot is not None and snapshot.commit_started)
        self._install_gates.pop(job_id, None)
        self.clear_service_failure(job_id)
        self.release_transaction()

    def _restore_precommit_broker(self, job_id: str, *, committed: bool) -> None:
        if job_id in self._broker_stop_ledger and not committed:
            if self._jobs.read_request(job_id).snapshots_macos_service:
                self._services.restore_frame_broker(job_id)
            else:
                self._services.activate_frame_broker()
        self._broker_stop_ledger.discard(job_id)

    def _record_gate(self, job_id: str, gate: InstallGate) -> InstallGate:
        self._install_gates[job_id] = gate
        return gate


__all__ = ["InstallOrchestrator"]
