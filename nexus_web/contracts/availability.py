"""Availability, helper, and runtime-package diagnostics contracts for Web."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from .session import WebSessionSummary

WebRuntimeDiagnosticSeverity = Literal["info", "warning"]


class WebRuntimeAvailabilityStatus(StrEnum):
    """Machine-readable Web availability states."""

    AVAILABLE = "available"
    WEB_RUNTIME_UNAVAILABLE = "web_runtime_unavailable"
    RUNTIME_PACKAGE_MISSING = "runtime_package_missing"
    # bridge is loaded but still wiring up Blender symbols async -- transient,
    # a later poll flips it to AVAILABLE or a failure state.
    NATIVE_BRIDGE_PREPARING = "native_bridge_preparing"
    NATIVE_BRIDGE_UNAVAILABLE = "native_bridge_unavailable"
    HELPER_UNAVAILABLE = "helper_unavailable"
    UNSUPPORTED_PLATFORM = "unsupported_platform"
    UNIMPLEMENTED = "unimplemented"


class WebRuntimeBlockerCode(StrEnum):
    """Specific blockers surfaced while the runtime remains unavailable."""

    WEB_RUNTIME_UNAVAILABLE = "web_runtime_unavailable"
    RUNTIME_PACKAGE_MISSING = "runtime_package_missing"
    RUNTIME_PACKAGE_INCOMPATIBLE = "runtime_package_incompatible"
    RUNTIME_PACKAGE_PLATFORM_MISMATCH = "runtime_package_platform_mismatch"
    RUNTIME_PACKAGE_CORRUPT = "runtime_package_corrupt"
    RUNTIME_PACKAGE_DOWNLOAD_REQUIRED = "runtime_package_download_required"
    RUNTIME_PACKAGE_UPGRADE_REQUIRED = "runtime_package_upgrade_required"
    RUNTIME_DATA_PATH_ERROR = "runtime_data_path_error"
    HELPER_START_FAILED = "helper_start_failed"
    HELPER_CRASHED = "helper_crashed"
    HELPER_RESTART_LIMITED = "helper_restart_limited"
    NATIVE_BRIDGE_MANIFEST_MISSING = "native_bridge_manifest_missing"
    NATIVE_BRIDGE_MANIFEST_INVALID = "native_bridge_manifest_invalid"
    NATIVE_BRIDGE_NOT_READY = "native_bridge_not_ready"
    NATIVE_BRIDGE_MISSING = "native_bridge_missing"
    NATIVE_BRIDGE_PATH_INVALID = "native_bridge_path_invalid"
    NATIVE_BRIDGE_LOAD_FAILED = "native_bridge_load_failed"
    NATIVE_BRIDGE_SYMBOL_MISSING = "native_bridge_symbol_missing"
    NATIVE_BRIDGE_ABI_MISMATCH = "native_bridge_abi_mismatch"
    NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH = "native_bridge_struct_size_mismatch"
    NATIVE_BRIDGE_INVALID_METADATA = "native_bridge_invalid_metadata"
    NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED = "native_bridge_gpu_backend_unsupported"
    NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING = "native_bridge_symbol_config_missing"
    NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED = "native_bridge_symbol_config_failed"
    HELPER_MISSING = "helper_missing"
    PLATFORM_UNSUPPORTED = "platform_unsupported"


@dataclass(frozen=True, slots=True)
class WebRuntimeBlocker:
    """A single user-visible reason Web cannot be enabled."""

    code: WebRuntimeBlockerCode
    message: str


@dataclass(frozen=True, slots=True)
class WebRuntimeDiagnostic:
    """A non-blocking diagnostic shown beside availability blockers."""

    code: str
    message: str
    severity: WebRuntimeDiagnosticSeverity


@dataclass(frozen=True, slots=True)
class WebRuntimeProgress:
    """A non-error operation that keeps Web temporarily unavailable."""

    code: str
    message: str


class WebRuntimePackageStatus(StrEnum):
    """Machine-readable state for the resolved Web Runtime package."""

    AVAILABLE = "available"
    MISSING = "missing"
    INCOMPATIBLE = "incompatible"
    PLATFORM_MISMATCH = "platform_mismatch"
    CORRUPT = "corrupt"
    DOWNLOAD_REQUIRED = "download_required"
    UPGRADE_REQUIRED = "upgrade_required"
    RUNTIME_DATA_PATH_ERROR = "runtime_data_path_error"


@dataclass(frozen=True, slots=True)
class WebRuntimePackageInfo:
    """Resolved local helper/runtime package diagnostics."""

    status: WebRuntimePackageStatus
    provider: str
    package_path: str | None
    helper_path: str | None
    helper_executable: str | None
    platform: str | None
    arch: str | None
    runtime_version: str | None
    web_protocol: int | None
    bridge_abi: int | None
    # "debug" or "runtime" -- which build this package is; plain str, diagnostics-only.
    build_kind: str | None
    data_root: str | None
    message: str


class WebHelperStatus(StrEnum):
    """Machine-readable helper process lifecycle state."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    EXITED = "exited"
    CRASHED = "crashed"
    START_FAILED = "start_failed"
    RESTART_LIMITED = "restart_limited"


# Terminal for the current helper lease; starting, running, and stopping remain live.
TERMINAL_HELPER_STATUSES: Final[frozenset[WebHelperStatus]] = frozenset(
    {
        WebHelperStatus.CRASHED,
        WebHelperStatus.EXITED,
        WebHelperStatus.START_FAILED,
        WebHelperStatus.RESTART_LIMITED,
        WebHelperStatus.STOPPED,
    }
)


@dataclass(frozen=True, slots=True)
class WebHelperProcessInfo:
    """Shared helper process diagnostics owned by WebRuntime."""

    status: WebHelperStatus
    pid: int | None
    executable: str | None
    working_dir: str | None
    data_root: str | None
    started_at_monotonic: float | None
    last_exit_code: int | None
    restart_count: int
    message: str


@dataclass(frozen=True, slots=True)
class WebRuntimeInfo:
    """Process-wide WebRuntime identity and platform diagnostics."""

    runtime_id: str
    process_id: int
    platform: str
    arch: str
    platform_supported: bool
    created_at_monotonic: float
    process_token: str | None = None
    helper_pool_status: str | None = None


@dataclass(frozen=True, slots=True)
class WebRuntimeAvailability:
    """Result of checking the optional Web runtime."""

    available: bool
    status: WebRuntimeAvailabilityStatus
    reason: str
    blockers: tuple[WebRuntimeBlocker, ...] = ()
    runtime: WebRuntimeInfo | None = None
    runtime_package: WebRuntimePackageInfo | None = None
    helper: WebHelperProcessInfo | None = None
    sessions: WebSessionSummary | None = None
    diagnostics: tuple[WebRuntimeDiagnostic, ...] = ()
    progress: tuple[WebRuntimeProgress, ...] = ()
