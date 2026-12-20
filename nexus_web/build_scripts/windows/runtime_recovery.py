"""Durable snapshots and recovery for the Windows native maintenance transaction."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import cast
from uuid import uuid4

from nexus_web.build_scripts.windows.build_identity import (
    WindowsExternalInputIdentity,
    WindowsSourceIdentity,
    write_windows_external_input_identities,
    write_windows_source_identity,
)
from nexus_web.build_scripts.windows.process_check import assert_windows_runtime_processes_stopped
from nexus_web.runtime.availability.package.file_lock import SystemFileLock
from nexus_web.runtime.availability.package.file_operations import fsync_directory, fsync_tree, sha256_file
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError
from nexus_web.runtime.availability.package.ownership import own_runtime_transaction
from nexus_web.runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    atomic_write_json,
    read_current_pointer,
)
from nexus_web.runtime.availability.package.versions import (
    remove_inactive_runtime_versions,
    remove_owned_runtime_version,
)
from nexus_web.runtime.availability.package.windows import runtime_identity_path
from nexus_web.runtime_downloader.compatible_update import (
    CompatibleUpdateMarker,
    _restore_old_version,
    _stash_old_version,
    rollback_transaction_path,
)


@dataclass(frozen=True, slots=True)
class _FileSnapshot:
    target: Path
    backup: Path | None


def _create_rollback_snapshot(
    *,
    rollback_parent: Path,
    files: dict[str, Path],
    staged_files: dict[str, Path],
    staged_runtime_root: Path,
    source_identity: WindowsSourceIdentity,
    external_inputs: tuple[WindowsExternalInputIdentity, ...],
) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    root = rollback_parent / f"install-{stamp}-{os.getpid()}"
    root.mkdir(parents=True, exist_ok=False)
    file_metadata: dict[str, dict[str, str | bool]] = {}
    for label, target in files.items():
        backup = root / "files" / label
        existed = target.is_file()
        if existed:
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup)
        file_metadata[label] = {
            "backup": str(backup) if existed else "",
            "existed": existed,
            "target": str(target),
            "sha256": sha256_file(backup) if existed else "",
        }
    staged_metadata: dict[str, dict[str, str]] = {}
    for label, path in staged_files.items():
        frozen_path = root / "staged" / (label if label.startswith("framework/") else "native/" + path.name)
        frozen_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, frozen_path)
        staged_metadata[label] = {
            "path": str(frozen_path),
            "sha256": sha256_file(frozen_path),
        }
    staged_runtime_identity_path = runtime_identity_path(staged_runtime_root)
    staged_runtime_identity = json.loads(staged_runtime_identity_path.read_text(encoding="utf-8"))
    write_windows_source_identity(root / "source_identity.json", source_identity)
    write_windows_external_input_identities(root / "external_inputs.json", external_inputs)
    _write_json(
        root / "snapshot.json",
        {
            "files": file_metadata,
            "external_inputs": [
                {
                    "content_sha256": identity.content_sha256,
                    "file_count": len(identity.files),
                    "name": identity.name,
                    "root": str(identity.root),
                    "version": identity.version,
                }
                for identity in external_inputs
            ],
            "schema_version": 1,
            "source_identity": {
                "base_commit": source_identity.base_commit,
                "content_sha256": source_identity.content_sha256,
                "file_count": len(source_identity.files),
                "identity": source_identity.label,
            },
            "staged_artifacts": staged_metadata,
            "staged_runtime_identity": staged_runtime_identity,
            "staged_runtime_identity_sha256": sha256_file(staged_runtime_identity_path),
        },
    )
    fsync_tree(root)
    return root


def _load_file_snapshots(root: Path, files: dict[str, Path]) -> dict[str, _FileSnapshot]:
    payload = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
    file_payload = cast(dict[str, dict[str, str | bool]], payload["files"])
    return {
        label: _FileSnapshot(
            target=target,
            backup=Path(cast(str, file_payload[label]["backup"])) if bool(file_payload[label]["existed"]) else None,
        )
        for label, target in files.items()
    }


def _frozen_staged_file_map(root: Path) -> dict[str, Path]:
    payload = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
    staged = cast(dict[str, dict[str, str]], payload["staged_artifacts"])
    return {label: Path(metadata["path"]) for label, metadata in staged.items()}


def _staged_hashes(root: Path) -> dict[str, str]:
    payload = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
    staged = cast(dict[str, dict[str, str]], payload["staged_artifacts"])
    return {label: metadata["sha256"] for label, metadata in staged.items()}


def _set_transaction_phase(root: Path, phase: str, **fields: str) -> None:
    payload = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
    payload.update(fields, phase=phase)
    atomic_write_json(root / "snapshot.json", payload)
    marker = root.parent / "active.json"
    if marker.exists():
        record = json.loads(marker.read_text(encoding="utf-8"))
        record["phase"] = phase
        atomic_write_json(marker, record)


def _clear_transaction_snapshot(parent: Path, root: Path) -> None:
    # Leave the marker until cleanup is complete so interruption is resumable.
    for name in ("files", "staged"):
        if (root / name).exists():
            shutil.rmtree(root / name)
    shutil.rmtree(root)
    (parent / "active.json").unlink(missing_ok=True)


def _retain_previous_runtime(layout: PublicRuntimePackageLayout, root: Path, new_package_id: str) -> None:
    payload = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
    pointer = payload["files"]["current"]
    if not pointer["existed"]:
        return
    old_id = json.loads(Path(pointer["backup"]).read_text(encoding="utf-8"))["package_id"]
    transaction = rollback_transaction_path(layout, root.name)
    if transaction.exists():
        raise PublicRuntimeInstallError("Windows runtime rollback storage already exists.")
    _set_transaction_phase(root, "verifying", previous_package_id=old_id)
    transaction.mkdir(parents=True)
    fsync_directory(transaction.parent)
    _stash_old_version(layout, CompatibleUpdateMarker(root.name, old_id, new_package_id, "prepared"))


def _finish_retained_runtime(layout: PublicRuntimePackageLayout, root: Path, *, restore: bool) -> None:
    payload = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
    old_id = payload.get("previous_package_id")
    if old_id is None:
        return
    transaction = rollback_transaction_path(layout, root.name)
    saved = transaction / old_id
    if restore:
        if read_current_pointer(layout).package_id not in {old_id, payload["package_id"]}:
            raise PublicRuntimeInstallError("Runtime selection changed before old-package restoration.")
        _restore_old_version(layout.version_dir(old_id), saved)
    elif saved.exists():
        remove_owned_runtime_version(layout, saved)
    if transaction.exists():
        transaction.rmdir()
        fsync_directory(transaction.parent)


def recover_windows_runtime_transaction(*, layout: PublicRuntimePackageLayout, rollback_parent: Path) -> None:
    """Resume cleanup or restore the original complete Windows maintenance state."""
    marker = rollback_parent / "active.json"
    if not marker.exists():
        return
    with own_runtime_transaction(layout), SystemFileLock(layout.lock_path):
        assert_windows_runtime_processes_stopped()
        record = json.loads(marker.read_text(encoding="utf-8"))
        root = Path(record["snapshot"])
        if root.parent.resolve() != rollback_parent.resolve() or record["layout"] != str(layout.root):
            raise PublicRuntimeInstallError("Windows maintenance recovery location differs.")
        if not (root / "snapshot.json").exists() and record.get("phase") in {"confirmed", "rolled_back"}:
            if root.exists():
                shutil.rmtree(root)
            marker.unlink()
            return
        payload = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
        files = payload["files"]
        if payload.get("phase") == "confirmed":
            if read_current_pointer(layout).package_id != payload["package_id"]:
                raise PublicRuntimeInstallError("Confirmed runtime selection changed before cleanup.")
            for label, entry in files.items():
                if (
                    label != "current"
                    and sha256_file(Path(entry["target"])) != payload["staged_artifacts"][label]["sha256"]
                ):
                    raise PublicRuntimeInstallError("Confirmed framework or native artifact changed before cleanup.")
            _finish_retained_runtime(layout, root, restore=False)
            remove_inactive_runtime_versions(layout=layout, lock_already_held=True)
        elif payload.get("phase") != "rolled_back":
            _restore_original_files(layout, root, files, payload["staged_artifacts"], payload.get("package_id"))
            _remove_failed_candidate(layout, payload.get("package_id"), payload.get("staging_path"))
            _set_transaction_phase(root, "rolled_back")
        _clear_transaction_snapshot(rollback_parent, root)


def _restore_original_files(
    layout: PublicRuntimePackageLayout,
    root: Path,
    files: dict[str, dict[str, str | bool]],
    staged: dict[str, dict[str, str]],
    package_id: str | None,
) -> None:
    pointer = files["current"]
    old_id = json.loads(Path(cast(str, pointer["backup"])).read_text())["package_id"] if pointer["existed"] else None
    selected = read_current_pointer(layout).package_id if layout.current_pointer_path.is_file() else None
    if selected not in {old_id, package_id}:
        raise PublicRuntimeInstallError("Runtime selection was independently changed; recovery stopped.")
    for label, entry in files.items():
        path = Path(cast(str, entry["target"]))
        actual = sha256_file(path) if path.is_file() else ""
        new = staged.get(label, {}).get("sha256", "")
        if label != "current" and actual not in (entry["sha256"], new):
            raise PublicRuntimeInstallError("Maintenance file was independently modified; recovery stopped.")
        if entry["existed"] and sha256_file(Path(cast(str, entry["backup"]))) != entry["sha256"]:
            raise PublicRuntimeInstallError("Maintenance rollback data is damaged.")
    _finish_retained_runtime(layout, root, restore=True)
    for label, entry in sorted(files.items(), key=lambda item: item[0] == "current"):
        _restore_file_snapshot(
            _FileSnapshot(
                Path(cast(str, entry["target"])), Path(cast(str, entry["backup"])) if entry["existed"] else None
            )
        )


def _remove_failed_candidate(layout: PublicRuntimePackageLayout, package_id: str | None, staging: str | None) -> None:
    if package_id is not None and layout.version_dir(package_id).exists():
        shutil.rmtree(layout.version_dir(package_id))
    if staging is not None:
        path = Path(staging)
        if path.is_relative_to(layout.root) and path.exists():
            shutil.rmtree(path)


def _atomic_replace_file(source: Path, target: Path) -> None:
    if not source.is_file():
        raise PublicRuntimeInstallError(f"Windows publish candidate is missing: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    candidate = target.parent / f".{target.name}.candidate.{os.getpid()}.{uuid4().hex}"
    try:
        shutil.copy2(source, candidate)
        with candidate.open("rb+") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(candidate, target)
    finally:
        if candidate.exists():
            candidate.unlink()


def _restore_file_snapshot(snapshot: _FileSnapshot) -> None:
    if snapshot.backup is None:
        if snapshot.target.exists() or snapshot.target.is_symlink():
            snapshot.target.unlink()
        return
    _atomic_replace_file(snapshot.backup, snapshot.target)
    if sha256_file(snapshot.target) != sha256_file(snapshot.backup):
        raise PublicRuntimeInstallError("Restored Windows maintenance file differs from its snapshot.")


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


__all__ = [
    "_retain_previous_runtime",
    "_finish_retained_runtime",
    "_FileSnapshot",
    "_create_rollback_snapshot",
    "_load_file_snapshots",
    "_frozen_staged_file_map",
    "_staged_hashes",
    "_set_transaction_phase",
    "_clear_transaction_snapshot",
    "_atomic_replace_file",
    "_restore_file_snapshot",
    "recover_windows_runtime_transaction",
]
