"""Single-version cleanup primitives for the public runtime package store."""

from __future__ import annotations

import shutil
from contextlib import nullcontext
from pathlib import Path

from ....identity.runtime import PACKAGE_ID_PREFIX
from .cleanup_snapshot import member_kind, retire_cleanup_snapshots, write_cleanup_snapshot
from .file_lock import SystemFileLock
from .file_operations import fsync_directory
from .install_model import PublicRuntimeInstallError
from .inventory import assert_owned_runtime_version, inspect_runtime_versions, is_finder_view_file
from .public_runtime import (
    PublicRuntimePackageLayout,
    read_current_pointer,
    validate_runtime_install_tree_path,
)
from .usage import require_legacy_helpers_idle


def remove_inactive_runtime_versions_before_install(layout: PublicRuntimePackageLayout) -> None:
    """Reject unknown contents even when current is missing or damaged."""

    inspect_runtime_versions(layout).require_clear()
    try:
        _validated_active_runtime_package_id(layout)
    except PublicRuntimeInstallError:
        return
    remove_inactive_runtime_versions(layout=layout, lock_already_held=True, require_legacy_idle=True)


def remove_inactive_runtime_versions(
    *,
    layout: PublicRuntimePackageLayout,
    lock_already_held: bool = False,
    require_legacy_idle: bool = False,
) -> tuple[str, ...]:
    """Remove every published version except the package selected by current.json."""

    install_lock = nullcontext() if lock_already_held else SystemFileLock(layout.lock_path)
    with install_lock:
        retire_cleanup_snapshots(layout)
        active_package_id = _validated_active_runtime_package_id(layout)
        inactive_dirs, metadata_files = _validated_inactive_runtime_entries(layout, active_package_id)
        _remove_runtime_version_metadata(metadata_files)
        for inactive in inactive_dirs:
            members = assert_owned_runtime_version(layout, inactive)
            write_cleanup_snapshot(layout, inactive, members)
        removed = _remove_runtime_version_directories(inactive_dirs, require_legacy_idle=require_legacy_idle)
        retire_cleanup_snapshots(layout)
        _assert_single_runtime_version(layout, active_package_id)
        return removed


def remove_owned_runtime_version(layout: PublicRuntimePackageLayout, path: Path) -> None:
    members = assert_owned_runtime_version(layout, path)
    write_cleanup_snapshot(layout, path, members)
    shutil.rmtree(path)
    fsync_directory(path.parent)
    retire_cleanup_snapshots(layout)


def _validated_active_runtime_package_id(layout: PublicRuntimePackageLayout) -> str:
    try:
        pointer = read_current_pointer(layout)
    except (OSError, ValueError) as exc:
        raise PublicRuntimeInstallError(
            f"Cannot clean inactive runtime versions without a valid current.json: {exc}"
        ) from exc

    active_package_id = pointer.package_id
    expected_prefix = _runtime_package_prefix(layout)
    if not active_package_id.startswith(expected_prefix):
        raise PublicRuntimeInstallError(
            f"Current runtime package ID does not match {layout.platform_name}/{layout.arch}: {active_package_id}"
        )
    active_version_dir = layout.version_dir(active_package_id)
    active_package_root = layout.package_root(active_package_id)
    active_ready_path = layout.ready_path(active_package_id)
    try:
        validate_runtime_install_tree_path(active_version_dir, root=layout.root)
        validate_runtime_install_tree_path(active_package_root, root=layout.root)
        validate_runtime_install_tree_path(active_ready_path, root=layout.root)
    except ValueError as exc:
        raise PublicRuntimeInstallError(f"Current runtime package path is unsafe: {exc}") from exc
    if active_version_dir.is_symlink() or not active_version_dir.is_dir():
        raise PublicRuntimeInstallError(f"Current runtime package directory is missing or unsafe: {active_version_dir}")
    if active_package_root.is_symlink() or not active_package_root.is_dir():
        raise PublicRuntimeInstallError(f"Current runtime package root is missing or unsafe: {active_package_root}")
    if active_ready_path.is_symlink() or not active_ready_path.is_file():
        raise PublicRuntimeInstallError(f"Current runtime package is not ready: {active_ready_path}")
    if layout.versions_dir.is_symlink() or not layout.versions_dir.is_dir():
        raise PublicRuntimeInstallError(f"Runtime versions directory is missing or unsafe: {layout.versions_dir}")
    return active_package_id


def _validated_inactive_runtime_entries(
    layout: PublicRuntimePackageLayout,
    active_package_id: str,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    inventory = inspect_runtime_versions(layout)
    inventory.require_clear()
    return tuple(path for path in inventory.managed if path.name != active_package_id), inventory.metadata


def _remove_runtime_version_metadata(metadata_files: tuple[Path, ...]) -> None:
    for metadata_file in metadata_files:
        try:
            metadata_file.unlink()
        except OSError as exc:
            raise PublicRuntimeInstallError(
                f"New runtime is active, but version metadata cleanup failed: {metadata_file}: {exc}"
            ) from exc


def _remove_runtime_version_directories(
    inactive_dirs: tuple[Path, ...], *, require_legacy_idle: bool
) -> tuple[str, ...]:
    removed: list[str] = []
    for inactive_dir in inactive_dirs:
        if require_legacy_idle:
            require_legacy_helpers_idle()
        try:
            shutil.rmtree(inactive_dir)
            fsync_directory(inactive_dir.parent)
        except OSError as exc:
            raise PublicRuntimeInstallError(
                f"New runtime is active, but inactive package cleanup failed: {inactive_dir}: {exc}",
                reason="cleanup",
                path=inactive_dir,
                remaining=len(inactive_dirs) - len(removed),
            ) from exc
        removed.append(inactive_dir.name)
    return tuple(removed)


def _assert_single_runtime_version(layout: PublicRuntimePackageLayout, active_package_id: str) -> None:
    remaining = tuple(
        sorted(
            path.name
            for path in layout.versions_dir.iterdir()
            if not is_finder_view_file(layout, path.name, member_kind(path))
        )
    )
    if remaining != (active_package_id,):
        raise PublicRuntimeInstallError(
            f"New runtime is active, but versions directory is not single-version: {remaining}"
        )


def _runtime_package_prefix(layout: PublicRuntimePackageLayout) -> str:
    return f"{PACKAGE_ID_PREFIX}{layout.platform_name}-{layout.arch}-"


__all__ = [
    "remove_inactive_runtime_versions",
    "remove_inactive_runtime_versions_before_install",
]
