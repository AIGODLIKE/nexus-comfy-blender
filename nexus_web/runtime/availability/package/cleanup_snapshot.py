"""Temporary deletion evidence retained until an owned package is fully removed."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ....contracts.json import JSONValue, is_object_mapping
from ....identity.runtime import PACKAGE_ID_PREFIX
from .file_operations import fsync_directory, nearest_existing_parent
from .install_model import PublicRuntimeInstallError
from .public_runtime import PublicRuntimePackageLayout, atomic_write_json, validate_runtime_install_tree_path

_PREFIX = ".cleanup-"
_MAX_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CleanupSnapshot:
    target: Path
    members: dict[str, str]


def member_kind(path: Path) -> str:
    if path.is_symlink():
        return "link"
    if path.is_dir():
        return "directory"
    return "file" if path.is_file() else "unsupported"


def _snapshot_path(layout: PublicRuntimePackageLayout, package_id: str) -> Path:
    path = layout.staging_dir / f"{_PREFIX}{package_id}.json"
    validate_runtime_install_tree_path(path, root=layout.root)
    return path


def read_cleanup_snapshot(layout: PublicRuntimePackageLayout, target: Path) -> CleanupSnapshot | None:
    path = _snapshot_path(layout, target.name)
    try:
        snapshot = _read_snapshot(layout, path)
    except FileNotFoundError:
        return None
    if snapshot.target != target:
        raise PublicRuntimeInstallError(
            "Cleanup evidence names another location", reason="transaction_conflict", path=path
        )
    return snapshot


def _read_snapshot(layout: PublicRuntimePackageLayout, path: Path) -> CleanupSnapshot:
    with path.open("rb") as handle:
        encoded = handle.read(_MAX_BYTES + 1)
    if len(encoded) > _MAX_BYTES:
        raise PublicRuntimeInstallError(
            "Cleanup evidence exceeds its size limit", reason="transaction_conflict", path=path
        )
    return _parse_snapshot(layout, path, encoded)


def _parse_snapshot(layout: PublicRuntimePackageLayout, path: Path, encoded: bytes) -> CleanupSnapshot:
    try:
        value: object = json.loads(encoded, object_pairs_hook=_unique_pairs)
        if not is_object_mapping(value) or set(value) != {"schema_version", "package_id", "target", "members"}:
            raise ValueError("invalid cleanup evidence fields")
        package_id = value["package_id"]
        expected_prefix = f"{PACKAGE_ID_PREFIX}{layout.platform_name}-{layout.arch}-"
        if not isinstance(package_id, str) or not package_id.startswith(expected_prefix):
            raise ValueError("invalid cleanup package identity")
        if (
            type(value["schema_version"]) is not int
            or value["schema_version"] != 1
            or path != _snapshot_path(layout, package_id)
        ):
            raise ValueError("cleanup evidence identity mismatch")
        relative = _relative_path(value["target"])
        target = layout.root.joinpath(*relative.parts)
        validate_runtime_install_tree_path(target, root=layout.root)
        if target != layout.version_dir(package_id) and (
            target.name != package_id or target.parent.parent != layout.root / "rollback"
        ):
            raise ValueError("cleanup target is not a runtime version")
        return CleanupSnapshot(target, _parse_members(value["members"]))
    except (ValueError, TypeError) as exc:
        raise PublicRuntimeInstallError(
            "Cleanup evidence is invalid", reason="transaction_conflict", path=path
        ) from exc


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate cleanup evidence field")
        result[key] = value
    return result


def _relative_path(value: object) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("invalid cleanup member path")
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != value:
        raise ValueError("cleanup member path escapes its version")
    return path


def _parse_members(value: object) -> dict[str, str]:
    if not is_object_mapping(value):
        raise ValueError("invalid cleanup member inventory")
    members: dict[str, str] = {}
    for name, kind in value.items():
        relative = _relative_path(name)
        if not isinstance(kind, str) or kind not in {"file", "directory", "link"}:
            raise ValueError("invalid cleanup member kind")
        members[relative.as_posix()] = kind
    return members


def write_cleanup_snapshot(layout: PublicRuntimePackageLayout, target: Path, members: dict[str, str]) -> None:
    if read_cleanup_snapshot(layout, target) is not None:
        return
    payload: dict[str, JSONValue] = {
        "schema_version": 1,
        "package_id": target.name,
        "target": target.relative_to(layout.root).as_posix(),
        "members": dict(members),
    }
    if len(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True).encode("utf-8")) >= _MAX_BYTES:
        raise PublicRuntimeInstallError("Cleanup evidence exceeds its size limit", reason="cleanup", path=target)
    atomic_write_json(_snapshot_path(layout, target.name), payload)


def retire_cleanup_snapshots(layout: PublicRuntimePackageLayout) -> None:
    validate_runtime_install_tree_path(layout.staging_dir, root=layout.root)
    if not layout.staging_dir.is_dir():
        return
    for path in layout.staging_dir.glob(f"{_PREFIX}*.json"):
        validate_runtime_install_tree_path(path, root=layout.root)
        try:
            snapshot = _read_snapshot(layout, path)
            if not snapshot.target.exists():
                fsync_directory(nearest_existing_parent(snapshot.target.parent))
                path.unlink()
                fsync_directory(path.parent)
        except OSError as exc:
            raise PublicRuntimeInstallError(
                "Runtime cleanup evidence could not be retired",
                reason="cleanup",
                path=path,
                remaining=cleanup_snapshot_count(layout),
            ) from exc


def cleanup_snapshot_count(layout: PublicRuntimePackageLayout) -> int:
    return sum(1 for _path in layout.staging_dir.glob(f"{_PREFIX}*.json"))
