"""Shared staging and publication, plus ordinary file-install recovery.

Startup confirmation belongs to the downloader's persistent update transaction.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from ....contracts.availability import WebRuntimePackageStatus
from ....identity.runtime import PRODUCT_NAME
from ....native.abi import BridgeManifestError, expected_bridge_filename, supported_bridge_abi
from ....native.platforms import NativeBridgePlatform
from .file_lock import SystemFileLock
from .file_operations import filesystem_path, fsync_tree, nearest_existing_parent, publish_directory, remove_tree
from .install_model import (
    UPDATE_PENDING_FILENAME,
    InstallPendingMarker,
    PublicRuntimeInstallError,
    PublicRuntimeInstallResult,
    read_install_pending_marker,
    remove_install_pending_marker,
    validate_runtime_install_location,
    write_install_pending_marker,
)
from .macos import (
    MacOSRuntimeIdentityError,
    copy_macos_download_markers,
    load_macos_runtime_identity,
    macos_runtime_identity_path,
    validate_macos_runtime_app_icon,
    validate_macos_runtime_package,
    verify_macos_helper,
)
from .ownership import own_runtime_transaction
from .public_runtime import (
    PublicRuntimePackageLayout,
    generate_runtime_install_id,
    generate_runtime_package_id,
    read_current_pointer,
    resolve_current_runtime_package,
    runtime_package_layout_for_platform,
    validate_runtime_install_id,
    validate_runtime_install_tree_path,
    write_current_pointer,
    write_ready_sentinel,
)
from .usage import legacy_helper_state_in_use, require_legacy_helpers_idle, runtime_package_in_use
from .versions import remove_inactive_runtime_versions, remove_inactive_runtime_versions_before_install
from .windows import (
    WindowsRuntimeIdentityError,
    load_windows_runtime_identity,
    runtime_identity_path,
    validate_windows_runtime_package_deep,
)
from .windows_build_proof import WindowsBuildProofError, validate_windows_runtime_build_proof_identity
from .windows_sandbox import prepare_windows_runtime_sandbox

_ROLLBACK_MARGIN_BYTES: Final = 128 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PublicRuntimeInstallHooks:
    """Optional package-preparation and validation callbacks for one install."""

    prepare_staged_package: Callable[[Path], None] | None = None
    prepare_published_package: Callable[[Path], None] | None = None
    prepare_version_metadata: Callable[[Path], None] | None = None
    validate_staged_package: Callable[[Path], bool] | None = None
    on_commit_started: Callable[[], None] | None = None


DEFAULT_INSTALL_HOOKS: Final = PublicRuntimeInstallHooks()


@dataclass(frozen=True, slots=True)
class _InstallPlan:
    staged_path: Path
    install_id: str
    transaction_id: str
    package_id: str


def stage_runtime_package_source(
    *,
    layout: PublicRuntimePackageLayout,
    source_package_root: Path,
    install_id: str | None = None,
    prepare_staged_package: Callable[[Path], None] | None = None,
) -> tuple[Path, str]:
    """Copy a built package into the public staging area; return staging path and install id."""

    source_package_root = filesystem_path(source_package_root)
    if not source_package_root.is_dir():
        raise PublicRuntimeInstallError(f"{PRODUCT_NAME} runtime source is not a directory: {source_package_root}")
    install_id_value = install_id or generate_runtime_install_id(layout)
    staging_path = layout.staging_path(install_id_value)
    validate_runtime_install_tree_path(staging_path, root=layout.root)
    package_bytes = _directory_size_bytes(source_package_root)
    _ensure_disk_space(layout.root, required_public_install_space_bytes(package_bytes))
    staged_root = staging_path / layout.package_leaf_name
    remove_runtime_staging_path(layout, staging_path)
    staged = False
    try:
        staging_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source_package_root, staged_root, symlinks=True)
        if layout.platform_name == "macos":
            copy_macos_download_markers(source_package_root, staged_root)
        if prepare_staged_package is not None:
            prepare_staged_package(staged_root)
        fsync_tree(staged_root)
        staged = True
    finally:
        if not staged:
            remove_runtime_staging_path(layout, staging_path)
    return staging_path, install_id_value


def publish_prepared_runtime_package(
    *,
    layout: PublicRuntimePackageLayout,
    staging_path: Path,
    install_id: str,
    package_id: str | None = None,
    runtime_version: str = "local",
    validate_staged_package: Callable[[Path], bool] | None = None,
    prepare_published_package: Callable[[Path], None] | None = None,
    prepare_version_metadata: Callable[[Path], None] | None = None,
    remove_unpublished_on_failure: bool = True,
    remove_staging_on_failure: bool = False,
) -> PublicRuntimeInstallResult:
    """Rename a staged version under the caller's lock; leave pointer and marker unchanged."""

    package_id_value = package_id or generate_runtime_package_id(layout, runtime_version=runtime_version)
    validate_runtime_install_location(layout, package_id_value)
    version_dir = layout.version_dir(package_id_value)
    staged_root = staging_path / layout.package_leaf_name
    validate_runtime_install_tree_path(staging_path, root=layout.root)
    validate_runtime_install_tree_path(version_dir, root=layout.root)
    if version_dir.exists() or version_dir.is_symlink():
        raise PublicRuntimeInstallError(f"{PRODUCT_NAME} runtime package already exists: {version_dir}")
    if not staged_root.is_dir():
        raise PublicRuntimeInstallError(f"{PRODUCT_NAME} staged runtime package is missing: {staged_root}")
    if validate_staged_package is not None and not validate_staged_package(staged_root):
        raise PublicRuntimeInstallError(f"{PRODUCT_NAME} staged runtime package validation failed.")
    package_bytes = _directory_size_bytes(staged_root)
    version_published = False
    try:
        version_dir.parent.mkdir(parents=True, exist_ok=True)
        publish_directory(staging_path, version_dir)
        if layout.platform_name == "windows":
            prepare_windows_runtime_sandbox(layout.package_root(package_id_value))
        if prepare_published_package is not None:
            prepare_published_package(layout.package_root(package_id_value))
        if prepare_version_metadata is not None:
            prepare_version_metadata(version_dir)
        write_ready_sentinel(layout, package_id_value)
        version_published = True
    finally:
        if not version_published:
            if remove_unpublished_on_failure:
                _remove_unpublished_version_dir(layout, version_dir=version_dir, package_id=package_id_value)
            if remove_staging_on_failure:
                remove_runtime_staging_path(layout, staging_path)
    return PublicRuntimeInstallResult(
        package_id=package_id_value,
        install_id=install_id,
        package_bytes=package_bytes,
        required_free_bytes=0,
        staging_path=staging_path,
        version_dir=version_dir,
        package_root=layout.package_root(package_id_value),
        ready_path=layout.ready_path(package_id_value),
        current_pointer_path=layout.current_pointer_path,
    )


def install_public_runtime_package(
    *,
    layout: PublicRuntimePackageLayout,
    runtime_version: str,
    source_package_root: Path | None = None,
    staging_path: Path | None = None,
    transaction_id: str | None = None,
    package_id: str | None = None,
    install_id: str | None = None,
    hooks: PublicRuntimeInstallHooks = DEFAULT_INSTALL_HOOKS,
    lock_already_held: bool = False,
) -> PublicRuntimeInstallResult:
    """Install or resume the original transaction under owner and disk locks."""
    if (source_package_root is None) == (staging_path is None):
        raise PublicRuntimeInstallError("Exactly one of source_package_root or staging_path must be given.")
    commit_callback = hooks.on_commit_started
    if commit_callback is not None:
        fired = False

        def _fire_commit_started_once() -> None:
            nonlocal fired
            if not fired:
                fired = True
                commit_callback()

        hooks = replace(hooks, on_commit_started=_fire_commit_started_once)
    with ExitStack() as stack:
        if not lock_already_held:
            stack.enter_context(own_runtime_transaction(layout))
            stack.enter_context(SystemFileLock(layout.lock_path))
        if runtime_package_in_use(layout) or legacy_helper_state_in_use():
            raise PublicRuntimeInstallError("The runtime is in use; installation must wait.", reason="in_use")
        update_marker = layout.root / UPDATE_PENDING_FILENAME
        validate_runtime_install_tree_path(update_marker, root=layout.root)
        if update_marker.exists():
            raise PublicRuntimeInstallError(
                "A runtime update awaits startup confirmation or recovery.", reason="transaction_conflict"
            )
        pending = read_install_pending_marker(layout)
        if pending is not None:
            if (transaction_id is not None and pending.transaction_id != transaction_id) or (
                package_id is not None and pending.new_package_id != package_id
            ):
                raise PublicRuntimeInstallError(
                    "A different original transaction must finish first", reason="transaction_conflict"
                )
            return _resume_install_transaction(layout, pending, hooks=hooks)
        plan = _prepare_install_staging(
            layout,
            runtime_version=runtime_version,
            source_package_root=source_package_root,
            staging_path=staging_path,
            transaction_id=transaction_id,
            package_id=package_id,
            install_id=install_id,
            hooks=hooks,
        )
        return _commit_install_transaction(layout, plan, hooks=hooks)


def current_package_deep_usable(
    *,
    layout: PublicRuntimePackageLayout,
    native_layout: NativeBridgePlatform,
    check_control: Callable[[], None] | None = None,
) -> str | None:
    """Return the current package id when the installed package fully validates."""

    resolution = resolve_current_runtime_package(layout)
    if resolution.status is not WebRuntimePackageStatus.AVAILABLE or resolution.package_root is None:
        return None
    if not validate_staged_public_runtime_package(
        native_layout=native_layout,
        package_root=resolution.package_root,
        check_control=check_control,
    ):
        return None
    return resolution.package_id


def remove_runtime_staging_path(layout: PublicRuntimePackageLayout, staging_path: Path) -> None:
    """Remove one staging directory after the shared install-tree safety checks."""

    try:
        validate_runtime_install_tree_path(staging_path, root=layout.root)
    except ValueError:
        return
    if staging_path.is_symlink() or staging_path.is_file():
        staging_path.unlink()
        return
    if staging_path.exists():
        remove_tree(staging_path)


def required_public_install_space_bytes(package_bytes: int) -> int:
    """Estimate free space needed to stage one package plus a safety margin."""

    return max(package_bytes + _ROLLBACK_MARGIN_BYTES, _ROLLBACK_MARGIN_BYTES)


def native_layout_for_public_runtime(platform_name: str, arch: str) -> NativeBridgePlatform:
    """Return the native layout object needed by public runtime path helpers."""

    try:
        return NativeBridgePlatform(
            platform_name=platform_name,
            arch=arch,
            bridge_abi=supported_bridge_abi(platform_name, arch),
            bridge_filename=expected_bridge_filename(platform_name, arch),
        )
    except BridgeManifestError as exc:
        raise PublicRuntimeInstallError(f"Unsupported public runtime platform: {platform_name}/{arch}") from exc


def public_runtime_layout(platform_name: str, arch: str) -> PublicRuntimePackageLayout:
    """Return the public runtime layout or raise for unsupported platforms."""

    layout = runtime_package_layout_for_platform(native_layout_for_public_runtime(platform_name, arch))
    if layout is None:
        raise PublicRuntimeInstallError(f"Unsupported public runtime platform: {platform_name}/{arch}")
    return layout


def validate_staged_public_runtime_package(
    *,
    native_layout: NativeBridgePlatform,
    package_root: Path,
    check_control: Callable[[], None] | None = None,
) -> bool:
    """Validate a staged runtime package before it becomes current."""

    if native_layout.platform_name == "macos":
        if check_control is not None:
            check_control()
        result = verify_macos_helper("public_install", package_root, native_layout)
        if result.info.status != WebRuntimePackageStatus.AVAILABLE:
            return False
        try:
            macos_identity = load_macos_runtime_identity(macos_runtime_identity_path(package_root))
            validate_macos_runtime_package(
                package_root,
                macos_identity,
                verify_hashes=True,
                check_control=check_control,
            )
        except MacOSRuntimeIdentityError:
            return False
        if not validate_macos_runtime_app_icon(package_root):
            return False
        return True
    if native_layout.platform_name == "windows":
        try:
            windows_identity = load_windows_runtime_identity(runtime_identity_path(package_root))
            validate_windows_runtime_package_deep(
                package_root,
                windows_identity,
                check_control=check_control,
            )
            validate_windows_runtime_build_proof_identity(
                package_root,
                source_identity=windows_identity.built_from_commit,
                built_at_utc=windows_identity.built_at_utc,
                framework_version=windows_identity.nexus_web_ui_version,
                cef_version=windows_identity.cef_version,
            )
        except (WindowsBuildProofError, WindowsRuntimeIdentityError):
            return False
        return True
    return False


def _prepare_install_staging(
    layout: PublicRuntimePackageLayout,
    *,
    runtime_version: str,
    source_package_root: Path | None,
    staging_path: Path | None,
    transaction_id: str | None,
    package_id: str | None,
    install_id: str | None,
    hooks: PublicRuntimeInstallHooks,
) -> _InstallPlan:
    package_id_value = package_id or generate_runtime_package_id(layout, runtime_version=runtime_version)
    validate_runtime_install_location(layout, package_id_value)
    remove_inactive_runtime_versions_before_install(layout)
    owns_staging = source_package_root is not None
    if source_package_root is not None:
        staged_path, install_id_value = stage_runtime_package_source(
            layout=layout,
            source_package_root=source_package_root,
            install_id=install_id,
            prepare_staged_package=hooks.prepare_staged_package,
        )
    else:
        assert staging_path is not None
        staged_path = _validated_prepared_staging_path(layout, staging_path)
        install_id_value = install_id or staged_path.name
    transaction_id_value = validate_runtime_install_id(transaction_id or install_id_value)
    if staged_path.name != transaction_id_value:
        raise PublicRuntimeInstallError(
            f"Staging directory name must match the install transaction id: {transaction_id_value}"
        )
    staged_root = staged_path / layout.package_leaf_name
    if not staged_root.is_dir():
        raise PublicRuntimeInstallError(f"{PRODUCT_NAME} staged runtime package is missing: {staged_root}")
    version_dir = layout.version_dir(package_id_value)
    if version_dir.exists() or version_dir.is_symlink():
        raise PublicRuntimeInstallError(f"{PRODUCT_NAME} runtime package already exists: {version_dir}")
    if hooks.validate_staged_package is not None and not hooks.validate_staged_package(staged_root):
        if owns_staging:
            remove_runtime_staging_path(layout, staged_path)
        raise PublicRuntimeInstallError(f"{PRODUCT_NAME} staged runtime package validation failed.")
    if not owns_staging:
        fsync_tree(staged_root)
    return _InstallPlan(
        staged_path=staged_path,
        install_id=install_id_value,
        transaction_id=transaction_id_value,
        package_id=package_id_value,
    )


def _activate_prepared_package(layout: PublicRuntimePackageLayout, package_id: str) -> None:
    # Pre-lease helpers can start during the copy without acquiring the install lock.
    require_legacy_helpers_idle()
    write_current_pointer(layout, package_id)


def _commit_install_transaction(
    layout: PublicRuntimePackageLayout,
    plan: _InstallPlan,
    *,
    hooks: PublicRuntimeInstallHooks,
) -> PublicRuntimeInstallResult:
    # All final checks passed: persist the recovery marker before the first
    # committing change, then publish without removing half-published input so
    # the resume path can still roll forward.
    previous_package_id = _current_package_id_or_none(layout)
    write_install_pending_marker(
        layout,
        InstallPendingMarker(
            transaction_id=plan.transaction_id,
            previous_package_id=previous_package_id,
            new_package_id=plan.package_id,
            phase="publishing",
        ),
    )
    if hooks.on_commit_started is not None:
        hooks.on_commit_started()
    published = publish_prepared_runtime_package(
        layout=layout,
        staging_path=plan.staged_path,
        install_id=plan.install_id,
        package_id=plan.package_id,
        prepare_published_package=hooks.prepare_published_package,
        prepare_version_metadata=hooks.prepare_version_metadata,
        remove_unpublished_on_failure=False,
    )
    _activate_prepared_package(layout, plan.package_id)
    write_install_pending_marker(
        layout,
        InstallPendingMarker(
            transaction_id=plan.transaction_id,
            previous_package_id=previous_package_id,
            new_package_id=plan.package_id,
            phase="cleanup",
        ),
    )
    remove_inactive_runtime_versions(layout=layout, lock_already_held=True, require_legacy_idle=True)
    remove_install_pending_marker(layout)
    return published


def _resume_install_transaction(
    layout: PublicRuntimePackageLayout,
    pending: InstallPendingMarker,
    *,
    hooks: PublicRuntimeInstallHooks,
) -> PublicRuntimeInstallResult:
    validate_runtime_install_location(layout, pending.new_package_id)
    current_package_id, pointer_readable = _current_pointer_state(layout)
    if pending.phase == "publishing":
        if pointer_readable and current_package_id == pending.new_package_id:
            _assert_published_package_usable(layout, pending.new_package_id, hooks.validate_staged_package)
        elif (pointer_readable and current_package_id == pending.previous_package_id) or (
            not pointer_readable and pending.previous_package_id is None
        ):
            if hooks.on_commit_started is not None:
                hooks.on_commit_started()
            _resume_publishing(layout, pending, hooks=hooks)
        else:
            raise PublicRuntimeInstallError(
                "Public runtime install recovery conflict: current package "
                f"{current_package_id!r} is neither {pending.previous_package_id!r} nor {pending.new_package_id!r}."
            )
        pending = replace(pending, phase="cleanup")
        write_install_pending_marker(layout, pending)
    current_package_id, pointer_readable = _current_pointer_state(layout)
    if not pointer_readable or current_package_id != pending.new_package_id:
        raise PublicRuntimeInstallError(
            "Public runtime install recovery conflict: cleanup expects current package "
            f"{pending.new_package_id!r}, found {current_package_id!r}."
        )
    _assert_published_package_usable(layout, pending.new_package_id, hooks.validate_staged_package)
    if hooks.on_commit_started is not None:
        hooks.on_commit_started()
    remove_inactive_runtime_versions(layout=layout, lock_already_held=True, require_legacy_idle=True)
    remove_install_pending_marker(layout)
    return PublicRuntimeInstallResult(
        package_id=pending.new_package_id,
        install_id=pending.transaction_id,
        package_bytes=_directory_size_bytes(layout.package_root(pending.new_package_id)),
        required_free_bytes=0,
        staging_path=layout.staging_path(pending.transaction_id),
        version_dir=layout.version_dir(pending.new_package_id),
        package_root=layout.package_root(pending.new_package_id),
        ready_path=layout.ready_path(pending.new_package_id),
        current_pointer_path=layout.current_pointer_path,
    )


def _resume_publishing(
    layout: PublicRuntimePackageLayout,
    pending: InstallPendingMarker,
    *,
    hooks: PublicRuntimeInstallHooks,
) -> None:
    version_dir = layout.version_dir(pending.new_package_id)
    staging_path = layout.staging_path(pending.transaction_id)
    if version_dir.exists() or version_dir.is_symlink():
        if _published_package_usable(layout, pending.new_package_id, hooks.validate_staged_package):
            if layout.platform_name == "windows":
                prepare_windows_runtime_sandbox(layout.package_root(pending.new_package_id))
            if hooks.prepare_published_package is not None:
                hooks.prepare_published_package(layout.package_root(pending.new_package_id))
            if hooks.prepare_version_metadata is not None:
                hooks.prepare_version_metadata(version_dir)
            write_ready_sentinel(layout, pending.new_package_id)
            _activate_prepared_package(layout, pending.new_package_id)
            return
        _remove_unpublished_version_dir(layout, version_dir=version_dir, package_id=pending.new_package_id)
    staged_root = staging_path / layout.package_leaf_name
    if staged_root.is_dir() and (hooks.validate_staged_package is None or hooks.validate_staged_package(staged_root)):
        publish_prepared_runtime_package(
            layout=layout,
            staging_path=staging_path,
            install_id=pending.transaction_id,
            package_id=pending.new_package_id,
            prepare_published_package=hooks.prepare_published_package,
            prepare_version_metadata=hooks.prepare_version_metadata,
            remove_unpublished_on_failure=False,
        )
        _activate_prepared_package(layout, pending.new_package_id)
        return
    _remove_unpublished_version_dir(layout, version_dir=version_dir, package_id=pending.new_package_id)
    remove_install_pending_marker(layout)
    raise PublicRuntimeInstallError(
        "Public runtime install did not finish and no staged package remains; retry the install."
    )


def _published_package_usable(
    layout: PublicRuntimePackageLayout,
    package_id: str,
    validate_package_root: Callable[[Path], bool] | None,
) -> bool:
    version_dir = layout.version_dir(package_id)
    package_root = layout.package_root(package_id)
    try:
        validate_runtime_install_tree_path(version_dir, root=layout.root)
    except ValueError:
        return False
    if version_dir.is_symlink() or not version_dir.is_dir():
        return False
    if package_root.is_symlink() or not package_root.is_dir():
        return False
    if validate_package_root is not None and not validate_package_root(package_root):
        return False
    return True


def _assert_published_package_usable(
    layout: PublicRuntimePackageLayout,
    package_id: str,
    validate_package_root: Callable[[Path], bool] | None,
) -> None:
    if not _published_package_usable(layout, package_id, validate_package_root):
        raise PublicRuntimeInstallError(
            f"Public runtime install recovery cannot trust the published package: {package_id}"
        )


def _current_pointer_state(layout: PublicRuntimePackageLayout) -> tuple[str | None, bool]:
    """Return the current package id and whether the pointer is readable."""

    if not layout.current_pointer_path.is_file():
        return None, True
    try:
        return read_current_pointer(layout).package_id, True
    except (OSError, ValueError):
        return None, False


def _current_package_id_or_none(layout: PublicRuntimePackageLayout) -> str | None:
    package_id, _readable = _current_pointer_state(layout)
    return package_id


def _validated_prepared_staging_path(layout: PublicRuntimePackageLayout, staging_path: Path) -> Path:
    expected = layout.staging_path(validate_runtime_install_id(staging_path.name))
    if staging_path != expected:
        raise PublicRuntimeInstallError(f"Staging path must live at {expected}: {staging_path}")
    validate_runtime_install_tree_path(staging_path, root=layout.root)
    return staging_path


def _ensure_disk_space(target_root: Path, required_free_bytes: int) -> None:
    usage_root = nearest_existing_parent(target_root)
    free_bytes = shutil.disk_usage(usage_root).free
    if free_bytes < required_free_bytes:
        raise PublicRuntimeInstallError(
            f"{PRODUCT_NAME} runtime install needs {required_free_bytes} free bytes, only {free_bytes} available."
        )


def _directory_size_bytes(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        total += path.stat().st_size
    return total


def _remove_unpublished_version_dir(layout: PublicRuntimePackageLayout, *, version_dir: Path, package_id: str) -> None:
    if not version_dir.exists() and not version_dir.is_symlink():
        return
    try:
        validate_runtime_install_tree_path(version_dir, root=layout.root)
    except ValueError:
        return
    if _current_package_id_or_none(layout) == package_id:
        return
    try:
        if version_dir.is_symlink() or version_dir.is_file():
            version_dir.unlink()
            return
        remove_tree(version_dir)
    except OSError as exc:
        raise PublicRuntimeInstallError(
            f"{PRODUCT_NAME} failed to clean an unpublished runtime version at {version_dir}: {exc}"
        ) from exc


__all__ = [
    "DEFAULT_INSTALL_HOOKS",
    "PublicRuntimeInstallHooks",
    "current_package_deep_usable",
    "install_public_runtime_package",
    "native_layout_for_public_runtime",
    "public_runtime_layout",
    "publish_prepared_runtime_package",
    "remove_runtime_staging_path",
    "required_public_install_space_bytes",
    "stage_runtime_package_source",
    "validate_staged_public_runtime_package",
]
