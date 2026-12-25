"""Main-process coordination for compatible runtime update checks."""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import replace
from pathlib import Path

from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.install import public_runtime_layout
from ..runtime.availability.package.install_model import read_install_pending_marker
from ..runtime.availability.package.inventory import verified_installed_release
from ..runtime.availability.package.metadata import release_version_key
from ..runtime.availability.package.origin import (
    RuntimeOriginError,
    RuntimeOriginSource,
    RuntimePackageOrigin,
    read_runtime_origin,
    write_runtime_origin,
)
from ..runtime.availability.package.public_runtime import read_current_pointer
from .compatible_update import compatible_update_pending
from .controller_contracts import RuntimeServiceGateway
from .job_runtime import WorkerHandle, WorkerLauncher
from .model import ErrorCode, HostRequirement, RuntimeArtifactTarget, generate_job_id
from .transfer import source_key_for_manifest_url
from .update_check import (
    UpdateCheckRequest,
    UpdateCheckResult,
    build_check_argv,
    check_request_path,
    check_result_path,
    make_check_request,
    read_check_result,
    write_check_request,
)
from .update_model import accepts_artifact, compatibility_identity


class UpdateCoordinator:
    """Own update-check workers, one-process suppression, and the offered target."""

    def __init__(
        self,
        *,
        cache_root: Path,
        identity: HostRequirement,
        python_launch: tuple[str, ...],
        launcher: WorkerLauncher,
        services: RuntimeServiceGateway,
    ) -> None:
        self._check_root = cache_root / "update_checks"
        self._identity = identity
        self._python_launch = python_launch
        self._launcher = launcher
        self._services = services
        self._check_handle: WorkerHandle | None = None
        self._check_dir: Path | None = None
        self._check_request: UpdateCheckRequest | None = None
        self._checked_keys: set[tuple[HostRequirement, str]] = set()
        self._dismissed_keys: set[tuple[HostRequirement, str]] = set()
        self._target: RuntimeArtifactTarget | None = None
        self._target_key: tuple[HostRequirement, str] | None = None
        self._retry_after: dict[tuple[HostRequirement, str], float] = {}
        self._show_start_error = False
        self._suppressed_for_repair = False
        self.version_unknown = False
        self.current_version: str | None = None

    @property
    def target(self) -> RuntimeArtifactTarget | None:
        return self._target

    @property
    def has_active_work(self) -> bool:
        if self._check_handle is not None or self._target is not None:
            return True
        if not self._retry_after or not self._services.has_active_plugin_bindings():
            return False
        manifest_url = self._services.manifest_url()
        if manifest_url is None or not self._services.online_state().allowed:
            return False
        key = (self._identity, source_key_for_manifest_url(manifest_url))
        return self._retry_after.get(key, float("inf")) != float("inf") and key not in self._dismissed_keys

    def target_matches_manifest(self, manifest_url: str) -> bool:
        return self._target_key == (self._identity, source_key_for_manifest_url(manifest_url))

    def _start_blocker(self, manifest_url: str | None) -> tuple[ErrorCode | None, bool]:
        online = self._services.online_state()
        if not online.allowed:
            return ErrorCode.OFFLINE, online.override_forced
        if manifest_url is None or not self.target_matches_manifest(manifest_url):
            return ErrorCode.NO_PACKAGE, False
        return None, False

    def check_start(self, manifest_url: str | None) -> ErrorCode | None:
        error, _forced = self._start_blocker(manifest_url)
        self._show_start_error = error is not None
        return error

    def offer_feedback(self) -> tuple[ErrorCode | None, bool]:
        if self._show_start_error:
            return self._start_blocker(self._services.manifest_url())
        return None, False

    def clear_offer(self) -> None:
        self._target = None
        self._target_key = None
        self._show_start_error = False
        self.version_unknown = False

    def dismiss(self) -> None:
        if self._target_key is not None:
            self._dismissed_keys.add(self._target_key)
        self.clear_offer()

    def suppress_for_repair(self) -> None:
        """Stop any in-flight update check and block compatible updates until repair finishes."""

        self._suppressed_for_repair = True
        self.stop()
        self.dismiss()

    def clear_repair_suppression(self) -> None:
        self._suppressed_for_repair = False

    def restart_for_changed_target(
        self,
        *,
        binding_observed: bool,
        active_job_id: str | None,
    ) -> None:
        manifest_url = self._services.manifest_url()
        if manifest_url is not None:
            self._checked_keys.discard((self._identity, source_key_for_manifest_url(manifest_url)))
        self.start_if_ready(binding_observed=binding_observed, active_job_id=active_job_id)

    def _retire_changed_offer(self) -> None:
        if not self._show_start_error:
            return
        current_url = self._services.manifest_url()
        if current_url and not self.target_matches_manifest(current_url) and self._services.online_state().allowed:
            self.clear_offer()
            self._checked_keys.discard((self._identity, source_key_for_manifest_url(current_url)))

    def pump(self, *, binding_observed: bool, active_job_id: str | None) -> bool:
        handle = self._check_handle
        if handle is None:
            self._retire_changed_offer()
            return self.start_if_ready(binding_observed=binding_observed, active_job_id=active_job_id)
        if handle.poll() is None:
            return False
        request = self._check_request
        check_dir = self._check_dir
        self._reset_check()
        if request is None or check_dir is None:
            return False
        offered = False
        try:
            result = read_check_result(check_result_path(check_dir))
            if self._result_is_current(request, result):
                offered = self._handle_result(result)
        except (OSError, ValueError, RuntimeError) as exc:
            self._services.report_error(f"runtime compatible update check failed: {exc}")
        finally:
            shutil.rmtree(check_dir, ignore_errors=True)
        return offered

    def _handle_result(self, result: UpdateCheckResult) -> bool:
        key = (result.identity, result.source_key)
        if result.target is not None:
            return self.accept_target(result.target, key=key)
        if result.error is not None:
            self._services.report_error(f"runtime compatible update check skipped: {result.error}")
            if result.error.startswith(f"{ErrorCode.NETWORK.value}:"):
                self._retry_after.setdefault(key, time.monotonic() + 60)
        return False

    def start_if_ready(self, *, binding_observed: bool, active_job_id: str | None) -> bool:
        check_dir: Path | None = None
        try:
            if not self._may_start(binding_observed=binding_observed, active_job_id=active_job_id):
                return False
            manifest_url = self._services.manifest_url()
            if manifest_url is None:
                return False
            key = (self._identity, source_key_for_manifest_url(manifest_url))
            if key in self._retry_after and time.monotonic() >= self._retry_after[key]:
                self._checked_keys.discard(key)
                self._retry_after[key] = float("inf")
            if key in self._checked_keys or key in self._dismissed_keys:
                return False
            self._checked_keys.add(key)
            owner_id, service_epoch = self._services.provider_generation()
            request = make_check_request(
                owner_id=owner_id,
                service_epoch=service_epoch,
                identity=self._identity,
                manifest_url=manifest_url,
            )
            check_dir = self._check_root / generate_job_id()
            write_check_request(check_request_path(check_dir), request)
            self._check_handle = self._launcher.launch(
                build_check_argv(
                    python_launch=self._python_launch,
                    check_dir=check_dir,
                    parent_pid=os.getpid(),
                ),
                job_dir=check_dir,
                stderr_path=check_dir / "worker.stderr.log",
            )
            self._check_request = request
            self._check_dir = check_dir
            return True
        except (OSError, ValueError, RuntimeError) as exc:
            self._reset_check()
            if check_dir is not None:
                shutil.rmtree(check_dir, ignore_errors=True)
            self._services.report_error(f"runtime compatible update check could not start: {exc}")
            return False

    def accept_target(
        self,
        target: RuntimeArtifactTarget,
        *,
        key: tuple[HostRequirement, str],
    ) -> bool:
        if not accepts_artifact(self._identity, compatibility_identity(target)):
            return False
        try:
            self.current_version, origin = self._current_installation()
        except (OSError, ValueError) as exc:
            self.clear_offer()
            self.current_version = None
            self._services.report_error(
                f"runtime compatible update skipped: cannot verify the installed release: {exc}"
            )
            return False
        if self._known_or_conflicting(origin, target, key[1]) or not self._release_can_advance(origin, target):
            return False
        if (
            origin is None
            or origin.source is not RuntimeOriginSource.ONLINE_ZIP
            or compatibility_identity(origin) != compatibility_identity(target)
        ):
            return self._offer_target(
                target, key=key, version_unknown=self.current_version is None or target.runtime_release_version is None
            )
        current_revision = origin.runtime_revision
        if current_revision is None:
            self._services.report_error(
                "runtime compatible update skipped because the current release revision is unavailable"
            )
            return False
        return self._accept_changed_artifact(origin, target, current_revision=current_revision, key=key)

    def _known_or_conflicting(
        self, origin: RuntimePackageOrigin | None, target: RuntimeArtifactTarget, source_key: str
    ) -> bool:
        if origin is None:
            return False
        same_bytes = origin.zip_sha256 == target.sha256
        if (
            same_bytes
            and self.current_version is not None
            and target.runtime_release_version not in (None, self.current_version)
        ):
            self._services.report_error("runtime manifest changed the installed ZIP's component version")
            return True
        if origin.source is RuntimeOriginSource.ONLINE_ZIP:
            if same_bytes:
                self._accept_same_artifact(
                    origin, target, current_revision=origin.runtime_revision or 0, manifest_source_key=source_key
                )
            elif origin.artifact_id == target.artifact_id or origin.artifact_url == target.url:
                self._services.report_error(
                    "runtime manifest reused an immutable artifact identity with a different SHA-256"
                )
                return True
        return same_bytes

    def _release_can_advance(self, origin: RuntimePackageOrigin | None, target: RuntimeArtifactTarget) -> bool:
        current, candidate = self.current_version, target.runtime_release_version
        if current is None:
            return True
        if current == candidate and origin is not None and origin.zip_sha256:
            self._services.report_error("the same runtime release version identifies two different ZIPs")
        return candidate is not None and release_version_key(candidate) > release_version_key(current)

    def _accept_same_artifact(
        self,
        origin: RuntimePackageOrigin,
        target: RuntimeArtifactTarget,
        *,
        current_revision: int,
        manifest_source_key: str,
    ) -> None:
        if (
            compatibility_identity(origin) != compatibility_identity(target)
            or origin.artifact_id != target.artifact_id
            or origin.artifact_url != target.url
        ):
            self._services.report_error("runtime manifest changed immutable artifact metadata without changing SHA-256")
            return
        if target.runtime_revision < current_revision:
            self._services.report_error("runtime manifest attempted to roll back the current release revision")
        elif target.runtime_revision > current_revision:
            if current_revision == 0 and target.runtime_revision == 1:
                self._promote_current_origin(origin, target, manifest_source_key=manifest_source_key)
            else:
                self._services.report_error(
                    "runtime manifest advanced the release revision without changing the artifact"
                )

    def _accept_changed_artifact(
        self,
        origin: RuntimePackageOrigin,
        target: RuntimeArtifactTarget,
        *,
        current_revision: int,
        key: tuple[HostRequirement, str],
    ) -> bool:
        if target.runtime_revision < current_revision:
            self._services.report_error("runtime manifest attempted to roll back the current release revision")
            return False
        if target.runtime_revision == current_revision:
            self._services.report_error("runtime manifest reused a release revision for a different artifact")
            return False
        return self._offer_target(
            target, key=key, version_unknown=self.current_version is None or target.runtime_release_version is None
        )

    def _offer_target(
        self,
        target: RuntimeArtifactTarget,
        *,
        key: tuple[HostRequirement, str],
        version_unknown: bool,
    ) -> bool:
        self.clear_offer()
        self._target = target
        self._target_key = key
        self.version_unknown = version_unknown
        return True

    def _promote_current_origin(
        self,
        origin: RuntimePackageOrigin,
        target: RuntimeArtifactTarget,
        *,
        manifest_source_key: str,
    ) -> None:
        layout = public_runtime_layout(self._identity.platform, self._identity.arch)
        lock = SystemFileLock(layout.lock_path)
        try:
            if not lock.acquire(blocking=False):
                return
            if read_current_pointer(layout).package_id != origin.package_id:
                return
            current = read_runtime_origin(layout, origin.package_id)
            if (
                current.source is not RuntimeOriginSource.ONLINE_ZIP
                or not self._origin_matches_identity(current)
                or current.artifact_id != target.artifact_id
                or current.artifact_url != target.url
                or current.zip_sha256 != target.sha256
                or current.runtime_revision != 0
                or target.runtime_revision != 1
            ):
                return
            write_runtime_origin(
                layout,
                replace(
                    current,
                    manifest_source_key=manifest_source_key,
                    runtime_revision=target.runtime_revision,
                ),
            )
        except (OSError, ValueError, RuntimeOriginError) as exc:
            self._services.report_error(f"runtime release revision promotion failed: {exc}")
        finally:
            lock.release()

    def stop(self) -> None:
        handle = self._check_handle
        check_dir = self._check_dir
        if handle is not None and handle.poll() is None:
            handle.kill()
            handle.wait(timeout_seconds=2.0)
        self._reset_check()
        if check_dir is not None:
            shutil.rmtree(check_dir, ignore_errors=True)

    def _may_start(self, *, binding_observed: bool, active_job_id: str | None) -> bool:
        online = self._services.online_state()
        return (
            binding_observed
            and active_job_id is None
            and self._target is None
            and not self._suppressed_for_repair
            and self._services.has_active_plugin_bindings()
            and self._services.public_runtime_available()
            and online.allowed
            and not self._install_recovery_pending()
        )

    def _result_is_current(self, request: UpdateCheckRequest, result: UpdateCheckResult) -> bool:
        current_url = self._services.manifest_url()
        current_generation = self._services.provider_generation()
        return (
            result.owner_id == request.owner_id
            and result.service_epoch == request.service_epoch
            and result.identity == request.identity == self._identity
            and result.manifest_url == request.manifest_url == current_url
            and result.source_key == request.source_key
            and current_generation == (request.owner_id, request.service_epoch)
            and not self._suppressed_for_repair
            and self._services.public_runtime_available()
        )

    def _current_installation(self) -> tuple[str | None, RuntimePackageOrigin | None]:
        layout = public_runtime_layout(self._identity.platform, self._identity.arch)
        package_id = read_current_pointer(layout).package_id
        version = verified_installed_release(layout, package_id)
        try:
            origin = read_runtime_origin(layout, package_id)
        except (OSError, ValueError):
            return version, None
        return version, origin if self._origin_matches_identity(origin) else None

    def _origin_matches_identity(self, origin: RuntimePackageOrigin) -> bool:
        return accepts_artifact(self._identity, compatibility_identity(origin))

    def _install_recovery_pending(self) -> bool:
        layout = public_runtime_layout(self._identity.platform, self._identity.arch)
        try:
            return read_install_pending_marker(layout) is not None or compatible_update_pending(layout)
        except (OSError, ValueError, RuntimeError):
            return True

    def _reset_check(self) -> None:
        self._check_handle = None
        self._check_request = None
        self._check_dir = None


__all__ = ["UpdateCoordinator"]
