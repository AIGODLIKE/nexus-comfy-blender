"""Read-only ownership checks before public runtime mutations."""

from __future__ import annotations

import json
import os
import plistlib
from dataclasses import dataclass
from pathlib import Path

from ....contracts.json import is_object_mapping
from ....identity.runtime import PACKAGE_ID_PREFIX
from .cleanup_snapshot import member_kind, read_cleanup_snapshot
from .file_operations import walk_package_tree
from .install_model import PublicRuntimeInstallError, read_install_pending_marker
from .macos import MACOS_RUNTIME_ICON_RELATIVE_PATH
from .macos_identity import (
    MACOS_RUNTIME_IDENTITY_RELATIVE_PATH,
    MACOS_RUNTIME_REQUIRED_ENTRIES,
    load_macos_runtime_identity,
    macos_runtime_identity_path,
)
from .metadata import normalized_package_member, parse_package_metadata, validate_runtime_release
from .public_runtime import (
    IGNORABLE_VERSION_METADATA_FILES,
    PublicRuntimePackageLayout,
    read_current_pointer,
    validate_runtime_install_tree_path,
    validate_runtime_package_id,
)
from .windows import (
    WINDOWS_RUNTIME_IDENTITY_FILENAME,
    load_windows_runtime_identity,
    runtime_identity_path,
)


@dataclass(frozen=True, slots=True)
class RuntimeInventory:
    current_id: str | None
    managed: tuple[Path, ...]
    metadata: tuple[Path, ...]
    unknown: tuple[Path, ...]

    def require_clear(self) -> None:
        if self.unknown:
            raise PublicRuntimeInstallError(
                f"Unexpected entry blocks runtime installation ({len(self.unknown)} unknown entries): {self.unknown[0]}",
                reason="directory_conflict",
                path=self.unknown[0],
                remaining=len(self.unknown),
            )


def verified_installed_release(layout: PublicRuntimePackageLayout, package_id: str) -> str | None:
    """Read this installation's release even when its interface belongs to another host."""
    root = layout.package_root(package_id)
    if layout.platform_name == "macos":
        hashes = load_macos_runtime_identity(macos_runtime_identity_path(root), expectation="installed").file_sha256
    else:
        hashes = load_windows_runtime_identity(runtime_identity_path(root), expectation="installed").file_sha256
    return validate_runtime_release(root, layout.platform_name, dict(hashes), deep=True)


def inspect_runtime_versions(layout: PublicRuntimePackageLayout) -> RuntimeInventory:
    """Inspect missing and corrupt current stores without deleting anything."""
    validate_runtime_install_tree_path(layout.versions_dir, root=layout.root)
    try:
        current = read_current_pointer(layout).package_id
    except (OSError, ValueError):
        current = None
    pending = read_install_pending_marker(layout)
    referenced = {current}
    if pending is not None:
        referenced.update((pending.previous_package_id, pending.new_package_id))
    managed: list[Path] = []
    metadata: list[Path] = []
    unknown: list[Path] = []
    if layout.versions_dir.exists():
        for entry in sorted(layout.versions_dir.iterdir()):
            validate_runtime_install_tree_path(entry, root=layout.root)
            if entry.name in IGNORABLE_VERSION_METADATA_FILES and entry.is_file() and not entry.is_symlink():
                metadata.append(entry)
            elif _owned_version(layout, entry, referenced):
                managed.append(entry)
            else:
                unknown.append(entry)
    return RuntimeInventory(current, tuple(managed), tuple(metadata), tuple(unknown))


def _owned_version(layout: PublicRuntimePackageLayout, entry: Path, referenced: set[str | None]) -> bool:
    return _owned_members(layout, entry, referenced) is not None


def _owned_members(
    layout: PublicRuntimePackageLayout, entry: Path, referenced: set[str | None]
) -> dict[str, str] | None:
    prefix = f"{PACKAGE_ID_PREFIX}{layout.platform_name}-{layout.arch}-"
    if not entry.name.startswith(prefix) or entry.is_symlink() or not entry.is_dir():
        return None
    validate_runtime_package_id(entry.name)
    snapshot = read_cleanup_snapshot(layout, entry)
    if snapshot is not None:
        return _remaining_snapshot_members(layout, entry, snapshot.members)
    ready = entry / "ready.json"
    if not _ready_matches(ready, entry.name) and entry.name not in referenced:
        return None
    members = _top_level_members(layout, entry)
    if members is None:
        return None
    root = entry / layout.package_leaf_name
    if not root.exists():
        return members
    if root.is_symlink() or not root.is_dir():
        return None
    expected = _package_members(root, layout.platform_name)
    for directory, dirs, files in walk_package_tree(root):
        for name in (*dirs, *files):
            path = Path(directory) / name
            if not _known_member(layout, path, root, expected):
                return None
            members[path.relative_to(entry).as_posix()] = member_kind(path)
    return members


def _top_level_members(layout: PublicRuntimePackageLayout, entry: Path) -> dict[str, str] | None:
    allowed = {layout.package_leaf_name: "directory", "ready.json": "file", "origin.json": "file"}
    members = {child.name: member_kind(child) for child in entry.iterdir()}
    if any(kind != allowed.get(name) and not is_finder_view_file(layout, name, kind) for name, kind in members.items()):
        return None
    return members


def is_finder_view_file(layout: PublicRuntimePackageLayout, relative: str, kind: str) -> bool:
    # Finder may write this direct child even after the directory was inventoried.
    return layout.platform_name == "macos" and relative == ".DS_Store" and kind == "file"


def _ready_matches(ready: Path, package_id: str) -> bool:
    if not ready.is_file() or ready.is_symlink():
        return False
    try:
        value: object = json.loads(ready.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return False
    if not is_object_mapping(value):
        return False
    return value.get("package_id") == package_id and value.get("schema_version") == 1


def _known_member(layout: PublicRuntimePackageLayout, path: Path, root: Path, expected: set[str]) -> bool:
    if layout.platform_name == "windows":
        validate_runtime_install_tree_path(path, root=layout.root)
    if path.is_symlink():
        return layout.platform_name == "macos" and path.resolve().is_relative_to(root.resolve())
    relative = path.relative_to(root).as_posix()
    if path.is_file():
        return relative in expected
    if path.is_dir():
        return relative in expected or any(member.startswith(relative + "/") for member in expected)
    return False


def assert_owned_runtime_version(layout: PublicRuntimePackageLayout, path: Path) -> dict[str, str]:
    validate_runtime_install_tree_path(path, root=layout.root)
    members = _owned_members(layout, path, {path.name})
    if members is None:
        raise PublicRuntimeInstallError(
            "Unknown contents block runtime cleanup", reason="directory_conflict", path=path, remaining=1
        )
    return members


def validate_rollback_contents(layout: PublicRuntimePackageLayout, path: Path, *, old_package_id: str | None) -> None:
    """Allow only the transaction's original runtime and platform-specific rollback materials."""
    if not path.exists():
        if path.parent.exists() and not path.parent.is_dir():
            raise PublicRuntimeInstallError("Invalid rollback directory", reason="directory_conflict", path=path.parent)
        return
    if not path.is_dir():
        raise PublicRuntimeInstallError("Invalid rollback directory", reason="directory_conflict", path=path)
    macos_files = {
        "pointer-state.json",
        "current-pointer.json",
        "frame_broker_state.json",
        "frame_broker.plist",
        "bridge-files.json",
        "bridge-0",
        "bridge-1",
        "bridge-2",
        "new-bridge",
        "new-manifest",
        "new-proof",
    }
    for child in path.iterdir():
        if layout.platform_name == "macos" and child.name in macos_files and child.is_file() and not child.is_symlink():
            continue
        if old_package_id is not None and child.name == old_package_id:
            assert_owned_runtime_version(layout, child)
            continue
        raise PublicRuntimeInstallError(
            "Unknown contents block rollback", reason="directory_conflict", path=child, remaining=1
        )


def _remaining_snapshot_members(
    layout: PublicRuntimePackageLayout, root: Path, expected: dict[str, str]
) -> dict[str, str] | None:
    members: dict[str, str] = {}
    for directory, dirs, files in walk_package_tree(root):
        for name in (*dirs, *files):
            path = Path(directory) / name
            if layout.platform_name == "windows":
                validate_runtime_install_tree_path(path, root=layout.root)
            relative = path.relative_to(root).as_posix()
            kind = member_kind(path)
            if kind != expected.get(relative) and not is_finder_view_file(layout, relative, kind):
                return None
            if kind == "link" and not path.resolve().is_relative_to((root / layout.package_leaf_name).resolve()):
                return None
            members[relative] = kind
    return members


def _package_members(root: Path, platform: str) -> set[str]:
    if platform == "windows":
        card = root / WINDOWS_RUNTIME_IDENTITY_FILENAME
        expected = {WINDOWS_RUNTIME_IDENTITY_FILENAME}
    else:
        card = root.joinpath(*MACOS_RUNTIME_IDENTITY_RELATIVE_PATH)
        expected = set(MACOS_RUNTIME_REQUIRED_ENTRIES)
        expected.update(("/".join(MACOS_RUNTIME_IDENTITY_RELATIVE_PATH), "/".join(MACOS_RUNTIME_ICON_RELATIVE_PATH)))
        expected.update(_sealed_macos_members(root))
    if card.is_file() and not card.is_symlink():
        try:
            card_data = parse_package_metadata(card.read_text(encoding="utf-8-sig"))
        except ValueError:
            return expected
        # Ownership uses declared names even if a damaged digest prevents validating the release.
        if is_object_mapping(hashes := card_data.get("file_sha256")):
            expected.update(
                member for name in hashes if isinstance(name, str) and (member := normalized_package_member(name))
            )
    return expected


def _sealed_macos_members(root: Path) -> set[str]:
    members: set[str] = set()
    for seal in root.rglob("_CodeSignature/CodeResources"):
        if seal.is_symlink():
            continue
        base = seal.parent.parent
        with seal.open("rb") as handle:
            payload: object = plistlib.load(handle)
        if not is_object_mapping(payload):
            continue
        members.add(seal.relative_to(root).as_posix())
        for key in ("files", "files2"):
            entries = payload.get(key)
            if is_object_mapping(entries):
                members.update(_sealed_entries(base, root, entries))
        members.update(_bundle_metadata_members(base, root))
    return members


def _sealed_entries(base: Path, root: Path, entries: object) -> set[str]:
    members: set[str] = set()
    if not is_object_mapping(entries):
        return members
    for name in entries:
        if not isinstance(name, str):
            continue
        path = base / name
        if path.resolve().is_relative_to(root.resolve()):
            members.add(Path(os.path.normpath(path)).relative_to(root).as_posix())
    return members


def _bundle_metadata_members(base: Path, root: Path) -> set[str]:
    members: set[str] = set()
    for info in (base / "Info.plist", base / "Resources/Info.plist"):
        if not info.is_file() or info.is_symlink():
            continue
        with info.open("rb") as handle:
            plist: object = plistlib.load(handle)
        members.add(info.relative_to(root).as_posix())
        if not is_object_mapping(plist) or not isinstance(executable := plist.get("CFBundleExecutable"), str):
            continue
        for path in (base / executable, base / "MacOS" / executable):
            if path.is_file() and path.resolve().is_relative_to(root.resolve()):
                members.add(path.relative_to(root).as_posix())
    return members
