"""Bind worker recovery and task cleanup to their original disk transaction."""

from __future__ import annotations

from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.install import public_runtime_layout, remove_runtime_staging_path
from ..runtime.availability.package.install_model import (
    InstallPendingMarker,
    PublicRuntimeInstallError,
    read_install_pending_marker,
)
from ..runtime.availability.package.origin import RuntimeOriginSource, read_runtime_origin
from ..runtime.availability.package.public_runtime import PublicRuntimePackageLayout
from .compatible_update import read_compatible_update_marker, rollback_transaction_path
from .controller_contracts import DownloaderError
from .model import (
    ErrorCode,
    HostRequirement,
    JobFileError,
    JobPaths,
    JobPurpose,
    JobRequest,
    JobSource,
    read_job_request,
)
from .prepared_package import PackageError, PreparedRuntimePackage, _load_tree_identity, read_prepared_package
from .update_model import accepts_artifact, compatibility_identity


def recover_transaction_package(
    request: JobRequest, paths: JobPaths, layout: PublicRuntimePackageLayout
) -> PreparedRuntimePackage | None:
    """Read original facts before looking for a ZIP or a fresh manifest."""
    if read_compatible_update_marker(layout) is not None:
        raise PackageError(ErrorCode.INSTALL, "A startup-confirmed transaction still needs its owner to recover it")
    pending = read_install_pending_marker(layout)
    if pending is None:
        return None
    if pending.transaction_id != request.job_id:
        raise PackageError(ErrorCode.INSTALL, "Another runtime transaction must finish before this request")
    prepared = None
    if paths.prepared_path.is_file():
        try:
            prepared = read_prepared_package(paths.prepared_path)
        except PackageError:
            prepared = None
    if prepared is not None:
        if prepared.package_id != pending.new_package_id:
            prepared = None
    if prepared is None:
        prepared = _published_prepared(layout, pending)
    if (
        not accepts_artifact(request.identity, prepared.identity)
        or prepared.source is not request.source
        or prepared.staging_path != layout.staging_path(request.job_id)
    ):
        raise PackageError(ErrorCode.INSTALL, "Original prepared facts do not match the recovering request")
    return prepared


def _published_prepared(layout: PublicRuntimePackageLayout, pending: InstallPendingMarker) -> PreparedRuntimePackage:
    origin = read_runtime_origin(layout, pending.new_package_id)
    if origin.zip_sha256 is None or origin.source not in {
        RuntimeOriginSource.ONLINE_ZIP,
        RuntimeOriginSource.LOCAL_ZIP,
    }:
        raise PackageError(ErrorCode.INSTALL, "The original installation source cannot be proved")
    root = layout.package_root(pending.new_package_id)
    identity, framework, source_version = _load_tree_identity(root, layout.platform_name)
    return PreparedRuntimePackage(
        package_id=pending.new_package_id,
        staging_path=layout.staging_path(pending.transaction_id),
        identity=identity,
        source_version=source_version,
        nexus_web_ui_version=framework,
        unpacked_size_bytes=max(1, sum(path.stat().st_size for path in root.rglob("*") if path.is_file())),
        zip_sha256=origin.zip_sha256,
        source=JobSource.ONLINE if origin.source is RuntimeOriginSource.ONLINE_ZIP else JobSource.LOCAL,
        artifact_id=origin.artifact_id,
        artifact_url=origin.artifact_url,
        manifest_source_key=origin.manifest_source_key,
        runtime_revision=origin.runtime_revision,
    )


def cleanup_job_material(identity: HostRequirement, paths: JobPaths) -> None:
    """Discard temporary material only after its public references are gone."""
    layout = public_runtime_layout(identity.platform, identity.arch)
    if not layout.root.exists():
        return
    job_id = paths.job_dir.name
    with SystemFileLock(layout.lock_path):
        assert_job_unreferenced(identity, job_id)
        if identity.platform == "windows":
            _retire_empty_windows_setup(layout, paths, identity)
        remove_runtime_staging_path(layout, layout.staging_path(job_id))


def _retire_empty_windows_setup(layout: PublicRuntimePackageLayout, paths: JobPaths, identity: HostRequirement) -> None:
    """Older workers could create a rollback directory before their first recovery marker."""
    job_id = paths.job_dir.name
    try:
        root = rollback_transaction_path(layout, job_id)
        if not root.is_dir() or any(root.iterdir()):
            return
        request = read_job_request(paths.request_path)
        prepared = read_prepared_package(paths.prepared_path)
    except (FileNotFoundError, JobFileError, PackageError, PublicRuntimeInstallError):
        return
    if (
        request.job_id == job_id
        and request.purpose is JobPurpose.COMPATIBLE_UPDATE
        and request.target is not None
        and accepts_artifact(request.identity, prepared.identity)
        and accepts_artifact(identity, prepared.identity)
        and prepared.identity == compatibility_identity(request.target)
        and prepared.zip_sha256 == request.target.sha256
        and prepared.staging_path == layout.staging_path(job_id)
    ):
        root.rmdir()


def job_has_pending_transaction(identity: HostRequirement, job_id: str) -> bool:
    layout = public_runtime_layout(identity.platform, identity.arch)
    pending = read_install_pending_marker(layout)
    update = read_compatible_update_marker(layout)
    return (pending is not None and pending.transaction_id == job_id) or (
        update is not None and update.transaction_id == job_id
    )


def assert_job_unreferenced(identity: HostRequirement, job_id: str) -> None:
    if job_has_pending_transaction(identity, job_id):
        raise DownloaderError(
            "The runtime transaction still references this job; recovery must finish first",
            reason="transaction_conflict",
        )


def cleanup_failed_preparation(identity: HostRequirement, job_id: str) -> None:
    layout = public_runtime_layout(identity.platform, identity.arch)
    if read_install_pending_marker(layout) is None and read_compatible_update_marker(layout) is None:
        remove_runtime_staging_path(layout, layout.staging_path(job_id))


def local_recovery_material(request: JobRequest, paths: JobPaths) -> bool:
    layout = public_runtime_layout(request.identity.platform, request.identity.arch)
    pending = read_install_pending_marker(layout)
    if pending is not None and pending.transaction_id == request.job_id:
        return layout.package_root(pending.new_package_id).is_dir() or layout.staging_path(request.job_id).is_dir()
    if not paths.prepared_path.is_file():
        return False
    try:
        prepared = read_prepared_package(paths.prepared_path)
    except PackageError:
        return False
    return prepared.staging_path == layout.staging_path(request.job_id) and prepared.staging_path.is_dir()
