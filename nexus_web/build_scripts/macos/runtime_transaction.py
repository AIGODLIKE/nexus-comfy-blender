# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Confirm macOS maintainer delivery through the shared durable update transaction."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from nexus_web.build_scripts.generators.release_version import ReleaseVersionError, assert_release_version_current
from nexus_web.build_scripts.macos.bridge_delivery import BRIDGE_PROOF_FILENAME
from nexus_web.build_scripts.macos.build_proof import validate_macos_proof_source
from nexus_web.contracts.availability import WebRuntimePackageStatus
from nexus_web.identity.runtime import MACOS_FRAME_BROKER_EXECUTABLE_NAME, RUNTIME_NAME
from nexus_web.native.abi import BRIDGE_MANIFEST_FILENAME, load_bridge_manifest
from nexus_web.native.platforms import current_native_bridge_platform
from nexus_web.runtime.availability.package.file_lock import SystemFileLock
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.install import (
    PublicRuntimeInstallHooks,
    public_runtime_layout,
    remove_runtime_staging_path,
    stage_runtime_package_source,
    validate_staged_public_runtime_package,
)
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError
from nexus_web.runtime.availability.package.inventory import inspect_runtime_versions
from nexus_web.runtime.availability.package.macos import (
    load_macos_runtime_identity,
    macos_runtime_identity_path,
    validate_macos_runtime_package,
)
from nexus_web.runtime.availability.package.macos_build_proof import (
    verify_macos_build_signature,
)
from nexus_web.runtime.availability.package.origin import write_development_runtime_origin
from nexus_web.runtime.availability.package.ownership import own_runtime_transaction
from nexus_web.runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    generate_runtime_package_id,
    read_current_pointer,
)
from nexus_web.runtime.availability.package.result import RuntimePackageIdentity, RuntimePackagePaths, package_info
from nexus_web.runtime.availability.package.usage import (
    acquire_runtime_package_usage_locked,
    legacy_helper_state_in_use,
    runtime_package_in_use,
)
from nexus_web.runtime.helper.frame_broker_service import (
    _replace_service_file,
    ensure_frame_broker_launch_agent,
    frame_broker_launch_agent_plist_path,
    snapshot_frame_broker_service,
    snapshot_macos_bridge_files,
)
from nexus_web.runtime_downloader.compatible_update import (
    ConfirmedUpdateCleanupError,
    commit_compatible_update,
    confirm_compatible_update,
    read_compatible_update_marker,
    recover_pending_compatible_update,
    rollback_transaction_path,
)
from nexus_web.runtime_downloader.job_runtime import assert_no_locked_downloader_jobs, worker_lock_held
from nexus_web.runtime_downloader.model import default_jobs_root

ConfigName = Literal["Debug", "Release"]
Checkpoint = Callable[[str], None]


def assert_macos_runtime_idle(layout: PublicRuntimePackageLayout, *, check_broker: bool = True) -> None:
    if runtime_package_in_use(layout) or legacy_helper_state_in_use():
        raise PublicRuntimeInstallError("Mac runtime is in use; close its Blender sessions before maintenance.")
    result = subprocess.run(("/bin/ps", "-axo", "comm="), check=True, capture_output=True, text=True)
    executables = {"Blender", RUNTIME_NAME}
    if check_broker:
        executables.add(MACOS_FRAME_BROKER_EXECUTABLE_NAME)
    if any(Path(line.strip()).name in executables for line in result.stdout.splitlines()):
        raise PublicRuntimeInstallError("Blender or a runtime process is still running; maintenance cannot replace it.")


def publish_macos_runtime_transaction(
    *,
    config: ConfigName,
    built_app: Path,
    staged_bridge: Path,
    staged_manifest: Path,
    bridge_root: Path,
    confirm_runtime: Callable[[Path], None],
    checkpoint_hook: Checkpoint | None = None,
) -> Path:
    """Freeze, switch, confirm actual execution, then remove the old package."""
    with own_runtime_transaction(public_runtime_layout("macos", "arm64")):
        if (
            assert_no_locked_downloader_jobs(
                default_jobs_root(), excluding=None, worker_alive=lambda _job_id, paths: worker_lock_held(paths)
            )
            is not None
        ):
            raise PublicRuntimeInstallError("A downloader worker is still running", reason="in_use")
        _validate_runtime_candidate(built_app)
        native = current_native_bridge_platform()
        if native is None or native.platform_name != "macos" or native.arch != "arm64":
            raise PublicRuntimeInstallError("No macOS arm64 runtime package rule is active.")
        bridge_sha, manifest_sha, proof_sha = _validate_bridge_candidate(staged_bridge, staged_manifest)
        layout = public_runtime_layout("macos", "arm64")
        with SystemFileLock(layout.lock_path):
            assert_macos_runtime_idle(layout)
        recover_pending_compatible_update(layout)
        inspect_runtime_versions(layout).require_clear()
        staging, transaction_id = stage_runtime_package_source(layout=layout, source_package_root=built_app)
        package_id = generate_runtime_package_id(layout, runtime_version=f"local-{config.lower()}")
        package_root = layout.package_root(package_id)
        with SystemFileLock(layout.lock_path):
            _switch_macos_runtime(
                layout=layout,
                staging=staging,
                transaction_id=transaction_id,
                package_id=package_id,
                config=config,
                staged_bridge=staged_bridge,
                staged_manifest=staged_manifest,
                bridge_root=bridge_root,
                checkpoint_hook=checkpoint_hook,
            )
            try:
                lease = acquire_runtime_package_usage_locked(
                    layout=layout,
                    package_root=package_root,
                    lease_token=transaction_id,
                    owner_pid=os.getpid(),
                    process_token=None,
                    runtime_id="macos-maintenance",
                )
            except (OSError, ValueError, RuntimeError):
                _rollback_after_failure(layout, transaction_id)
                raise
        try:
            confirm_runtime(package_root)
            _assert_transaction_identity(
                layout, package_id, package_root, bridge_root / native.bridge_filename, bridge_sha
            )
            if sha256_file(bridge_root / BRIDGE_MANIFEST_FILENAME) != manifest_sha:
                raise PublicRuntimeInstallError("Mac bridge manifest changed during startup confirmation.")
            if sha256_file(bridge_root / BRIDGE_PROOF_FILENAME) != proof_sha:
                raise PublicRuntimeInstallError("Mac bridge proof changed during startup confirmation.")
            _checkpoint(checkpoint_hook, "startup_verified")
            if not confirm_compatible_update(layout, transaction_id=transaction_id):
                raise PublicRuntimeInstallError("Mac startup confirmation lost its pending transaction.")
        except (OSError, ValueError, RuntimeError) as exc:
            lease.release()
            if isinstance(exc, ConfirmedUpdateCleanupError):
                raise
            marker = read_compatible_update_marker(layout)
            if marker is not None and marker.phase == "confirmed":
                raise PublicRuntimeInstallError(
                    f"New Mac runtime is confirmed; cleanup remains incomplete: {exc}"
                ) from exc
            with SystemFileLock(layout.lock_path):
                _rollback_after_failure(layout, transaction_id)
            raise
        finally:
            lease.release()
        _checkpoint(checkpoint_hook, "cleanup_complete")
        return package_root


def _validate_bridge_candidate(staged_bridge: Path, staged_manifest: Path) -> tuple[str, str, str]:
    native = current_native_bridge_platform()
    if native is None:
        raise PublicRuntimeInstallError("No Mac bridge layout is active.")
    from nexus_web.build_scripts.macos.bridge_delivery import validate_bridge_delivery

    try:
        validate_bridge_delivery(staged_bridge, repo_root=Path(__file__).resolve().parents[3])
    except ValueError as exc:
        raise PublicRuntimeInstallError("Staged Mac bridge does not match its manifest and proof: " + str(exc)) from exc
    manifest = load_bridge_manifest(staged_manifest)
    if (manifest.platform, manifest.arch, manifest.bridge_filename, manifest.bridge_abi) != (
        "macos",
        "arm64",
        native.bridge_filename,
        native.bridge_abi,
    ):
        raise PublicRuntimeInstallError("Staged bridge manifest does not match the Mac target.")
    bridge_sha = sha256_file(staged_bridge)
    manifest_sha = sha256_file(staged_manifest)
    if manifest.sha256 != bridge_sha:
        raise PublicRuntimeInstallError("Staged Mac bridge does not match its manifest and original proof.")
    return bridge_sha, manifest_sha, sha256_file(staged_bridge.parent / BRIDGE_PROOF_FILENAME)


def _switch_macos_runtime(
    *,
    layout: PublicRuntimePackageLayout,
    staging: Path,
    transaction_id: str,
    package_id: str,
    config: ConfigName,
    staged_bridge: Path,
    staged_manifest: Path,
    bridge_root: Path,
    checkpoint_hook: Checkpoint | None,
) -> None:
    native = current_native_bridge_platform()
    if native is None:
        raise PublicRuntimeInstallError("No Mac bridge layout is active.")
    snapshot = layout.root / "rollback" / transaction_id
    try:
        rollback_transaction_path(layout, transaction_id)
        assert_macos_runtime_idle(layout)
        snapshot_frame_broker_service(snapshot)
        snapshot_macos_bridge_files(
            snapshot,
            (
                bridge_root / native.bridge_filename,
                bridge_root / BRIDGE_MANIFEST_FILENAME,
                bridge_root / BRIDGE_PROOF_FILENAME,
            ),
        )
        _replace_service_file(staged_bridge, snapshot / "new-bridge")
        _replace_service_file(staged_manifest, snapshot / "new-manifest")
        _replace_service_file(staged_bridge.parent / BRIDGE_PROOF_FILENAME, snapshot / "new-proof")
        hooks = PublicRuntimeInstallHooks(
            validate_staged_package=lambda app: validate_staged_public_runtime_package(
                native_layout=native, package_root=app
            ),
            prepare_published_package=verify_macos_build_signature,
            prepare_version_metadata=lambda version: write_development_runtime_origin(layout, package_id=version.name),
        )
        commit_compatible_update(
            layout=layout,
            staging_path=staging,
            transaction_id=transaction_id,
            package_id=package_id,
            install_id=transaction_id,
            hooks=hooks,
            allow_missing_current=True,
        )
        _checkpoint(checkpoint_hook, "runtime_published")
        _replace_service_file(snapshot / "new-bridge", bridge_root / native.bridge_filename)
        _checkpoint(checkpoint_hook, "bridge_committed")
        _replace_service_file(snapshot / "new-manifest", bridge_root / BRIDGE_MANIFEST_FILENAME)
        _checkpoint(checkpoint_hook, "bridge_manifest_committed")
        _replace_service_file(snapshot / "new-proof", bridge_root / BRIDGE_PROOF_FILENAME)
        _checkpoint(checkpoint_hook, "bridge_proof_committed")
        _activate_published_identity(layout.package_root(package_id), config)
        _checkpoint(checkpoint_hook, "service_activated")
    except (OSError, ValueError, RuntimeError):
        _rollback_after_failure(layout, transaction_id)
        remove_runtime_staging_path(layout, staging)
        safe_snapshot = rollback_transaction_path(layout, transaction_id)
        if safe_snapshot.exists():
            shutil.rmtree(safe_snapshot)
        raise


def _rollback_after_failure(layout: PublicRuntimePackageLayout, transaction_id: str) -> None:
    # The caller holds the install lock; the shared recovery entry acquires its own lock.
    from nexus_web.runtime_downloader.compatible_update import _rollback_locked

    marker = read_compatible_update_marker(layout)
    if marker is not None and marker.transaction_id == transaction_id:
        assert_macos_runtime_idle(layout)
        _rollback_locked(layout, marker)


def _checkpoint(hook: Checkpoint | None, phase: str) -> None:
    if hook is not None:
        hook(phase)


def _validate_runtime_candidate(built_app: Path) -> None:
    try:
        assert_release_version_current()
    except ReleaseVersionError as exc:
        raise PublicRuntimeInstallError(str(exc)) from exc
    try:
        identity = load_macos_runtime_identity(macos_runtime_identity_path(built_app))
        validate_macos_runtime_package(built_app, identity, verify_hashes=True)
        validate_macos_proof_source(built_app, repo_root=Path(__file__).resolve().parents[3])
        verify_macos_build_signature(built_app)
    except ValueError as exc:
        raise PublicRuntimeInstallError(f"Built macOS runtime identity is invalid: {exc}") from exc


def _activate_published_identity(app: Path, config: ConfigName) -> None:
    identity = load_macos_runtime_identity(macos_runtime_identity_path(app))
    package = package_info(
        status=WebRuntimePackageStatus.AVAILABLE,
        provider="local_install_transaction",
        message="Mac runtime awaiting execution confirmation.",
        paths=RuntimePackagePaths(package=app, helper=app, executable=app / "Contents/MacOS" / RUNTIME_NAME),
        identity=RuntimePackageIdentity(
            platform="macos",
            arch="arm64",
            runtime_version=identity.runtime_version,
            web_protocol=identity.web_protocol,
            bridge_abi=identity.bridge_abi,
            build_kind=config.lower(),
        ),
    )
    result = ensure_frame_broker_launch_agent(package)
    if not result.ok:
        raise PublicRuntimeInstallError(f"Frame broker activation failed: {result.message}")


def _assert_transaction_identity(
    layout: PublicRuntimePackageLayout, package_id: str, app: Path, bridge: Path, bridge_sha: str
) -> None:
    if read_current_pointer(layout).package_id != package_id or sha256_file(bridge) != bridge_sha:
        raise PublicRuntimeInstallError("Mac runtime or bridge changed during startup confirmation.")
    with frame_broker_launch_agent_plist_path().open("rb") as stream:
        plist = plistlib.load(stream)
    if plist.get("ProgramArguments") != [str(app / "Contents/MacOS" / MACOS_FRAME_BROKER_EXECUTABLE_NAME)]:
        raise PublicRuntimeInstallError("Frame broker service does not target the confirmed runtime.")
    verify_macos_build_signature(app)
