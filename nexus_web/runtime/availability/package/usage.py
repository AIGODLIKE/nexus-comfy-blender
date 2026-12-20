"""Runtime package usage leases held by helper lifecycles.

The install lock alone cannot prove that an old package is unused, so every
HelperLifecycle holds one small usage file lease per running helper while it
owns that helper.  Installers probe every lease under the public store and
only proceed when none are alive; stale lease files from crashed processes are
released by the OS and cleaned up by the install transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ....cef.helper_state import HELPER_STATE_FILE, read_helper_state_file
from ....cef.process_control import state_process_is_alive
from ....identity.paths import runtime_data_root
from .file_lock import SystemFileLock
from .file_operations import filesystem_path
from .install_model import PublicRuntimeInstallError
from .public_runtime import (
    IGNORABLE_VERSION_METADATA_FILES,
    PublicRuntimePackageLayout,
    read_current_pointer,
    validate_runtime_install_id,
)
from .usage_probe import LEASE_LOCK_SUFFIX, held_usage_lease, legacy_records_in_use

USAGE_DIR_NAME: Final = "usage"


class UsagePackageConflictError(RuntimeError):
    """The current runtime package changed before the usage lease was taken."""


@dataclass(slots=True)
class RuntimePackageUsageLease:
    """One package occupancy lease held by a helper or maintenance lifecycle."""

    package_id: str
    lease_token: str
    _lock: SystemFileLock

    @property
    def held(self) -> bool:
        """Return whether the underlying file lock is still held."""

        return self._lock.held

    def release(self) -> None:
        """Release the usage lease if held."""

        self._lock.release()


def acquire_runtime_package_usage(
    *,
    layout: PublicRuntimePackageLayout,
    package_root: Path,
    lease_token: str,
    blender_pid: int,
    process_token: str | None,
    runtime_id: str,
) -> RuntimePackageUsageLease | None:
    """Take the usage lease for the current package.

    Returns ``None`` while an installer holds the public install lock (a
    retryable "install in progress" state).  Raises
    ``UsagePackageConflictError`` when the current pointer no longer names the
    package the caller probed.
    """

    install_lock = SystemFileLock(layout.lock_path, write_diagnostics=False)
    if not install_lock.acquire(blocking=False):
        return None
    try:
        return acquire_runtime_package_usage_locked(
            layout=layout,
            package_root=package_root,
            lease_token=lease_token,
            owner_pid=blender_pid,
            process_token=process_token,
            runtime_id=runtime_id,
        )
    finally:
        install_lock.release()


def acquire_runtime_package_usage_locked(
    *,
    layout: PublicRuntimePackageLayout,
    package_root: Path,
    lease_token: str,
    owner_pid: int,
    process_token: str | None,
    runtime_id: str,
) -> RuntimePackageUsageLease:
    """Take an occupancy lease while the caller already holds the install lock."""
    try:
        pointer = read_current_pointer(layout)
    except (OSError, ValueError) as exc:
        raise UsagePackageConflictError(f"current runtime package pointer is unreadable: {exc}") from exc
    current_root = layout.package_root(pointer.package_id)
    if current_root.resolve(strict=False) != filesystem_path(package_root.expanduser()).resolve(strict=False):
        raise UsagePackageConflictError("current runtime package changed before the helper start")
    lock = SystemFileLock(
        _lease_lock_path(layout, pointer.package_id, lease_token),
        diagnostics={"pid": owner_pid, "process_token": process_token, "runtime_id": runtime_id, "schema_version": 1},
    )
    lock.acquire()
    return RuntimePackageUsageLease(package_id=pointer.package_id, lease_token=lease_token, _lock=lock)


def runtime_package_in_use(layout: PublicRuntimePackageLayout) -> bool:
    """Return whether any live usage lease exists for any package in the store."""

    return held_usage_lease(layout.root / USAGE_DIR_NAME, IGNORABLE_VERSION_METADATA_FILES, _lease_lock_held)


def legacy_helper_state_in_use() -> bool:
    """A live or unverifiable pre-lease helper must keep its runtime files."""
    return legacy_records_in_use(runtime_data_root(), HELPER_STATE_FILE, _legacy_state_file_in_use)


def require_legacy_helpers_idle() -> None:
    if legacy_helper_state_in_use():
        raise PublicRuntimeInstallError("The runtime is in use; installation must wait.", reason="in_use")


def _legacy_state_file_in_use(state_path: Path) -> bool:
    state = read_helper_state_file(state_path)
    if state is None or not 0 < state.helper_pid <= 0x7FFFFFFF or state.process_token == "" or not state.executable:
        return True
    return state_process_is_alive(state, assume_alive_if_unreadable=True)


def _lease_lock_path(layout: PublicRuntimePackageLayout, package_id: str, lease_token: str) -> Path:
    return layout.root / USAGE_DIR_NAME / package_id / f"{validate_runtime_install_id(lease_token)}{LEASE_LOCK_SUFFIX}"


def _lease_lock_held(path: Path) -> bool:
    lock = SystemFileLock(path, write_diagnostics=False)
    try:
        acquired = lock.acquire(blocking=False)
    except OSError:
        return True
    if not acquired:
        return True
    lock.release()
    return False


__all__ = [
    "USAGE_DIR_NAME",
    "RuntimePackageUsageLease",
    "UsagePackageConflictError",
    "acquire_runtime_package_usage",
    "legacy_helper_state_in_use",
    "runtime_package_in_use",
]
