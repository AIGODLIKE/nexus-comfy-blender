"""Small public and internal contracts shared by downloader orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, Protocol

from .job_runtime import (
    DownloaderOnlineState,
    DownloaderPanelFrame,
    DownloaderTrigger,
    JobSnapshot,
)
from .model import ErrorCode, JobSource, RuntimeArtifactTarget, TaskStatus, WorkStage


class DownloaderError(RuntimeError):
    """Base error for main-process downloader orchestration failures."""

    def __init__(self, message: str, *, reason: str | None = None, location: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.location = location


class JobBusyError(DownloaderError):
    """Another job is active, locked, or unfinished and blocks a new task."""


class JobNotFoundError(DownloaderError):
    """The referenced job directory does not exist."""


class WorkerLaunchError(DownloaderError):
    """The downloader worker subprocess could not be started."""


class RuntimeServiceGateway(Protocol):
    """Thin adapter for runtime gateway operations used around installs."""

    def has_active_web_sessions(self) -> bool: ...

    def public_runtime_available(self) -> bool: ...

    def runtime_package_in_use(self) -> bool: ...

    def stop_helper(self) -> None: ...

    def stop_frame_broker(self) -> bool: ...

    def activate_frame_broker(self) -> bool: ...

    def invalidate_availability_cache(self) -> None: ...

    def start_helper(self) -> bool: ...

    def macos_execution_denied(self, app: Path) -> bool: ...

    def poll_update_confirmation(self, job_id: str, pid: int) -> bool: ...

    def close_update_confirmation(self) -> None: ...

    def helper_process_identity(self) -> tuple[int | None, str | None]: ...

    def snapshot_frame_broker(self, transaction_id: str) -> None: ...

    def restore_frame_broker(self, transaction_id: str) -> None: ...

    def runtime_package_blocker_codes(self) -> tuple[str, ...]: ...

    def has_active_plugin_bindings(self) -> bool: ...

    def preferred_panel_trigger(self) -> DownloaderTrigger | None: ...

    def ensure_panel_interaction(self, window_pointer: int) -> bool: ...

    def online_state(self) -> DownloaderOnlineState: ...

    def manifest_url(self) -> str | None: ...

    def provider_generation(self) -> tuple[str, int]: ...

    def report_error(self, message: str) -> None: ...

    def panel_frame(self, window_pointer: int, area_pointer: int) -> DownloaderPanelFrame | None: ...

    def panel_uses_chinese(self) -> bool: ...

    def measure_panel_text(self, text: str, size: int) -> float: ...


class InstallGate(StrEnum):
    """Outcome of one install-authorization decision."""

    ALLOWED = "allowed"
    WAITING_FOR_SESSIONS = "waiting_for_sessions"
    WAITING_FOR_USAGE = "waiting_for_usage"
    WORKER_NOT_READY = "worker_not_ready"


class RetryStage(StrEnum):
    """Safely retryable stage preserved across a main-process startup failure."""

    DOWNLOAD = "download"
    LOCAL = "local"
    UPDATE = "update"
    START_JOB = "start_job"
    RETRY_JOB = "retry_job"


@dataclass(frozen=True, slots=True)
class StartupFailure:
    """Actionable startup failure shown on prompt, update, or active-job views."""

    code: ErrorCode
    message: str
    reason: str | None
    location: str | None
    source: JobSource | None
    retry_stage: RetryStage
    local_zip_path: Path | None = None
    job_id: str | None = None
    offline_recovery: bool = False
    update_target: RuntimeArtifactTarget | None = None


RUNTIME_PACKAGE_REPAIR_BLOCKER_CODES: Final = frozenset(
    f"runtime_package_{suffix}"
    for suffix in ("missing", "incompatible", "platform_mismatch", "corrupt", "download_required", "upgrade_required")
)


def empty_snapshot(job_id: str, *, status: TaskStatus, worker_alive: bool, exit_code: int | None) -> JobSnapshot:
    """Return a no-progress snapshot for prompt or done views."""

    return JobSnapshot(
        job_id=job_id,
        status=status,
        stage=WorkStage.NONE,
        source=None,
        downloaded_bytes=0,
        total_bytes=None,
        speed_bytes_per_second=0.0,
        error_code=None,
        error_message=None,
        commit_started=False,
        prepared_dir=None,
        worker_alive=worker_alive,
        last_worker_exit_code=exit_code,
    )


__all__ = [
    "DownloaderError",
    "InstallGate",
    "JobBusyError",
    "JobNotFoundError",
    "RUNTIME_PACKAGE_REPAIR_BLOCKER_CODES",
    "RetryStage",
    "RuntimeServiceGateway",
    "StartupFailure",
    "WorkerLaunchError",
    "empty_snapshot",
]
