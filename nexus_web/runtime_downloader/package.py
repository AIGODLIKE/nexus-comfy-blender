"""Runtime package ZIP verification and preparation for online and local sources.

Both sources share one pipeline: plan every member before creating anything,
extract manually without extract()/extractall(), then deep-validate the
prepared tree with the existing platform identity validators.  A local ZIP is
opened once in read-only mode and never modified.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import unicodedata
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Final

from ..runtime.availability.package.file_operations import filesystem_path, nearest_existing_parent, remove_tree
from ..runtime.availability.package.macos import preserve_macos_download_marker
from ..runtime.availability.package.macos_identity import (
    MACOS_RUNTIME_IDENTITY_RELATIVE_PATH,
    MacOSRuntimeIdentityError,
    parse_macos_runtime_identity_payload,
)
from ..runtime.availability.package.metadata import (
    parse_package_metadata,
    parse_runtime_release,
    runtime_release_relative_path,
)
from ..runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    validate_runtime_install_tree_path,
)
from ..runtime.availability.package.windows import (
    WINDOWS_RUNTIME_IDENTITY_FILENAME,
    WindowsRuntimeIdentityError,
    parse_windows_runtime_identity_payload,
)
from .model import ErrorCode, JobSource, RuntimeCompatibilityIdentity, WorkStage
from .prepared_package import (
    ExtractedArtifactFacts,
    PackageError,
    PackageHooks,
    PreparedRuntimePackage,
    ZipPackageInspection,
    filesystem_package_error,
    read_prepared_package,
    top_root_for_platform,
    validate_extracted_runtime_package,
    validate_prepared_runtime_package,
    write_prepared_package,
)
from .transfer import RemoteArtifact
from .update_model import HostRequirement, accepts_artifact, compatibility_identity

_FREE_SPACE_MARGIN_BYTES: Final = 256 * 1024 * 1024
_CACHE_VOLUME_MARGIN_BYTES: Final = 64 * 1024 * 1024
_EXTRACT_CHUNK_BYTES: Final = 1024 * 1024
_HASH_CHUNK_BYTES: Final = 1024 * 1024
_IDENTITY_CARD_MAX_BYTES: Final = 1024 * 1024
_SYMLINK_TARGET_MAX_BYTES: Final = 4096
_SUPPORTED_COMPRESSION: Final = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_WINDOWS_RESERVED_NAMES: Final = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{index}" for index in range(1, 10)), *(f"LPT{index}" for index in range(1, 10))}
)
_WINDOWS_ILLEGAL_CHARS: Final = frozenset('<>:"|?*')


class _MemberKind(StrEnum):
    FILE = "file"
    DIRECTORY = "directory"
    SYMLINK = "symlink"


@dataclass(frozen=True, slots=True)
class PackageArtifactInput:
    """Optional manifest facts accompanying one online or local ZIP."""

    online_artifact: RemoteArtifact | None = None
    zip_sha256: str | None = None
    manifest_source_key: str | None = None
    remember_local: Callable[[str], None] | None = None


def prepare_runtime_package(
    *,
    zip_path: Path,
    source: JobSource,
    layout: PublicRuntimePackageLayout,
    job_id: str,
    identity: HostRequirement,
    artifact: PackageArtifactInput,
    hooks: PackageHooks,
) -> PreparedRuntimePackage:
    """Verify and extract one runtime ZIP into the public staging directory."""

    _validate_artifact_input(source=source, identity=identity, artifact=artifact)
    try:
        handle = filesystem_path(zip_path).open("rb")
    except OSError as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"runtime ZIP cannot be opened: {exc}") from exc
    with handle:
        before = os.fstat(handle.fileno())
        zip_sha256 = _resolved_zip_sha256(handle, source=source, artifact=artifact, hooks=hooks)
        inspection, staging_path = _extract_open_zip(
            handle,
            layout=layout,
            job_id=job_id,
            identity=identity,
            online_artifact=artifact.online_artifact,
            hooks=hooks,
        )
        after = os.fstat(handle.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise PackageError(ErrorCode.TARGET_CHANGED, "The ZIP changed while verifying and extracting it")
    hooks.report_stage(WorkStage.VERIFY)
    return validate_extracted_runtime_package(
        staging_path=staging_path,
        layout=layout,
        inspection=inspection,
        artifact=ExtractedArtifactFacts(
            zip_sha256=zip_sha256,
            source=source,
            artifact_id=None if artifact.online_artifact is None else artifact.online_artifact.artifact_id,
            artifact_url=None if artifact.online_artifact is None else artifact.online_artifact.url,
            manifest_source_key=artifact.manifest_source_key,
            runtime_revision=(None if artifact.online_artifact is None else artifact.online_artifact.runtime_revision),
        ),
        hooks=hooks,
    )


def _validate_artifact_input(
    *,
    source: JobSource,
    identity: HostRequirement,
    artifact: PackageArtifactInput,
) -> None:
    selected = artifact.online_artifact
    if (source is JobSource.ONLINE) != (selected is not None):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "online preparation requires the selected manifest artifact")
    if selected is None:
        if artifact.zip_sha256 is not None or artifact.manifest_source_key is not None:
            raise PackageError(ErrorCode.INVALID_PACKAGE, "local preparation must not carry online artifact facts")
        return
    if artifact.zip_sha256 != selected.sha256:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "verified ZIP hash does not match the selected manifest artifact")
    if not accepts_artifact(identity, compatibility_identity(selected)):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "selected manifest artifact does not match the job identity")


def _resolved_zip_sha256(
    handle: BinaryIO,
    *,
    source: JobSource,
    artifact: PackageArtifactInput,
    hooks: PackageHooks,
) -> str:
    if source is JobSource.LOCAL:
        hooks.report_stage(WorkStage.VERIFY)
        digest = _sha256_open_handle(handle, hooks)
        if artifact.remember_local is not None:
            artifact.remember_local(digest)
        return digest
    if artifact.zip_sha256 is None:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "online ZIP hash is missing")
    return artifact.zip_sha256


def _extract_open_zip(
    handle: BinaryIO,
    *,
    layout: PublicRuntimePackageLayout,
    job_id: str,
    identity: HostRequirement,
    online_artifact: RemoteArtifact | None,
    hooks: PackageHooks,
) -> tuple[ZipPackageInspection, Path]:
    handle.seek(0)
    try:
        archive = zipfile.ZipFile(handle)
    except zipfile.BadZipFile as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"runtime ZIP central directory is unreadable: {exc}") from exc
    try:
        with archive:
            inspection = _inspect_zip(
                archive,
                layout=layout,
                expected_identity=identity,
                online_artifact=online_artifact,
                hooks=hooks,
            )
            hooks.report_stage(WorkStage.EXTRACT)
            staging_path = layout.staging_path(job_id)
            _reset_staging_dir(layout, staging_path)
            _extract_members(archive, inspection, staging_path, layout.platform_name, hooks)
            if layout.platform_name == "macos":
                preserve_macos_download_marker(handle.fileno(), staging_path / layout.package_leaf_name)
            return inspection, staging_path
    except PackageError:
        raise
    except ValueError as exc:
        raise PackageError(ErrorCode.INSTALL, f"runtime staging path is unsafe: {exc}") from exc
    except OSError as exc:
        raise filesystem_package_error(exc, operation="prepare the runtime package") from exc


def _sha256_open_handle(handle: BinaryIO, hooks: PackageHooks) -> str:
    """Hash a local ZIP through the same read-only handle later used by ZipFile."""

    digest = hashlib.sha256()
    while True:
        hooks.check_control(WorkStage.VERIFY)
        chunk = handle.read(_HASH_CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
    handle.seek(0)
    return digest.hexdigest()


def assert_online_transfer_space(
    *,
    cache_root: Path,
    public_root: Path,
    remaining_download_bytes: int,
    unpacked_size_bytes: int,
) -> None:
    """Check cache and public volumes together before an online download."""

    if remaining_download_bytes < 0 or unpacked_size_bytes < 1:
        raise PackageError(ErrorCode.SPACE, "download and extraction sizes must be non-negative and non-zero")
    try:
        cache_probe = nearest_existing_parent(cache_root)
        public_probe = nearest_existing_parent(public_root)
        cache_free = shutil.disk_usage(cache_probe).free
        public_free = shutil.disk_usage(public_probe).free
        same_volume = _same_volume(cache_probe, public_probe)
    except OSError as exc:
        raise filesystem_package_error(exc, operation="inspect download disk space") from exc
    if same_volume:
        required = (
            remaining_download_bytes + unpacked_size_bytes + _CACHE_VOLUME_MARGIN_BYTES + _FREE_SPACE_MARGIN_BYTES
        )
        if min(cache_free, public_free) < required:
            raise PackageError(
                ErrorCode.SPACE,
                f"shared cache/runtime volume needs {required} free bytes for download and extraction",
            )
        return
    cache_required = remaining_download_bytes + _CACHE_VOLUME_MARGIN_BYTES
    if cache_free < cache_required:
        raise PackageError(
            ErrorCode.SPACE, f"cache volume needs {cache_required} free bytes for the download", reason="space_cache"
        )
    public_required = unpacked_size_bytes + _FREE_SPACE_MARGIN_BYTES
    if public_free < public_required:
        raise PackageError(ErrorCode.SPACE, f"runtime volume needs {public_required} free bytes for extraction")


def _inspect_zip(
    archive: zipfile.ZipFile,
    *,
    layout: PublicRuntimePackageLayout,
    expected_identity: HostRequirement,
    online_artifact: RemoteArtifact | None,
    hooks: PackageHooks,
) -> ZipPackageInspection:
    top_root = top_root_for_platform(layout.platform_name)
    members, symlinks, declared = _plan_members(archive, top_root, layout.platform_name, hooks)
    nexus_web_ui_version, source_version, package_identity = _read_identity_card(
        archive,
        members,
        top_root,
        layout.platform_name,
    )
    if not accepts_artifact(expected_identity, package_identity):
        raise PackageError(
            ErrorCode.INVALID_PACKAGE, "ZIP identity card does not match the requested runtime compatibility"
        )
    if online_artifact is not None:
        if package_identity != compatibility_identity(online_artifact):
            raise PackageError(ErrorCode.INVALID_PACKAGE, "ZIP identity card does not match the selected artifact")
        release_version = read_archive_release(archive, top_root, layout.platform_name)
        if (
            online_artifact.runtime_release_version is not None
            and release_version != online_artifact.runtime_release_version
        ):
            raise PackageError(ErrorCode.INVALID_PACKAGE, "ZIP runtime release version does not match the manifest")
        if declared != online_artifact.unpacked_size_bytes:
            raise PackageError(
                ErrorCode.INVALID_PACKAGE,
                f"declared unpacked size {declared} does not match the manifest {online_artifact.unpacked_size_bytes}",
            )
        if nexus_web_ui_version != online_artifact.nexus_web_ui_version:
            raise PackageError(
                ErrorCode.INVALID_PACKAGE,
                "ZIP identity card nexus_web_ui_version does not match the manifest",
            )
    _assert_extract_space(layout.root, declared)
    return ZipPackageInspection(
        members=members,
        symlinks=symlinks,
        declared_unpacked_bytes=declared,
        identity=package_identity,
        nexus_web_ui_version=nexus_web_ui_version,
        source_version=source_version,
    )


def _plan_members(
    archive: zipfile.ZipFile,
    top_root: str,
    platform_name: str,
    hooks: PackageHooks,
) -> tuple[tuple[zipfile.ZipInfo, ...], tuple[tuple[zipfile.ZipInfo, str], ...], int]:
    members: list[zipfile.ZipInfo] = []
    symlinks: list[tuple[zipfile.ZipInfo, str]] = []
    seen: set[str] = set()
    folded: set[str] = set()
    kinds: dict[str, _MemberKind] = {}
    parents_with_children: set[str] = set()
    declared = 0
    for info in archive.infolist():
        hooks.check_control(WorkStage.VERIFY)
        _validated_member_name(info.filename, top_root, platform_name)
        kind = _classify_member(info)
        if kind is _MemberKind.DIRECTORY and info.file_size != 0:
            raise PackageError(ErrorCode.INVALID_PACKAGE, f"directory entry declares data: {info.filename}")
        if kind is _MemberKind.SYMLINK and platform_name == "windows":
            raise PackageError(
                ErrorCode.INVALID_PACKAGE, f"symlinks are not allowed in a Windows package: {info.filename}"
            )
        normalized_name = info.filename.rstrip("/")
        folded_name = unicodedata.normalize("NFC", normalized_name).casefold()
        if normalized_name in seen or folded_name in folded:
            raise PackageError(ErrorCode.INVALID_PACKAGE, f"duplicate or conflicting member name: {info.filename}")
        seen.add(normalized_name)
        folded.add(folded_name)
        _assert_no_kind_conflict(
            kinds,
            parents_with_children,
            canonical_name=folded_name,
            display_name=normalized_name,
            kind=kind,
        )
        declared += info.file_size
        if kind is _MemberKind.SYMLINK:
            symlinks.append((info, _read_symlink_target(archive, info)))
        else:
            members.append(info)
    return tuple(members), tuple(symlinks), declared


def _validated_member_name(name: str, top_root: str, platform_name: str) -> tuple[str, ...]:
    _assert_safe_member_charset(name)
    raw_parts = name.split("/")
    if raw_parts and raw_parts[-1] == "":
        raw_parts = raw_parts[:-1]
    if any(part in ("", ".", "..") for part in raw_parts):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"unsafe member path segments: {name!r}")
    if not raw_parts or raw_parts[0] != top_root:
        raise PackageError(
            ErrorCode.INVALID_PACKAGE, f"member escapes the single top-level root {top_root!r}: {name!r}"
        )
    if platform_name == "macos" and _contains_macos_archive_metadata(raw_parts):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"macOS archive metadata is not allowed: {name!r}")
    if platform_name == "windows":
        for segment in raw_parts:
            _validate_windows_segment(segment)
    return tuple(raw_parts[1:])


def _contains_macos_archive_metadata(parts: list[str]) -> bool:
    return any(part.casefold() in {"__macosx", ".ds_store"} or part.startswith("._") for part in parts)


def _assert_safe_member_charset(name: str) -> None:
    if "\\" in name or "\x00" in name:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"illegal member name: {name!r}")
    if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"absolute or drive-qualified member name: {name!r}")


def _validate_windows_segment(segment: str) -> None:
    if any(ord(char) < 32 for char in segment):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"control character in member segment: {segment!r}")
    if any(char in _WINDOWS_ILLEGAL_CHARS for char in segment):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"illegal Windows character in member segment: {segment!r}")
    if segment != segment.rstrip(" ."):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"trailing space or dot in member segment: {segment!r}")
    if segment.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"reserved Windows name in member segment: {segment!r}")


def _classify_member(info: zipfile.ZipInfo) -> _MemberKind:
    if info.flag_bits & 0x1:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"encrypted member is not supported: {info.filename}")
    if info.compress_type not in _SUPPORTED_COMPRESSION:
        raise PackageError(
            ErrorCode.INVALID_PACKAGE, f"unsupported compression method {info.compress_type}: {info.filename}"
        )
    if info.is_dir():
        return _MemberKind.DIRECTORY
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode == stat.S_IFLNK:
        return _MemberKind.SYMLINK
    if unix_mode not in (0, stat.S_IFREG):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"special member type is not supported: {info.filename}")
    return _MemberKind.FILE


def _assert_no_kind_conflict(
    kinds: dict[str, _MemberKind],
    parents_with_children: set[str],
    *,
    canonical_name: str,
    display_name: str,
    kind: _MemberKind,
) -> None:
    if kind is not _MemberKind.DIRECTORY and canonical_name in parents_with_children:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"file/directory conflict: {display_name}")
    current = ""
    for part in canonical_name.split("/")[:-1]:
        current = part if not current else f"{current}/{part}"
        if kinds.get(current) in (_MemberKind.FILE, _MemberKind.SYMLINK):
            raise PackageError(ErrorCode.INVALID_PACKAGE, f"member under a regular file or symlink: {display_name}")
        parents_with_children.add(current)
    kinds[canonical_name] = kind


def _read_symlink_target(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> str:
    if info.file_size > _SYMLINK_TARGET_MAX_BYTES:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"symlink target is too long: {info.filename}")
    try:
        raw_target = archive.read(info)
        if len(raw_target) != info.file_size:
            raise PackageError(ErrorCode.INVALID_PACKAGE, f"symlink target size mismatch: {info.filename}")
        target = raw_target.decode("utf-8")
    except (OSError, RuntimeError, UnicodeDecodeError, zipfile.BadZipFile, zlib.error) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"symlink target cannot be read: {info.filename}: {exc}") from exc
    if target.startswith("/") or "\x00" in target or "\\" in target:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"unsafe symlink target: {target!r}")
    if any(part in ("", ".", "..") for part in target.split("/")):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"escaping symlink target: {target!r}")
    return target


def read_archive_release(archive: zipfile.ZipFile, top_root: str, platform: str) -> str | None:
    name = f"{top_root}/{runtime_release_relative_path(platform).as_posix()}"
    try:
        entry = archive.getinfo(name)
    except KeyError:
        return None
    if entry.file_size > 1024:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "runtime release metadata is too large")
    try:
        return parse_runtime_release(archive.read(entry).decode("utf-8"))
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "invalid runtime release metadata") from exc


def _read_identity_card(
    archive: zipfile.ZipFile,
    members: tuple[zipfile.ZipInfo, ...],
    top_root: str,
    platform_name: str,
) -> tuple[str, str, RuntimeCompatibilityIdentity]:
    card_relative = _identity_card_relative_path(platform_name)
    card_name = f"{top_root}/{card_relative}"
    card = next((info for info in members if info.filename == card_name and not info.is_dir()), None)
    if card is None:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"runtime identity card is missing: {card_name}")
    if card.file_size > _IDENTITY_CARD_MAX_BYTES:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "runtime identity card is too large")
    try:
        text = archive.read(card).decode("utf-8-sig")
    except (OSError, RuntimeError, UnicodeDecodeError, zipfile.BadZipFile, zlib.error) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"runtime identity card cannot be read: {exc}") from exc
    try:
        mapping = parse_package_metadata(text)
    except ValueError as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"invalid runtime identity card: {exc}") from exc
    try:
        if platform_name == "macos":
            identity = parse_macos_runtime_identity_payload(mapping)
            return (
                identity.nexus_web_ui_version,
                identity.runtime_version,
                compatibility_identity(identity),
            )
        windows_identity = parse_windows_runtime_identity_payload(mapping)
        return (
            windows_identity.nexus_web_ui_version,
            windows_identity.nexus_web_ui_version,
            compatibility_identity(windows_identity),
        )
    except (MacOSRuntimeIdentityError, WindowsRuntimeIdentityError) as exc:
        raise PackageError(
            ErrorCode.INVALID_PACKAGE,
            f"runtime identity card is not compatible with this computer: {exc}",
        ) from exc


def _identity_card_relative_path(platform_name: str) -> str:
    if platform_name == "macos":
        return "/".join(MACOS_RUNTIME_IDENTITY_RELATIVE_PATH)
    return WINDOWS_RUNTIME_IDENTITY_FILENAME


def _assert_extract_space(public_root: Path, declared_unpacked_bytes: int) -> None:
    try:
        probe = nearest_existing_parent(public_root)
        free = shutil.disk_usage(probe).free
    except OSError as exc:
        raise filesystem_package_error(exc, operation="inspect extraction disk space") from exc
    required = declared_unpacked_bytes + _FREE_SPACE_MARGIN_BYTES
    if free < required:
        raise PackageError(ErrorCode.SPACE, f"runtime volume needs {required} free bytes for extraction")


def _reset_staging_dir(layout: PublicRuntimePackageLayout, staging_path: Path) -> None:
    validate_runtime_install_tree_path(staging_path, root=layout.root)
    if staging_path.is_symlink() or staging_path.is_file():
        staging_path.unlink()
    elif staging_path.exists():
        remove_tree(staging_path)
    staging_path.mkdir(parents=True, exist_ok=True)


def _extract_members(
    archive: zipfile.ZipFile,
    inspection: ZipPackageInspection,
    staging_path: Path,
    platform_name: str,
    hooks: PackageHooks,
) -> None:
    for info in inspection.members:
        hooks.check_control(WorkStage.EXTRACT)
        target = _member_target(staging_path, info.filename)
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        _extract_file_member(archive, info, target, platform_name, hooks)
    for info, link_target in inspection.symlinks:
        hooks.check_control(WorkStage.EXTRACT)
        if platform_name != "macos":
            raise PackageError(
                ErrorCode.INVALID_PACKAGE, f"symlinks are not allowed in a Windows package: {info.filename}"
            )
        link_path = _member_target(staging_path, info.filename)
        resolved = (link_path.parent / link_target).resolve(strict=False)
        package_root = (staging_path / top_root_for_platform(platform_name)).resolve(strict=False)
        if not resolved.is_relative_to(package_root):
            raise PackageError(ErrorCode.INVALID_PACKAGE, f"symlink escapes the app bundle: {info.filename}")
        link_path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(link_target, link_path)


def _member_target(staging_path: Path, name: str) -> Path:
    target = staging_path.joinpath(*PurePosixPath(name).parts)
    resolved_root = staging_path.resolve(strict=False)
    if not target.resolve(strict=False).is_relative_to(resolved_root):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"member escapes the staging directory: {name}")
    return target


def _extract_file_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    target: Path,
    platform_name: str,
    hooks: PackageHooks,
) -> None:
    read_bytes = 0
    try:
        with archive.open(info) as source, target.open("wb") as destination:
            while True:
                hooks.check_control(WorkStage.EXTRACT)
                chunk = source.read(_EXTRACT_CHUNK_BYTES)
                if not chunk:
                    break
                read_bytes += len(chunk)
                if read_bytes > info.file_size:
                    raise PackageError(ErrorCode.INVALID_PACKAGE, f"member overruns its declared size: {info.filename}")
                written = destination.write(chunk)
                if written != len(chunk):
                    raise PackageError(ErrorCode.INVALID_PACKAGE, f"short write while extracting: {info.filename}")
    except (EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"member data is corrupt: {info.filename}: {exc}") from exc
    if read_bytes != info.file_size:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"member size mismatch after extraction: {info.filename}")
    if platform_name == "macos":
        unix_mode = (info.external_attr >> 16) & 0o777
        if unix_mode:
            target.chmod(unix_mode)


def _same_volume(first: Path, second: Path) -> bool:
    return os.stat(first).st_dev == os.stat(second).st_dev


__all__ = [
    "PackageArtifactInput",
    "PackageError",
    "PackageHooks",
    "PreparedRuntimePackage",
    "ZipPackageInspection",
    "assert_online_transfer_space",
    "prepare_runtime_package",
    "read_prepared_package",
    "validate_prepared_runtime_package",
    "write_prepared_package",
]
