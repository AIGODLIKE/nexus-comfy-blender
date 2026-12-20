"""Publish Windows native runtime artifacts as one compensating transaction."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from nexus_web.build_scripts.generators.release_version import ReleaseVersionError, assert_release_version_current
from nexus_web.build_scripts.windows.build_identity import (
    WindowsExternalInputIdentity,
    WindowsSourceIdentity,
)
from nexus_web.build_scripts.windows.build_proof import validate_windows_build_proof_for_publication
from nexus_web.build_scripts.windows.defender import (
    scan_resolver_with_windows_defender as _scan_resolver_with_windows_defender,
)
from nexus_web.build_scripts.windows.defender import (
    update_windows_defender_signatures as _update_windows_defender_signatures,
)
from nexus_web.build_scripts.windows.process_check import assert_windows_runtime_processes_stopped
from nexus_web.build_scripts.windows.runtime_recovery import (
    _atomic_replace_file,
    _clear_transaction_snapshot,
    _create_rollback_snapshot,
    _FileSnapshot,
    _finish_retained_runtime,
    _frozen_staged_file_map,
    _load_file_snapshots,
    _restore_file_snapshot,
    _retain_previous_runtime,
    _set_transaction_phase,
    _staged_hashes,
    recover_windows_runtime_transaction,
)
from nexus_web.native.abi import BridgeManifestError, load_bridge_manifest
from nexus_web.native.platforms import NativeBridgePlatform
from nexus_web.runtime.availability.package.file_lock import SystemFileLock
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.install import (
    publish_prepared_runtime_package,
    stage_runtime_package_source,
    validate_staged_public_runtime_package,
)
from nexus_web.runtime.availability.package.install_model import (
    PublicRuntimeInstallError,
    PublicRuntimeInstallResult,
    read_install_pending_marker,
)
from nexus_web.runtime.availability.package.inventory import inspect_runtime_versions
from nexus_web.runtime.availability.package.origin import write_development_runtime_origin
from nexus_web.runtime.availability.package.ownership import own_runtime_transaction
from nexus_web.runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    atomic_write_json,
    read_current_pointer,
    write_current_pointer,
)
from nexus_web.runtime.availability.package.usage import legacy_helper_state_in_use, runtime_package_in_use
from nexus_web.runtime.availability.package.versions import (
    remove_inactive_runtime_versions,
    remove_inactive_runtime_versions_before_install,
)
from nexus_web.runtime.availability.package.windows import (
    load_windows_runtime_identity,
    runtime_identity_path,
    validate_windows_runtime_package_deep,
)
from nexus_web.runtime.availability.package.windows_build_proof import (
    WindowsBuildProofError,
    validate_windows_runtime_build_proof,
)
from nexus_web.runtime_downloader.compatible_update import compatible_update_pending
from nexus_web.runtime_downloader.job_runtime import assert_no_locked_downloader_jobs, worker_lock_held
from nexus_web.runtime_downloader.model import default_jobs_root

ConfigName = Literal["Debug", "Release"]
WindowsPublishCheckpoint = Literal[
    "runtime_published",
    "bridge_committed",
    "bridge_manifest_committed",
    "bridge_proof_committed",
    "resolver_committed",
    "current_committed",
    "identity_verified",
]
CheckpointHook = Callable[[WindowsPublishCheckpoint], None]


@dataclass(frozen=True, slots=True)
class WindowsPublishTargets:
    """Mutable active files committed by the Windows publish transaction."""

    bridge: Path
    bridge_manifest: Path
    resolver: Path


@dataclass(frozen=True, slots=True)
class WindowsFrameworkDelivery:
    source: Path
    target: Path
    paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WindowsPublishStage:
    """Validated non-active artifacts prepared for one Windows publication."""

    runtime_root: Path
    bridge: Path
    bridge_manifest: Path
    resolver: Path
    framework: WindowsFrameworkDelivery | None = None
    confirm_runtime: Callable[[Path], None] | None = None


@dataclass(frozen=True, slots=True)
class WindowsPublishResult:
    """Committed Windows runtime identity and retained transaction snapshot."""

    package_id: str
    package_root: Path
    rollback_root: Path


@dataclass(frozen=True, slots=True)
class _WindowsPublishContext:
    config: ConfigName
    source_identity: WindowsSourceIdentity
    external_inputs: tuple[WindowsExternalInputIdentity, ...]
    native_layout: NativeBridgePlatform
    layout: PublicRuntimePackageLayout
    stage: WindowsPublishStage
    targets: WindowsPublishTargets
    rollback_parent: Path
    checkpoint_hook: CheckpointHook | None


def validate_windows_publish_stage(
    *,
    native_layout: NativeBridgePlatform,
    source_identity: WindowsSourceIdentity,
    external_inputs: tuple[WindowsExternalInputIdentity, ...],
    runtime_root: Path,
    bridge: Path,
    bridge_manifest: Path,
    resolver: Path,
) -> None:
    """Deep-validate all staged artifacts before the active identity is touched."""

    try:
        release_version = assert_release_version_current().text
    except ReleaseVersionError as exc:
        raise PublicRuntimeInstallError(str(exc)) from exc

    if not validate_staged_public_runtime_package(native_layout=native_layout, package_root=runtime_root):
        raise PublicRuntimeInstallError("Staged Windows runtime package validation failed.")
    identity = load_windows_runtime_identity(runtime_identity_path(runtime_root))
    if identity.nexus_web_ui_version != release_version:
        raise PublicRuntimeInstallError("Staged Windows runtime release version does not match blender_manifest.toml.")
    if identity.built_from_commit != source_identity.label:
        raise PublicRuntimeInstallError("Staged Windows Helper does not carry the frozen source identity.")
    try:
        validate_windows_build_proof_for_publication(
            runtime_root,
            source_identity=source_identity,
            external_inputs=external_inputs,
            built_at_utc=identity.built_at_utc,
        )
    except WindowsBuildProofError as exc:
        raise PublicRuntimeInstallError(f"Staged Windows Helper build proof is invalid: {exc}") from exc
    validate_windows_runtime_package_deep(runtime_root, identity)
    try:
        manifest = load_bridge_manifest(bridge_manifest)
    except BridgeManifestError as exc:
        raise PublicRuntimeInstallError(f"Staged Windows bridge manifest is invalid: {exc}") from exc
    expected_manifest_identity = (
        native_layout.platform_name,
        native_layout.arch,
        native_layout.bridge_filename,
        native_layout.bridge_abi,
    )
    observed_manifest_identity = (
        manifest.platform,
        manifest.arch,
        manifest.bridge_filename,
        manifest.bridge_abi,
    )
    if observed_manifest_identity != expected_manifest_identity:
        raise PublicRuntimeInstallError("Staged bridge manifest does not describe the Windows x64 bridge target.")
    if not bridge.is_file() or manifest.sha256 != sha256_file(bridge):
        raise PublicRuntimeInstallError("Staged Windows bridge hash does not match its manifest.")
    from nexus_web.build_scripts.windows.bridge_build_proof import validate_bridge_delivery

    try:
        validate_bridge_delivery(bridge, repo_root=Path(__file__).resolve().parents[3])
    except ValueError as exc:
        raise PublicRuntimeInstallError("Staged Windows bridge provenance is invalid: " + str(exc)) from exc
    if not resolver.is_file():
        raise PublicRuntimeInstallError("Staged Windows PDB resolver is missing.")


def _validate_framework_delivery(stage: WindowsPublishStage) -> None:
    framework = stage.framework
    if framework is not None:
        from nexus_web.build_scripts.delivery.framework_update import _content_identity, _inventory, _target
        from nexus_web.build_scripts.generators.provider_build import check_build

        if stage.confirm_runtime is None:
            raise PublicRuntimeInstallError(
                "Combined Windows delivery needs source, destination and execution confirmation."
            )
        check_build(framework.source)
        _content_identity(framework.target)
        before, after = _inventory(framework.target, framework.paths), _inventory(framework.source, framework.paths)
        if {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)} != set(
            framework.paths
        ):
            raise PublicRuntimeInstallError("Framework differences do not match the exact delivery list.")
        for name in framework.paths:
            if not _target(framework.source, name).is_file():
                raise PublicRuntimeInstallError("Windows maintenance cannot delete framework files.")
            _target(framework.target, name)


def publish_windows_runtime_transaction(
    *,
    config: ConfigName,
    source_identity: WindowsSourceIdentity,
    external_inputs: tuple[WindowsExternalInputIdentity, ...],
    native_layout: NativeBridgePlatform,
    layout: PublicRuntimePackageLayout,
    stage: WindowsPublishStage,
    targets: WindowsPublishTargets,
    rollback_parent: Path,
    checkpoint_hook: CheckpointHook | None = None,
    verify_processes_stopped: bool = True,
) -> WindowsPublishResult:
    """Publish Helper, bridge, resolver, and current.json with compensation."""

    if (rollback_parent / "active.json").exists():
        raise PublicRuntimeInstallError("Recover the original Windows maintenance transaction first.")
    with own_runtime_transaction(layout):
        if (
            assert_no_locked_downloader_jobs(
                default_jobs_root(), excluding=None, worker_alive=lambda _job_id, paths: worker_lock_held(paths)
            )
            is not None
        ):
            raise PublicRuntimeInstallError("A downloader worker is still running", reason="in_use")
        if not external_inputs:
            raise PublicRuntimeInstallError("Windows native external input identity is empty.")
        validate_windows_publish_stage(
            native_layout=native_layout,
            source_identity=source_identity,
            external_inputs=external_inputs,
            runtime_root=stage.runtime_root,
            bridge=stage.bridge,
            bridge_manifest=stage.bridge_manifest,
            resolver=stage.resolver,
        )
        if verify_processes_stopped:
            assert_windows_runtime_processes_stopped()

        context = _WindowsPublishContext(
            config=config,
            source_identity=source_identity,
            external_inputs=external_inputs,
            native_layout=native_layout,
            layout=layout,
            stage=stage,
            targets=targets,
            rollback_parent=rollback_parent,
            checkpoint_hook=checkpoint_hook,
        )
        with SystemFileLock(layout.lock_path) as install_lock:
            if runtime_package_in_use(layout) or legacy_helper_state_in_use():
                raise PublicRuntimeInstallError("The runtime is still in use", reason="in_use")
            if read_install_pending_marker(layout) is not None or compatible_update_pending(layout):
                raise PublicRuntimeInstallError(
                    "Recover the original installation first", reason="transaction_conflict"
                )
            inspect_runtime_versions(layout).require_clear()
            if verify_processes_stopped:
                assert_windows_runtime_processes_stopped()
            validate_windows_publish_stage(
                native_layout=native_layout,
                source_identity=source_identity,
                external_inputs=external_inputs,
                runtime_root=stage.runtime_root,
                bridge=stage.bridge,
                bridge_manifest=stage.bridge_manifest,
                resolver=stage.resolver,
            )
            _validate_framework_delivery(stage)
            return _publish_windows_runtime_locked(context, install_lock)


def _publish_windows_runtime_locked(
    context: _WindowsPublishContext, install_lock: SystemFileLock
) -> WindowsPublishResult:
    files = _active_file_map(context)
    staged_files = _staged_file_map(context.stage)
    if context.stage.framework is not None:
        staged_files.update(
            {"framework/" + name: context.stage.framework.source / name for name in context.stage.framework.paths}
        )
    snapshot_root = _create_rollback_snapshot(
        rollback_parent=context.rollback_parent,
        files=files,
        staged_files=staged_files,
        staged_runtime_root=context.stage.runtime_root,
        source_identity=context.source_identity,
        external_inputs=context.external_inputs,
    )
    frozen_staged_files = _frozen_staged_file_map(snapshot_root)
    staged_hashes = _staged_hashes(snapshot_root)
    validate_windows_publish_stage(
        native_layout=context.native_layout,
        source_identity=context.source_identity,
        external_inputs=context.external_inputs,
        runtime_root=context.stage.runtime_root,
        bridge=frozen_staged_files["bridge"],
        bridge_manifest=frozen_staged_files["bridge_manifest"],
        resolver=frozen_staged_files["resolver"],
    )
    atomic_write_json(
        context.rollback_parent / "active.json", {"snapshot": str(snapshot_root), "layout": str(context.layout.root)}
    )
    _set_transaction_phase(snapshot_root, "prepared")
    _update_windows_defender_signatures()
    _scan_resolver_with_windows_defender(frozen_staged_files["resolver"])
    snapshots = _load_file_snapshots(snapshot_root, files)
    published: PublicRuntimeInstallResult | None = None
    committed = False
    rollback_errors: list[str] = []
    try:
        try:
            published = _publish_staged_runtime(context, snapshot_root)
            _checkpoint(context.checkpoint_hook, "runtime_published")
            _commit_active_identity(
                context,
                published=published,
                staged_files=frozen_staged_files,
                staged_hashes=staged_hashes,
            )
            _set_transaction_phase(snapshot_root, "verifying")
            if context.stage.confirm_runtime is not None:
                _retain_previous_runtime(context.layout, snapshot_root, published.package_id)
            _confirm_published_runtime(context, published, install_lock)
            _set_transaction_phase(snapshot_root, "confirmed")
            committed = True
        finally:
            if not committed:
                rollback_errors = _rollback_transaction(
                    snapshots=snapshots,
                    published=published,
                    staged_files=frozen_staged_files,
                    staged_hashes=staged_hashes,
                    context=context,
                    snapshot_root=snapshot_root,
                )
    except (OSError, ValueError, RuntimeError) as exc:
        if not rollback_errors:
            _set_transaction_phase(snapshot_root, "rolled_back")
            _clear_transaction_snapshot(context.rollback_parent, snapshot_root)
        if rollback_errors:
            raise PublicRuntimeInstallError(
                f"Windows runtime publish failed ({exc}); rollback also failed: {'; '.join(rollback_errors)}"
            ) from exc
        raise PublicRuntimeInstallError(
            f"Windows runtime publish failed and the previous identity was restored: {exc}"
        ) from exc
    assert published is not None
    _finish_retained_runtime(context.layout, snapshot_root, restore=False)
    remove_inactive_runtime_versions(layout=context.layout, lock_already_held=True)
    _clear_transaction_snapshot(context.rollback_parent, snapshot_root)
    return WindowsPublishResult(
        package_id=published.package_id,
        package_root=published.package_root,
        rollback_root=snapshot_root,
    )


def _confirm_published_runtime(
    context: _WindowsPublishContext, published: PublicRuntimeInstallResult, install_lock: SystemFileLock
) -> None:
    if context.stage.framework is not None:
        from nexus_web.build_scripts.generators.provider_build import check_build

        check_build(context.stage.framework.target)
    if context.stage.confirm_runtime is not None:
        # The Blender probe needs the ordinary package usage lease.
        # The coordinator lock continues to exclude other installers.
        install_lock.release()
        try:
            context.stage.confirm_runtime(published.package_root)
        finally:
            install_lock.acquire()
    if read_current_pointer(context.layout).package_id != published.package_id:
        raise PublicRuntimeInstallError("Runtime pointer changed during execution confirmation.")


def _publish_staged_runtime(context: _WindowsPublishContext, snapshot_root: Path) -> PublicRuntimeInstallResult:
    from nexus_web.runtime.availability.package.public_runtime import (
        generate_runtime_install_id,
        generate_runtime_package_id,
    )

    remove_inactive_runtime_versions_before_install(context.layout)
    install_id = generate_runtime_install_id(context.layout)
    staging_path = context.layout.staging_path(install_id)
    package_id = generate_runtime_package_id(context.layout, runtime_version=f"local-{context.config.lower()}")
    _set_transaction_phase(snapshot_root, "applying", package_id=package_id, staging_path=str(staging_path))
    stage_runtime_package_source(
        layout=context.layout, source_package_root=context.stage.runtime_root, install_id=install_id
    )
    return publish_prepared_runtime_package(
        layout=context.layout,
        staging_path=staging_path,
        install_id=install_id,
        package_id=package_id,
        runtime_version=f"local-{context.config.lower()}",
        validate_staged_package=lambda package_root: validate_staged_public_runtime_package(
            native_layout=context.native_layout,
            package_root=package_root,
        ),
        prepare_version_metadata=lambda version_dir: write_development_runtime_origin(
            context.layout,
            package_id=version_dir.name,
        ),
        remove_staging_on_failure=True,
    )


def _commit_active_identity(
    context: _WindowsPublishContext,
    *,
    published: PublicRuntimeInstallResult,
    staged_files: dict[str, Path],
    staged_hashes: dict[str, str],
) -> None:
    for checkpoint, label, target in (
        ("bridge_committed", "bridge", context.targets.bridge),
        ("bridge_manifest_committed", "bridge_manifest", context.targets.bridge_manifest),
        ("bridge_proof_committed", "bridge_proof", context.targets.bridge.parent / "bridge.build-proof.json"),
        ("resolver_committed", "resolver", context.targets.resolver),
    ):
        _atomic_replace_file(staged_files[label], target)
        _checkpoint(context.checkpoint_hook, cast(WindowsPublishCheckpoint, checkpoint))
    for label, target in _active_file_map(context).items():
        if label.startswith("framework/"):
            _atomic_replace_file(staged_files[label], target)
            if sha256_file(target) != staged_hashes[label]:
                raise PublicRuntimeInstallError("Committed framework file differs from its frozen candidate.")
    write_current_pointer(context.layout, published.package_id)
    _checkpoint(context.checkpoint_hook, "current_committed")
    _assert_committed_identity(
        source_identity=context.source_identity,
        layout=context.layout,
        published=published,
        targets=context.targets,
        staged_hashes=staged_hashes,
    )
    _scan_resolver_with_windows_defender(context.targets.resolver)
    _checkpoint(context.checkpoint_hook, "identity_verified")


def _active_file_map(context: _WindowsPublishContext) -> dict[str, Path]:
    files = {
        "bridge": context.targets.bridge,
        "bridge_manifest": context.targets.bridge_manifest,
        "bridge_proof": context.targets.bridge.parent / "bridge.build-proof.json",
        "resolver": context.targets.resolver,
        "current": context.layout.current_pointer_path,
    }

    if context.stage.framework is not None:
        files.update(
            {"framework/" + name: context.stage.framework.target / name for name in context.stage.framework.paths}
        )
    return files


def _staged_file_map(stage: WindowsPublishStage) -> dict[str, Path]:
    return {
        "bridge": stage.bridge,
        "bridge_manifest": stage.bridge_manifest,
        "bridge_proof": stage.bridge.parent / "bridge.build-proof.json",
        "resolver": stage.resolver,
    }


def _rollback_transaction(
    *,
    snapshots: dict[str, _FileSnapshot],
    published: PublicRuntimeInstallResult | None,
    staged_files: dict[str, Path],
    staged_hashes: dict[str, str],
    context: _WindowsPublishContext,
    snapshot_root: Path,
) -> list[str]:
    errors: list[str] = []
    try:
        _finish_retained_runtime(context.layout, snapshot_root, restore=True)
    except (OSError, PublicRuntimeInstallError) as exc:
        errors.append(f"restore previous runtime: {exc}")
    for label in snapshots:
        if label == "current":
            continue
        try:
            _restore_file_snapshot(snapshots[label])
        except (OSError, PublicRuntimeInstallError) as exc:
            errors.append(f"restore {label}: {exc}")
    if not errors:
        try:
            _restore_file_snapshot(snapshots["current"])
        except (OSError, PublicRuntimeInstallError) as exc:
            errors.append(f"restore current: {exc}")
    if not errors:
        if published is not None:
            try:
                if published.version_dir.exists():
                    shutil.rmtree(published.version_dir)
            except OSError as exc:
                errors.append(f"remove unpublished runtime package: {exc}")
        return errors

    if published is None:
        try:
            _restore_file_snapshot(snapshots["current"])
        except (OSError, PublicRuntimeInstallError) as exc:
            errors.append(f"restore current after active restore failure: {exc}")
        return errors

    forward_errors = _fail_forward_transaction(
        published=published,
        staged_files=staged_files,
        staged_hashes=staged_hashes,
        context=context,
    )
    if forward_errors:
        errors.extend(forward_errors)
    else:
        errors.append("rollback could not restore the previous identity; a complete new identity was preserved")
    return errors


def _fail_forward_transaction(
    *,
    published: PublicRuntimeInstallResult,
    staged_files: dict[str, Path],
    staged_hashes: dict[str, str],
    context: _WindowsPublishContext,
) -> list[str]:
    errors: list[str] = []
    for label, target in _active_file_map(context).items():
        if label == "current":
            continue
        try:
            _atomic_replace_file(staged_files[label], target)
        except (OSError, PublicRuntimeInstallError) as exc:
            errors.append(f"forward restore {label}: {exc}")
    try:
        write_current_pointer(context.layout, published.package_id)
    except (OSError, PublicRuntimeInstallError) as exc:
        errors.append(f"forward restore current: {exc}")
    if errors:
        return errors
    try:
        _assert_committed_identity(
            source_identity=context.source_identity,
            layout=context.layout,
            published=published,
            targets=context.targets,
            staged_hashes=staged_hashes,
        )
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        errors.append(f"verify forward-restored identity: {exc}")
    return errors


def _assert_committed_identity(
    *,
    source_identity: WindowsSourceIdentity,
    layout: PublicRuntimePackageLayout,
    published: PublicRuntimeInstallResult,
    targets: WindowsPublishTargets,
    staged_hashes: dict[str, str],
) -> None:
    if read_current_pointer(layout).package_id != published.package_id:
        raise PublicRuntimeInstallError("current.json did not commit the new Windows runtime package.")
    identity = load_windows_runtime_identity(runtime_identity_path(published.package_root))
    try:
        release_version = assert_release_version_current().text
    except ReleaseVersionError as exc:
        raise PublicRuntimeInstallError(str(exc)) from exc
    if identity.nexus_web_ui_version != release_version:
        raise PublicRuntimeInstallError(
            "Committed Windows runtime release version does not match blender_manifest.toml."
        )
    if identity.built_from_commit != source_identity.label:
        raise PublicRuntimeInstallError("Committed Windows Helper source identity does not match the frozen build.")
    try:
        proof = validate_windows_runtime_build_proof(published.package_root)
    except WindowsBuildProofError as exc:
        raise PublicRuntimeInstallError(f"Committed Windows Helper build proof is invalid: {exc}") from exc
    if proof.source_identity != identity.built_from_commit or proof.built_at_utc != identity.built_at_utc:
        raise PublicRuntimeInstallError("Committed Windows build proof does not match the runtime identity.")
    validate_windows_runtime_package_deep(published.package_root, identity)
    manifest = load_bridge_manifest(targets.bridge_manifest)
    if manifest.sha256 != sha256_file(targets.bridge):
        raise PublicRuntimeInstallError("Committed Windows bridge manifest does not match the bridge DLL.")
    active_files = {
        "bridge": targets.bridge,
        "bridge_manifest": targets.bridge_manifest,
        "bridge_proof": targets.bridge.parent / "bridge.build-proof.json",
        "resolver": targets.resolver,
    }
    for label, target in active_files.items():
        if sha256_file(target) != staged_hashes[label]:
            raise PublicRuntimeInstallError(f"Committed Windows artifact does not match its staged source: {label}")


def _checkpoint(hook: CheckpointHook | None, checkpoint: WindowsPublishCheckpoint) -> None:
    if hook is not None:
        hook(checkpoint)


__all__ = [
    "WindowsPublishResult",
    "WindowsPublishStage",
    "WindowsFrameworkDelivery",
    "recover_windows_runtime_transaction",
    "WindowsPublishTargets",
    "assert_windows_runtime_processes_stopped",
    "publish_windows_runtime_transaction",
    "validate_windows_publish_stage",
]
