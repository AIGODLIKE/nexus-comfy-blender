"""Durable input selected under the job's worker lock."""

from __future__ import annotations

import json
import stat
from collections.abc import Mapping
from pathlib import Path

from ..contracts.json import JSONScalar, is_object_mapping
from ..runtime.availability.package.inventory import verified_installed_release
from ..runtime.availability.package.metadata import read_runtime_release
from ..runtime.availability.package.origin import RuntimeOriginSource, RuntimePackageOrigin
from ..runtime.availability.package.public_runtime import PublicRuntimePackageLayout
from .model import ErrorCode, JobPaths, JobRequest, RuntimeArtifactTarget, write_json_text_atomic
from .prepared_package import PackageError, PreparedRuntimePackage, filesystem_package_error
from .transfer import (
    RemoteArtifact,
    RuntimeManifest,
    TransferError,
    runtime_artifact_target,
    select_artifact,
    source_key_for_manifest_url,
    strict_pairs,
)
from .update_model import compatibility_identity, parse_target, target_payload


def _read(path: Path) -> object:
    with path.open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError("selection record exceeds its size limit")
    return json.loads(data, object_pairs_hook=strict_pairs)


def _pinned(paths: JobPaths) -> Mapping[object, object] | None:
    path = paths.job_dir / "selection.json"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("selection must be a regular file")
        record = _read(path)
        if not is_object_mapping(record):
            raise ValueError("selection must be an object")
        return record
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError, TransferError) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "The original selection cannot be read") from exc


def _selection(request: JobRequest, payload: object) -> dict[str, object]:
    return {"job_id": request.job_id, "source": request.manifest_url or request.local_zip_path, "selection": payload}


def remember_selection(request: JobRequest, paths: JobPaths, selection: str | RuntimeArtifactTarget) -> None:
    payload: str | dict[str, JSONScalar] = selection if isinstance(selection, str) else target_payload(selection)
    expected = _selection(request, payload)
    existing = _pinned(paths)
    if existing is None:
        try:
            write_json_text_atomic(paths.job_dir / "selection.json", json.dumps(expected), durable=True)
        except OSError as exc:
            raise filesystem_package_error(exc, operation="save the selected runtime") from exc
    elif existing != expected:
        raise PackageError(ErrorCode.TARGET_CHANGED, "Selected runtime package changed; a new selection is required")


def select_job_artifact(request: JobRequest, paths: JobPaths, manifest: RuntimeManifest) -> RemoteArtifact:
    try:
        artifact = select_artifact(manifest, request.identity)
    except TransferError as exc:
        if exc.code in (ErrorCode.NO_PACKAGE, ErrorCode.INCOMPATIBLE) and (
            request.target is not None or _pinned(paths) is not None
        ):
            raise TransferError(ErrorCode.TARGET_CHANGED, "The selected runtime is no longer available") from exc
        raise
    target = runtime_artifact_target(artifact)
    if request.target is not None and request.target != target:
        raise TransferError(ErrorCode.TARGET_CHANGED, "The accepted runtime changed before download")
    remember_selection(request, paths, target)
    return artifact


def check_prepared_selection(
    request: JobRequest, paths: JobPaths, prepared: PreparedRuntimePackage, layout: PublicRuntimePackageLayout
) -> None:
    source_key = None if request.manifest_url is None else source_key_for_manifest_url(request.manifest_url)
    if source_key != prepared.manifest_source_key:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared runtime manifest source no longer matches this job")
    target = _prepared_target(request, paths, prepared)
    if target is None:
        return
    _check_selected_release(layout, prepared, target)
    if (
        target.sha256 != prepared.zip_sha256
        or target.artifact_id != prepared.artifact_id
        or target.url != prepared.artifact_url
        or target.runtime_revision != prepared.runtime_revision
        or target.nexus_web_ui_version != prepared.nexus_web_ui_version
        or compatibility_identity(target) != prepared.identity
    ):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "Prepared component differs from the accepted target")


def _check_selected_release(
    layout: PublicRuntimePackageLayout, prepared: PreparedRuntimePackage, target: RuntimeArtifactTarget
) -> None:
    if target.runtime_release_version is None:
        return
    root = prepared.staging_path / layout.package_leaf_name
    if not root.exists():
        root = layout.package_root(prepared.package_id)
    try:
        release = read_runtime_release(root, prepared.identity.platform)
    except (OSError, ValueError) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "Prepared component release cannot be verified") from exc
    if release != target.runtime_release_version:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "Prepared component release differs from the accepted target")


def _prepared_target(
    request: JobRequest, paths: JobPaths, prepared: PreparedRuntimePackage
) -> RuntimeArtifactTarget | None:
    pinned = _pinned(paths)
    if pinned is None:
        return request.target
    if pinned != _selection(request, pinned.get("selection")):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "Prepared selection belongs to another job or source")
    selection = pinned["selection"]
    if request.manifest_url is None:
        if selection != prepared.zip_sha256:
            raise PackageError(ErrorCode.INVALID_PACKAGE, "Prepared ZIP differs from the selected local file")
        return None
    recorded = parse_target(selection, error=lambda field: PackageError(ErrorCode.INVALID_PACKAGE, field))
    if recorded is None or request.target is not None and request.target != recorded:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "The saved target differs from the accepted update")
    return recorded


def installed_runtime_matches_target(
    layout: PublicRuntimePackageLayout, origin: RuntimePackageOrigin, target: RuntimeArtifactTarget
) -> bool:
    if not runtime_origin_matches_target(origin, target):
        return False
    try:
        release = verified_installed_release(layout, origin.package_id)
    except (OSError, ValueError):
        return False
    return target.runtime_release_version is None or release == target.runtime_release_version


def runtime_origin_matches_target(origin: RuntimePackageOrigin, target: RuntimeArtifactTarget) -> bool:
    """Match a verified local ZIP or a complete online release to the target."""
    if compatibility_identity(origin) != compatibility_identity(target) or origin.zip_sha256 != target.sha256:
        return False
    if origin.source is RuntimeOriginSource.LOCAL_ZIP:
        return True
    return (
        origin.source is RuntimeOriginSource.ONLINE_ZIP
        and origin.artifact_id == target.artifact_id
        and origin.artifact_url == target.url
        and origin.runtime_revision == target.runtime_revision
    )
