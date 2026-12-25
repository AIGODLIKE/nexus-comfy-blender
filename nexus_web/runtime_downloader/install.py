"""Install-authorization wait, platform split, and file install result.

After the main process writes install_allowed, the worker deep-checks the
candidate current outside the install lock, waits for the lock without
blocking, rechecks current/usage inside it, and then runs the single shared
install transaction.  macOS and Windows only diverge in the final publish
hook (codesign verification); every earlier step is shared.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Literal

from ..contracts.availability import WebRuntimePackageStatus
from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.install import (
    PublicRuntimeInstallHooks,
    current_package_deep_usable,
    install_public_runtime_package,
    native_layout_for_public_runtime,
    remove_runtime_staging_path,
    validate_staged_public_runtime_package,
)
from ..runtime.availability.package.install_model import PublicRuntimeInstallError, read_install_pending_marker
from ..runtime.availability.package.inventory import inspect_runtime_versions, verified_installed_release
from ..runtime.availability.package.metadata import read_runtime_release, release_version_key
from ..runtime.availability.package.origin import (
    RuntimeOriginArtifact,
    RuntimeOriginError,
    RuntimeOriginIdentity,
    RuntimeOriginSource,
    new_runtime_origin,
    read_runtime_origin,
    write_runtime_origin,
)
from ..runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    resolve_current_runtime_package,
)
from ..runtime.availability.package.usage import legacy_helper_state_in_use, runtime_package_in_use
from .compatible_update import commit_compatible_update, compatible_update_pending, installed_runtime_matches_target
from .model import ErrorCode, HostRequirement, JobPurpose, JobSource, RuntimeArtifactTarget, WorkStage
from .prepared_package import (
    PackageError,
    PreparedRuntimePackage,
    filesystem_package_error,
    require_original_repair_identity,
)
from .update_model import compatibility_identity, identity_payload

_INSTALL_LOCK_WAIT_INTERVAL_SECONDS: Final = 0.5
_INSTALL_LOCK_POLL_SECONDS: Final = 0.1
COMPATIBLE_UPDATE_UNUSABLE_REASON: Final = "compatible_update_unusable"
COMPATIBLE_UPDATE_UNUSABLE_MESSAGE: Final = "current runtime is no longer usable for a compatible update"


@dataclass(frozen=True, slots=True)
class InstallHooks:
    """Control and reporting ports supplied by the worker for the install stage."""

    check_control: Callable[[WorkStage], None]
    report_stage: Callable[[WorkStage], None]
    report_lock_wait: Callable[[], None]
    report_commit_started: Callable[[], None]
    report_installed: Callable[[], None]
    sleep: Callable[[float], None]
    monotonic: Callable[[], float]


@dataclass(frozen=True, slots=True)
class _InstallContext:
    layout: PublicRuntimePackageLayout
    prepared: PreparedRuntimePackage
    transaction_id: str
    purpose: JobPurpose
    target: RuntimeArtifactTarget | None
    confirm_start: bool
    hooks: InstallHooks
    requirement: HostRequirement | None


def run_install_stage(
    *,
    layout: PublicRuntimePackageLayout,
    prepared: PreparedRuntimePackage,
    transaction_id: str,
    purpose: JobPurpose = JobPurpose.REPAIR,
    target: RuntimeArtifactTarget | None = None,
    confirm_start: bool = False,
    requirement: HostRequirement | None = None,
    hooks: InstallHooks,
) -> None:
    """Run the install transaction or skip it when current already became usable."""

    hooks.report_stage(WorkStage.INSTALL)
    context = _InstallContext(layout, prepared, transaction_id, purpose, target, confirm_start, hooks, requirement)
    pending = read_install_pending_marker(layout)
    if pending is not None:
        if pending.transaction_id != transaction_id or pending.new_package_id != prepared.package_id:
            raise PackageError(ErrorCode.INSTALL, "Recovery target does not match the original transaction")
        lock = _acquire_install_lock(layout, hooks)
        try:
            _run_shared_install_transaction(
                layout=layout, prepared=prepared, transaction_id=transaction_id, hooks=hooks
            )
            remove_runtime_staging_path(layout, prepared.staging_path)
        finally:
            lock.release()
        hooks.report_installed()
        return
    native_layout = native_layout_for_public_runtime(layout.platform_name, layout.arch)
    while True:
        observed_package_id = _available_package_id(layout)
        reusable_package_id = current_package_deep_usable(
            layout=layout,
            native_layout=native_layout,
            check_control=lambda: hooks.check_control(WorkStage.INSTALL),
        )
        install_lock = _acquire_install_lock(layout, hooks)
        try:
            outcome = _run_locked_install(
                context,
                observed_package_id=observed_package_id,
                reusable_package_id=reusable_package_id,
            )
        finally:
            install_lock.release()
        if outcome == "retry":
            continue
        if outcome == "satisfied":
            hooks.report_installed()
            return
        break
    hooks.report_installed()


def _run_locked_install(
    context: _InstallContext,
    *,
    observed_package_id: str | None,
    reusable_package_id: str | None,
) -> Literal["retry", "satisfied", "committed"]:
    layout = context.layout
    try:
        inventory = inspect_runtime_versions(layout)
        inventory.require_clear()
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        raise PackageError(ErrorCode.INSTALL, str(exc)) from exc
    if compatible_update_pending(layout):
        raise PackageError(ErrorCode.INSTALL, "another runtime update awaits confirmation or recovery")
    current_package_id = _available_package_id(layout)
    if current_package_id != observed_package_id:
        return "retry"
    if (
        reusable_package_id == current_package_id
        and reusable_package_id is not None
        and _current_satisfies_request(context, reusable_package_id)
    ):
        remove_runtime_staging_path(layout, context.prepared.staging_path)
        return "satisfied"
    if context.purpose is JobPurpose.REPAIR:
        # The transaction retires every managed version, even with an unreadable current pointer.
        for version_dir in inventory.managed:
            _require_safe_repair_release(layout, version_dir.name, context.prepared)
    _validate_install_candidate(
        layout=layout,
        prepared=context.prepared,
        purpose=context.purpose,
        target=context.target,
        current_package_id=current_package_id,
        reusable_package_id=reusable_package_id,
    )
    _commit_prepared_runtime(
        layout=layout,
        prepared=context.prepared,
        transaction_id=context.transaction_id,
        purpose=context.purpose,
        confirm_start=context.confirm_start,
        hooks=context.hooks,
    )
    return "committed"


def _current_satisfies_request(context: _InstallContext, package_id: str) -> bool:
    if context.purpose is not JobPurpose.REPAIR:
        return _target_already_installed(context.layout, package_id, context.target)
    require_original_repair_identity(context.layout, package_id, context.requirement)
    return True


def _validate_install_candidate(
    *,
    layout: PublicRuntimePackageLayout,
    prepared: PreparedRuntimePackage,
    purpose: JobPurpose,
    target: RuntimeArtifactTarget | None,
    current_package_id: str | None,
    reusable_package_id: str | None,
) -> None:
    if purpose is JobPurpose.COMPATIBLE_UPDATE:
        if target is None or not _prepared_matches_target(prepared, target):
            raise PackageError(ErrorCode.INVALID_PACKAGE, "compatible update target no longer matches")
        if prepared.source is not JobSource.ONLINE:
            raise PackageError(ErrorCode.INVALID_PACKAGE, "compatible update must use the locked online artifact")
        if reusable_package_id is None or current_package_id != reusable_package_id:
            raise PackageError(
                ErrorCode.INSTALL,
                COMPATIBLE_UPDATE_UNUSABLE_MESSAGE,
                reason=COMPATIBLE_UPDATE_UNUSABLE_REASON,
            )
        if not _current_accepts_compatible_update(layout, reusable_package_id, target):
            raise PackageError(ErrorCode.INSTALL, "current runtime release no longer accepts this compatible update")
    if runtime_package_in_use(layout) or legacy_helper_state_in_use():
        raise PackageError(
            ErrorCode.IN_USE,
            "the runtime package is in use by Web windows or another Blender instance",
        )


def _require_safe_repair_release(
    layout: PublicRuntimePackageLayout, current_package_id: str, prepared: PreparedRuntimePackage
) -> None:
    """Protect the shared release even when this host cannot start it."""
    try:
        origin = read_runtime_origin(layout, current_package_id)
    except (OSError, ValueError):
        origin = None
    if origin is not None and origin.zip_sha256 == prepared.zip_sha256:
        return
    try:
        current = verified_installed_release(layout, current_package_id)
    except (ValueError, RecursionError) as exc:
        raise PackageError(
            ErrorCode.INCOMPATIBLE,
            "Keeping shared runtime: its installed release cannot be verified. Choose the original ZIP "
            "or contact the maintainer.",
            reason="shared_release_unverified",
        ) from exc
    except OSError as exc:
        raise filesystem_package_error(exc, operation="read the installed runtime release") from exc
    if current is None:
        return
    try:
        candidate = read_runtime_release(prepared.staging_path / layout.package_leaf_name, layout.platform_name)
    except (OSError, ValueError) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "Cannot verify the selected runtime release") from exc
    if candidate is not None and release_version_key(candidate) > release_version_key(current):
        return
    raise PackageError(
        ErrorCode.INCOMPATIBLE,
        f"Keeping shared runtime {current}; repair requires its original ZIP or a newer release "
        f"(selected: {candidate or 'unknown'}).",
        reason="shared_release_protected",
    )


def _prepared_matches_target(prepared: PreparedRuntimePackage, target: RuntimeArtifactTarget) -> bool:
    if target.runtime_release_version is not None:
        from .prepared_package import top_root_for_platform

        try:
            release = read_runtime_release(
                prepared.staging_path / top_root_for_platform(prepared.identity.platform), prepared.identity.platform
            )
        except (OSError, ValueError):
            return False
        if release != target.runtime_release_version:
            return False
    return (
        prepared.zip_sha256,
        prepared.artifact_id,
        prepared.artifact_url,
        prepared.runtime_revision,
        prepared.nexus_web_ui_version,
        prepared.unpacked_size_bytes,
    ) == (
        target.sha256,
        target.artifact_id,
        target.url,
        target.runtime_revision,
        target.nexus_web_ui_version,
        target.unpacked_size_bytes,
    )


def _commit_prepared_runtime(
    *,
    layout: PublicRuntimePackageLayout,
    prepared: PreparedRuntimePackage,
    transaction_id: str,
    purpose: JobPurpose,
    confirm_start: bool,
    hooks: InstallHooks,
) -> None:
    if purpose is JobPurpose.COMPATIBLE_UPDATE or confirm_start:
        _run_compatible_update_transaction(
            layout=layout,
            prepared=prepared,
            transaction_id=transaction_id,
            hooks=hooks,
            allow_missing_current=confirm_start,
        )
        return
    _run_shared_install_transaction(
        layout=layout,
        prepared=prepared,
        transaction_id=transaction_id,
        hooks=hooks,
    )


def _target_already_installed(
    layout: PublicRuntimePackageLayout,
    package_id: str,
    target: RuntimeArtifactTarget | None,
) -> bool:
    if target is None:
        return False
    try:
        origin = read_runtime_origin(layout, package_id)
    except (OSError, RuntimeOriginError):
        return False
    return installed_runtime_matches_target(layout, origin, target)


def _current_accepts_compatible_update(
    layout: PublicRuntimePackageLayout,
    package_id: str,
    target: RuntimeArtifactTarget,
) -> bool:
    try:
        current_version = verified_installed_release(layout, package_id)
    except (OSError, ValueError):
        return False
    if current_version is not None and (
        target.runtime_release_version is None
        or release_version_key(target.runtime_release_version) <= release_version_key(current_version)
    ):
        return False
    try:
        origin = read_runtime_origin(layout, package_id)
    except (OSError, RuntimeOriginError):
        # The current package was deeply validated before taking this lock.
        # Missing provenance does not prevent an explicit compatible replacement.
        return True
    if origin.zip_sha256 == target.sha256:
        return False
    if origin.source is not RuntimeOriginSource.ONLINE_ZIP:
        return True
    if origin.artifact_id == target.artifact_id or origin.artifact_url == target.url:
        return False
    if compatibility_identity(origin) != compatibility_identity(target):
        return True
    return origin.runtime_revision is not None and origin.runtime_revision < target.runtime_revision


def _available_package_id(layout: PublicRuntimePackageLayout) -> str | None:
    resolution = resolve_current_runtime_package(layout)
    if resolution.status is WebRuntimePackageStatus.AVAILABLE:
        return resolution.package_id
    return None


def _acquire_install_lock(layout: PublicRuntimePackageLayout, hooks: InstallHooks) -> SystemFileLock:
    """Wait for the public install lock without losing control responsiveness."""

    lock = SystemFileLock(layout.lock_path, diagnostics={"pid": os.getpid(), "schema_version": 1})
    while True:
        if lock.acquire(blocking=False):
            return lock
        hooks.report_lock_wait()
        deadline = hooks.monotonic() + _INSTALL_LOCK_WAIT_INTERVAL_SECONDS
        while hooks.monotonic() < deadline:
            hooks.check_control(WorkStage.INSTALL)
            hooks.sleep(_INSTALL_LOCK_POLL_SECONDS)


def _run_shared_install_transaction(
    *,
    layout: PublicRuntimePackageLayout,
    prepared: PreparedRuntimePackage,
    transaction_id: str,
    hooks: InstallHooks,
) -> None:
    public_hooks = _public_install_hooks(layout=layout, prepared=prepared, hooks=hooks)
    try:
        install_public_runtime_package(
            layout=layout,
            staging_path=prepared.staging_path,
            transaction_id=transaction_id,
            package_id=prepared.package_id,
            runtime_version=prepared.source_version,
            hooks=public_hooks,
            lock_already_held=True,
        )
    except PublicRuntimeInstallError as exc:
        code = ErrorCode.IN_USE if exc.reason == "in_use" else ErrorCode.INSTALL
        raise PackageError(code, str(exc)) from exc
    except OSError as exc:
        raise filesystem_package_error(exc, operation="commit the runtime install") from exc


def _run_compatible_update_transaction(
    *,
    layout: PublicRuntimePackageLayout,
    prepared: PreparedRuntimePackage,
    transaction_id: str,
    hooks: InstallHooks,
    allow_missing_current: bool = False,
) -> None:
    try:
        commit_compatible_update(
            layout=layout,
            staging_path=prepared.staging_path,
            transaction_id=transaction_id,
            package_id=prepared.package_id,
            install_id=transaction_id,
            hooks=_public_install_hooks(layout=layout, prepared=prepared, hooks=hooks),
            allow_missing_current=allow_missing_current,
        )
    except PublicRuntimeInstallError as exc:
        raise PackageError(ErrorCode.INSTALL, str(exc)) from exc
    except OSError as exc:
        raise filesystem_package_error(exc, operation="commit the compatible runtime update") from exc


def _public_install_hooks(
    *,
    layout: PublicRuntimePackageLayout,
    prepared: PreparedRuntimePackage,
    hooks: InstallHooks,
) -> PublicRuntimeInstallHooks:
    native_layout = native_layout_for_public_runtime(layout.platform_name, layout.arch)
    origin = new_runtime_origin(
        package_id=prepared.package_id,
        identity=RuntimeOriginIdentity(**identity_payload(prepared.identity)),
        source=(
            RuntimeOriginSource.ONLINE_ZIP if prepared.source is JobSource.ONLINE else RuntimeOriginSource.LOCAL_ZIP
        ),
        artifact=RuntimeOriginArtifact(
            artifact_id=prepared.artifact_id,
            artifact_url=prepared.artifact_url,
            manifest_source_key=prepared.manifest_source_key,
            zip_sha256=prepared.zip_sha256,
            runtime_revision=prepared.runtime_revision,
        ),
    )

    def write_origin(_version_dir: Path) -> None:
        try:
            if _version_dir != layout.version_dir(prepared.package_id):
                raise PublicRuntimeInstallError(
                    "Origin callback is bound to another package", reason="transaction_conflict"
                )
            if (_version_dir / "origin.json").exists():
                existing = read_runtime_origin(layout, prepared.package_id)
                if replace(origin, installed_at_unix_ms=existing.installed_at_unix_ms) != existing:
                    raise PublicRuntimeInstallError(
                        "Published origin conflicts with the original source", reason="transaction_conflict"
                    )
                return
            write_runtime_origin(layout, origin)
        except (OSError, RuntimeOriginError) as exc:
            raise PublicRuntimeInstallError(f"runtime origin record could not be published: {exc}") from exc

    return PublicRuntimeInstallHooks(
        validate_staged_package=lambda package_root: validate_staged_public_runtime_package(
            native_layout=native_layout,
            package_root=package_root,
            check_control=lambda: hooks.check_control(WorkStage.INSTALL),
        ),
        prepare_published_package=_published_package_hook(layout.platform_name),
        prepare_version_metadata=write_origin,
        on_commit_started=hooks.report_commit_started,
    )


def _published_package_hook(platform_name: str) -> Callable[[Path], None] | None:
    if platform_name == "macos":
        return _verify_macos_codesign
    return None


def _verify_macos_codesign(package_root: Path) -> None:
    """Verify the published macOS runtime signature at its permanent path."""

    from ..runtime.availability.package.macos_build_proof import MacOSBuildProofError, verify_macos_build_signature

    try:
        verify_macos_build_signature(package_root)
    except MacOSBuildProofError as exc:
        raise PublicRuntimeInstallError(str(exc)) from exc


__all__ = [
    "COMPATIBLE_UPDATE_UNUSABLE_MESSAGE",
    "COMPATIBLE_UPDATE_UNUSABLE_REASON",
    "InstallHooks",
    "run_install_stage",
]
