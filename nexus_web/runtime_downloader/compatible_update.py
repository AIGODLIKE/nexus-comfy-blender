"""Two-stage compatible runtime update with durable startup rollback."""

from __future__ import annotations

import json
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from typing import Final, cast

from ..runtime.availability.package.cleanup_snapshot import cleanup_snapshot_count, retire_cleanup_snapshots
from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import (
    fsync_directory,
    fsync_tree,
    remove_empty_dir,
    remove_tree,
    rename_path,
    write_bytes_atomic,
)
from ..runtime.availability.package.install import (
    PublicRuntimeInstallHooks,
    native_layout_for_public_runtime,
    publish_prepared_runtime_package,
    remove_runtime_staging_path,
    validate_staged_public_runtime_package,
)
from ..runtime.availability.package.install_model import (
    UPDATE_PENDING_FILENAME,
    CompatibleUpdateMarker,
    InstallPendingMarker,
    PublicRuntimeInstallError,
    RepairPointerSnapshot,
    WindowsRepairPointer,
    read_install_pending_marker,
    read_repair_pointer_snapshot,
    remove_install_pending_marker,
    validate_runtime_install_location,
    write_install_pending_marker,
)
from ..runtime.availability.package.inventory import inspect_runtime_versions, validate_rollback_contents
from ..runtime.availability.package.origin import (
    RuntimeOriginError,
    read_runtime_origin,
)
from ..runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    read_current_pointer,
    validate_runtime_install_tree_path,
    validate_runtime_package_id,
    write_current_pointer,
)
from ..runtime.availability.package.usage import runtime_package_in_use
from ..runtime.availability.package.versions import remove_inactive_runtime_versions, remove_owned_runtime_version
from .model import RuntimeArtifactTarget, write_json_text_atomic
from .selection import installed_runtime_matches_target, runtime_origin_matches_target

_ROLLBACK_DIRNAME: Final = "rollback"
_SCHEMA_VERSION: Final = 1


class ConfirmedUpdateCleanupError(PublicRuntimeInstallError):
    """The switch is durably confirmed; only cleanup may be retried."""


class CompatibleUpdateRecovery(StrEnum):
    """Outcome of one pending compatible-update recovery attempt."""

    NONE = "none"
    ROLLED_BACK = "rolled_back"
    CONFIRMED = "confirmed"


def compatible_update_pending(layout: PublicRuntimePackageLayout) -> bool:
    return _marker_path(layout).is_file()


def commit_compatible_update(
    *,
    layout: PublicRuntimePackageLayout,
    staging_path: Path,
    transaction_id: str,
    package_id: str,
    install_id: str,
    hooks: PublicRuntimeInstallHooks,
    allow_missing_current: bool = False,
) -> None:
    """Switch files under the already-held install lock, retaining the old package."""

    transaction_id = validate_runtime_package_id(transaction_id)
    package_id = validate_runtime_package_id(package_id)
    validate_runtime_install_location(layout, package_id)
    inspect_runtime_versions(layout).require_clear()
    if layout.platform_name == "windows" and (
        install_id != transaction_id or staging_path != layout.staging_path(transaction_id)
    ):
        raise PublicRuntimeInstallError("Windows update staging does not belong to this transaction")
    if compatible_update_pending(layout):
        raise PublicRuntimeInstallError("another compatible runtime update awaits startup confirmation")
    destination = layout.version_dir(package_id)
    if destination.exists() or destination.is_symlink():
        raise PublicRuntimeInstallError(f"Candidate runtime directory already exists: {destination}")
    _validate_staged_candidate(layout, staging_path, hooks)
    fsync_tree(staging_path)
    marker = _prepare_rollback(layout, transaction_id, package_id, allow_missing_current)
    _write_marker(layout, marker)
    if layout.platform_name == "windows":
        # Recovery now owns this directory even if the worker stops immediately after mkdir.
        rollback_transaction_path(layout, transaction_id).mkdir(parents=True, exist_ok=True)
    write_install_pending_marker(
        layout,
        InstallPendingMarker(
            transaction_id=transaction_id,
            previous_package_id=marker.old_package_id,
            new_package_id=package_id,
            phase="publishing",
        ),
    )
    if hooks.on_commit_started is not None:
        hooks.on_commit_started()
    try:
        _stash_old_version(layout, marker)
        marker = replace(marker, phase="old_stashed")
        _write_marker(layout, marker)
        publish_prepared_runtime_package(
            layout=layout,
            staging_path=staging_path,
            install_id=install_id,
            package_id=package_id,
            prepare_published_package=hooks.prepare_published_package,
            prepare_version_metadata=hooks.prepare_version_metadata,
            remove_unpublished_on_failure=False,
        )
        write_current_pointer(layout, package_id)
        _write_marker(layout, replace(marker, phase="switched"))
        remove_install_pending_marker(layout)
    except (OSError, ValueError, PublicRuntimeInstallError) as install_error:
        try:
            _rollback_locked(layout, read_compatible_update_marker(layout))
        except (OSError, ValueError, PublicRuntimeInstallError) as rollback_error:
            install_error.add_note(f"compatible update rollback failed: {rollback_error}")
        raise


def _stash_old_version(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker) -> None:
    if marker.old_package_id is None:
        return
    old_version = layout.version_dir(marker.old_package_id)
    rollback_version = _rollback_version_path(layout, marker.transaction_id, marker.old_package_id)
    rename_path(old_version, rollback_version)
    fsync_directory(old_version.parent)
    fsync_directory(rollback_version.parent)


def _validate_staged_candidate(
    layout: PublicRuntimePackageLayout, staging_path: Path, hooks: PublicRuntimeInstallHooks
) -> None:
    validate_runtime_install_tree_path(staging_path, root=layout.root)
    if hooks.validate_staged_package is not None and not hooks.validate_staged_package(
        staging_path / layout.package_leaf_name
    ):
        raise PublicRuntimeInstallError("staged runtime package validation failed")


def _old_package_for_rollback(layout: PublicRuntimePackageLayout, allow_missing_current: bool) -> str | None:
    try:
        old_package_id = read_current_pointer(layout).package_id
    except (OSError, ValueError):
        if not allow_missing_current:
            raise
        old_package_id = None
    if old_package_id is not None:
        old_version = layout.version_dir(old_package_id)
        if old_version.is_symlink():
            raise PublicRuntimeInstallError("current runtime package is unsafe for rollback")
        if not old_version.is_dir():
            if allow_missing_current and not old_version.exists():
                return None
            raise PublicRuntimeInstallError("current runtime package is unavailable for rollback")
    return old_package_id


def _prepare_rollback(
    layout: PublicRuntimePackageLayout, transaction_id: str, package_id: str, allow_missing_current: bool
) -> CompatibleUpdateMarker:
    old_package_id = _old_package_for_rollback(layout, allow_missing_current)
    if old_package_id == package_id:
        raise PublicRuntimeInstallError("compatible update package_id must differ from the current package")
    transaction_root = rollback_transaction_path(layout, transaction_id)
    windows_pointer = None
    if layout.platform_name == "windows":
        if allow_missing_current:
            pointer = validate_runtime_install_tree_path(layout.current_pointer_path, root=layout.root)
            windows_pointer = WindowsRepairPointer.capture(pointer)
        # An earlier worker may have left this job's empty directory before journaling.
        validate_rollback_contents(layout, transaction_root, old_package_id=None)
    else:
        if old_package_id is not None and _rollback_version_path(layout, transaction_id, old_package_id).exists():
            raise PublicRuntimeInstallError("compatible update rollback directory already exists")
        if transaction_root.exists() and not allow_missing_current:
            raise PublicRuntimeInstallError("compatible update rollback directory already exists")
        transaction_root.mkdir(parents=True, exist_ok=True)
        fsync_directory(transaction_root.parent)
        if allow_missing_current:
            _snapshot_repair_pointer(layout, transaction_root)
    return CompatibleUpdateMarker(transaction_id, old_package_id, package_id, "prepared", windows_pointer)


def confirm_compatible_update(
    layout: PublicRuntimePackageLayout,
    *,
    transaction_id: str,
    expected_target: RuntimeArtifactTarget | None = None,
    cleanup_only: bool = False,
) -> bool:
    """Finish a verified switch, or resume cleanup of an already confirmed one."""

    lock = SystemFileLock(layout.lock_path)
    with lock:
        marker = read_compatible_update_marker(layout)
        if marker is None:
            return False
        if cleanup_only and marker.phase != "confirmed":
            raise PublicRuntimeInstallError("cleanup requires an already confirmed update")
        if marker.phase not in {"switched", "confirmed"}:
            raise PublicRuntimeInstallError("compatible update confirmation does not match the pending switch")
        if read_current_pointer(layout).package_id != marker.new_package_id:
            raise PublicRuntimeInstallError("compatible update confirmation found a different current package")
        target_matches = _current_target_matches(layout, marker, expected_target=expected_target)
        if marker.transaction_id != transaction_id and not target_matches:
            raise PublicRuntimeInstallError("compatible update confirmation does not match the pending switch")
        if expected_target is not None and not target_matches:
            raise PublicRuntimeInstallError("compatible update confirmation origin does not match the target artifact")
        _confirm_locked(layout, marker)
        return True


def compatible_update_confirmation_committed(
    layout: PublicRuntimePackageLayout,
    *,
    transaction_id: str,
    expected_target: RuntimeArtifactTarget | None = None,
) -> bool:
    """Return whether this job's installed target is confirmed but cleanup remains."""

    lock = SystemFileLock(layout.lock_path)
    with lock:
        marker = read_compatible_update_marker(layout)
        if (
            marker is None
            or marker.phase != "confirmed"
            or read_current_pointer(layout).package_id != marker.new_package_id
        ):
            return False
        target_matches = _current_target_matches(layout, marker, expected_target=expected_target)
        if expected_target is not None and not target_matches:
            return False
        return marker.transaction_id == transaction_id or target_matches


def rollback_compatible_update(layout: PublicRuntimePackageLayout, *, transaction_id: str) -> bool:
    """Restore the verified old package after a failed new-service start."""

    lock = SystemFileLock(layout.lock_path)
    with lock:
        marker = read_compatible_update_marker(layout)
        if marker is None:
            return False
        if marker.transaction_id != transaction_id:
            raise PublicRuntimeInstallError("compatible update rollback transaction does not match")
        if marker.phase == "confirmed":
            raise PublicRuntimeInstallError("a confirmed compatible update cannot be rolled back")
        if runtime_package_in_use(layout):
            raise PublicRuntimeInstallError("the switched runtime is still in use and cannot be rolled back")
        _rollback_locked(layout, marker)
        return True


def recover_pending_compatible_update(layout: PublicRuntimePackageLayout) -> CompatibleUpdateRecovery:
    """Resolve a crash-left marker before another downloader task is resumed."""

    lock = SystemFileLock(layout.lock_path)
    with lock:
        marker = read_compatible_update_marker(layout)
        if marker is None:
            return CompatibleUpdateRecovery.NONE
        if marker.phase == "confirmed":
            if read_current_pointer(layout).package_id != marker.new_package_id:
                raise PublicRuntimeInstallError("confirmed update does not match current.json")
            _confirm_locked(layout, marker)
            return CompatibleUpdateRecovery.CONFIRMED
        if marker.phase == "switched" and runtime_package_in_use(layout):
            raise PublicRuntimeInstallError("Runtime is in use but still awaits explicit startup confirmation")
        _rollback_locked(layout, marker)
        return CompatibleUpdateRecovery.ROLLED_BACK


def read_compatible_update_marker(layout: PublicRuntimePackageLayout) -> CompatibleUpdateMarker | None:
    path = _marker_path(layout)
    if not path.is_file():
        return None
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_strict_pairs)
    except (OSError, json.JSONDecodeError) as exc:
        raise PublicRuntimeInstallError(f"compatible update marker cannot be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise PublicRuntimeInstallError("compatible update marker must be an object")
    payload = cast(dict[str, object], raw)
    return CompatibleUpdateMarker.from_payload(payload, layout.platform_name)


def _rollback_locked(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker | None) -> None:
    if marker is None:
        return
    if marker.phase == "confirmed":
        raise PublicRuntimeInstallError("a confirmed compatible update cannot be rolled back")
    _assert_matching_install_marker(layout, marker)
    transaction_root = rollback_transaction_path(layout, marker.transaction_id)
    snapshot = _rollback_pointer_snapshot(layout, marker, transaction_root)
    if marker.phase == "rolled_back":
        _cleanup_rolled_back_update(layout, marker)
        return
    if marker.old_package_id is not None and snapshot is None:
        _assert_original_package(layout, marker.transaction_id, marker.old_package_id)
    if _restore_prepared_windows_update(layout, marker, transaction_root):
        return
    _write_marker(layout, replace(marker, phase="rolling_back"))
    if runtime_package_in_use(layout):
        raise PublicRuntimeInstallError("the runtime is in use and recovery cannot replace it")
    if marker.old_package_id is not None:
        saved = _rollback_version_path(layout, marker.transaction_id, marker.old_package_id)
        _restore_old_version(layout.version_dir(marker.old_package_id), saved)
    if snapshot is not None:
        _restore_repair_pointer(layout, snapshot)
    elif marker.old_package_id is not None:
        write_current_pointer(layout, marker.old_package_id)
    if layout.platform_name == "macos":
        from ..runtime.helper.frame_broker_service import restore_frame_broker_service, restore_macos_bridge_files

        restore_macos_bridge_files(transaction_root)
        restore_frame_broker_service(transaction_root)
    restored = replace(marker, phase="rolled_back")
    _write_marker(layout, restored)
    _cleanup_rolled_back_update(layout, restored)


def _assert_matching_install_marker(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker) -> None:
    pending = read_install_pending_marker(layout)
    if pending is not None and (
        pending.transaction_id != marker.transaction_id
        or pending.new_package_id != marker.new_package_id
        or pending.previous_package_id != marker.old_package_id
    ):
        raise PublicRuntimeInstallError("Ordinary and startup recovery markers describe different transactions")


def _only_rollback_metadata_remains(
    layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker, current: str | None
) -> bool:
    if marker.phase != "rolled_back":
        return False
    if marker.old_package_id is not None and current in {None, marker.new_package_id}:
        return False
    # Candidate removal precedes snapshot removal. Cleanup can resume even after the snapshot is gone.
    paths = (layout.version_dir(marker.new_package_id), layout.staging_path(marker.transaction_id))
    return not any(path.exists() or path.is_symlink() for path in paths)


def _rollback_pointer_snapshot(
    layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker, root: Path
) -> RepairPointerSnapshot | WindowsRepairPointer | None:
    if layout.platform_name == "windows":
        stashed = None if marker.phase == "rolled_back" else marker.old_package_id
        validate_rollback_contents(layout, root, old_package_id=stashed)
    path = validate_runtime_install_tree_path(layout.current_pointer_path, root=layout.root)
    try:
        current = read_current_pointer(layout).package_id
    except (FileNotFoundError, ValueError):
        current = None
    if _only_rollback_metadata_remains(layout, marker, current):
        return None
    snapshot = marker.windows_pointer or read_repair_pointer_snapshot(
        root, platform_name=layout.platform_name, old_package_id=marker.old_package_id
    )
    if marker.phase in {"old_stashed", "switched", "rolling_back"} and current == marker.new_package_id:
        return snapshot
    original_matches = snapshot.matches(path) if snapshot is not None else current == marker.old_package_id
    if original_matches:
        return snapshot
    raise PublicRuntimeInstallError("Recovery found a third current runtime; no files were changed")


def _assert_original_package(layout: PublicRuntimePackageLayout, transaction_id: str, package_id: str) -> None:
    old = layout.version_dir(package_id)
    saved = _rollback_version_path(layout, transaction_id, package_id)
    if old.exists() and saved.exists():
        raise PublicRuntimeInstallError("Old runtime exists both in versions and rollback storage")
    candidate = saved if saved.is_dir() else old
    if not validate_staged_public_runtime_package(
        native_layout=native_layout_for_public_runtime(layout.platform_name, layout.arch),
        package_root=candidate / layout.package_leaf_name,
    ):
        raise PublicRuntimeInstallError(
            "The original runtime cannot be verified for rollback", reason="transaction_conflict", path=candidate
        )


def _restore_prepared_windows_update(
    layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker, root: Path
) -> bool:
    # The pointer has not switched, but the old directory may already have moved.
    if layout.platform_name != "windows" or marker.phase != "prepared":
        return False
    if marker.old_package_id is None:
        _clear_rollback_records(layout, marker)
        return True
    saved = root / marker.old_package_id
    if saved.exists():
        if runtime_package_in_use(layout):
            raise PublicRuntimeInstallError("the runtime is in use and recovery cannot replace it")
        _restore_old_version(layout.version_dir(marker.old_package_id), saved)
    _clear_rollback_records(layout, marker)
    return True


def _cleanup_rolled_back_update(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker) -> None:
    new_version = layout.version_dir(marker.new_package_id)
    if new_version.exists() or new_version.is_symlink():
        remove_owned_runtime_version(layout, new_version)
    remove_runtime_staging_path(layout, layout.staging_path(marker.transaction_id))
    _clear_rollback_records(layout, marker)


def _clear_rollback_records(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker) -> None:
    _remove_rollback_transaction(layout, marker.transaction_id)
    remove_install_pending_marker(layout)
    _remove_marker(layout)


def _restore_old_version(old_version: Path, rollback_version: Path) -> None:
    if rollback_version.is_dir() and not rollback_version.is_symlink():
        if old_version.exists() or old_version.is_symlink():
            raise PublicRuntimeInstallError("old runtime exists both in versions and rollback storage")
        rename_path(rollback_version, old_version)
        fsync_directory(old_version.parent)
        fsync_directory(rollback_version.parent)
    if not old_version.is_dir() or old_version.is_symlink():
        raise PublicRuntimeInstallError("compatible update rollback cannot find the old runtime package")


def _snapshot_repair_pointer(layout: PublicRuntimePackageLayout, root: Path) -> None:
    from ..runtime.helper.frame_broker_service import _replace_service_file

    if layout.versions_dir.is_dir() and sum(path.is_dir() for path in layout.versions_dir.iterdir()) > 1:
        raise PublicRuntimeInstallError("Mac repair requires at most one original runtime version")
    exists = layout.current_pointer_path.is_file()
    if layout.current_pointer_path.is_symlink() or (layout.current_pointer_path.exists() and not exists):
        raise PublicRuntimeInstallError("Mac repair cannot snapshot an unsafe current pointer")
    if exists:
        _replace_service_file(layout.current_pointer_path, root / "current-pointer.json")
    write_json_text_atomic(root / "pointer-state.json", json.dumps({"existed": exists}), durable=True)


def _restore_repair_pointer(
    layout: PublicRuntimePackageLayout, snapshot: RepairPointerSnapshot | WindowsRepairPointer
) -> None:
    from ..runtime.helper.frame_broker_service import _replace_service_file

    if isinstance(snapshot, WindowsRepairPointer) and snapshot.data is not None:
        write_bytes_atomic(layout.current_pointer_path, snapshot.data, durable=True)
    elif isinstance(snapshot, RepairPointerSnapshot) and snapshot.saved_file is not None:
        _replace_service_file(snapshot.saved_file, layout.current_pointer_path)
    else:
        layout.current_pointer_path.unlink(missing_ok=True)
        fsync_directory(layout.root)


def _confirm_locked(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker) -> None:
    _assert_matching_install_marker(layout, marker)
    confirmed = marker if marker.phase == "confirmed" else replace(marker, phase="confirmed")
    if marker.phase != "confirmed":
        _write_marker(layout, confirmed)
    try:
        _remove_rollback_transaction(layout, confirmed.transaction_id)
        remove_install_pending_marker(layout)
        remove_inactive_runtime_versions(layout=layout, lock_already_held=True)
        _remove_marker(layout)
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        _retain_confirmed_marker(layout, confirmed, exc)
        raise ConfirmedUpdateCleanupError(
            f"New runtime is confirmed; cleanup remains incomplete ({_remaining_cleanup_objects(layout, confirmed)}): {exc}"
        ) from exc


def _retain_confirmed_marker(
    layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker, cleanup_error: Exception
) -> None:
    try:
        if not _marker_path(layout).is_file():
            _write_marker(layout, marker)
    except (OSError, ValueError) as marker_error:
        cleanup_error.add_note(f"confirmed update marker could not be retained: {marker_error}")


def _remaining_cleanup_objects(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker) -> str:
    rollback = layout.root / _ROLLBACK_DIRNAME / marker.transaction_id
    try:
        count = int(rollback.exists()) + sum(
            path.name != marker.new_package_id for path in layout.versions_dir.iterdir()
        )
        count += cleanup_snapshot_count(layout)
    except OSError as exc:
        return f"remaining object count unavailable: {exc}"
    return f"{count} remaining objects"


def _current_target_matches(
    layout: PublicRuntimePackageLayout,
    marker: CompatibleUpdateMarker,
    *,
    expected_target: RuntimeArtifactTarget | None,
) -> bool:
    if expected_target is None:
        return False
    try:
        origin = read_runtime_origin(layout, marker.new_package_id)
    except (OSError, ValueError, RuntimeOriginError):
        return False
    return installed_runtime_matches_target(layout, origin, expected_target)


def _rollback_version_path(layout: PublicRuntimePackageLayout, transaction_id: str, package_id: str) -> Path:
    package = validate_runtime_package_id(package_id)
    path = rollback_transaction_path(layout, transaction_id) / package
    validate_runtime_install_tree_path(path, root=layout.root)
    return path


def _remove_rollback_transaction(layout: PublicRuntimePackageLayout, transaction_id: str) -> None:
    retire_cleanup_snapshots(layout)
    path = rollback_transaction_path(layout, transaction_id)
    if path.exists():
        marker = read_compatible_update_marker(layout)
        if marker is None or marker.transaction_id != transaction_id:
            raise PublicRuntimeInstallError("Rollback cleanup requires its transaction marker")
        stashed = None if marker.phase == "rolled_back" else marker.old_package_id
        validate_rollback_contents(layout, path, old_package_id=stashed)
        if stashed is not None and (path / stashed).exists():
            remove_owned_runtime_version(layout, path / stashed)
        if layout.platform_name == "windows":
            remove_empty_dir(path)
        else:
            remove_tree(path)
    if path.parent.exists():
        fsync_directory(path.parent)
    if path.parent.is_dir() and not any(path.parent.iterdir()):
        remove_empty_dir(path.parent)


def rollback_transaction_path(layout: PublicRuntimePackageLayout, transaction_id: str) -> Path:
    """Resolve shared rollback storage before any snapshot or recovery accesses it."""
    path = layout.root / _ROLLBACK_DIRNAME / validate_runtime_package_id(transaction_id)
    try:
        return validate_runtime_install_tree_path(path, root=layout.root)
    except ValueError as exc:
        if layout.platform_name != "windows":
            raise
        raise PublicRuntimeInstallError(str(exc), reason="directory_conflict", path=path) from exc


def _marker_path(layout: PublicRuntimePackageLayout) -> Path:
    return validate_runtime_install_tree_path(layout.root / UPDATE_PENDING_FILENAME, root=layout.root)


def _write_marker(layout: PublicRuntimePackageLayout, marker: CompatibleUpdateMarker) -> None:
    payload = {
        "schema_version": _SCHEMA_VERSION,
        "transaction_id": marker.transaction_id,
        "old_package_id": marker.old_package_id,
        "new_package_id": marker.new_package_id,
        "phase": marker.phase,
    }
    if marker.windows_pointer is not None:
        data = marker.windows_pointer.data
        payload["windows_repair_pointer"] = data.hex() if data is not None else None
    encoded = json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    write_json_text_atomic(_marker_path(layout), encoded, durable=True)


def _remove_marker(layout: PublicRuntimePackageLayout) -> None:
    path = _marker_path(layout)
    try:
        path.unlink()
    except FileNotFoundError:
        return
    fsync_directory(layout.root)


def _strict_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise PublicRuntimeInstallError(f"compatible update marker contains duplicate field: {key}")
        payload[key] = value
    return payload


__all__ = [
    "CompatibleUpdateRecovery",
    "commit_compatible_update",
    "compatible_update_confirmation_committed",
    "compatible_update_pending",
    "confirm_compatible_update",
    "read_compatible_update_marker",
    "recover_pending_compatible_update",
    "rollback_compatible_update",
    "installed_runtime_matches_target",
    "runtime_origin_matches_target",
]
