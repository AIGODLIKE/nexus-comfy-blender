"""Confirm a complete Windows framework update without replacing its runtime."""

from __future__ import annotations

import os
from pathlib import Path

from nexus_web.build_scripts.delivery.framework_update import publish_framework_update, recover_framework_update
from nexus_web.build_scripts.generators.provider_build import check_build
from nexus_web.build_scripts.windows.bridge_build_proof import validate_bridge_delivery
from nexus_web.build_scripts.windows.build_proof import validate_windows_build_proof_source
from nexus_web.build_scripts.windows.process_check import assert_windows_runtime_processes_stopped
from nexus_web.build_scripts.windows.runtime_confirmation import confirm_windows_runtime
from nexus_web.runtime.availability.package.install import public_runtime_layout
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError, read_install_pending_marker
from nexus_web.runtime.availability.package.ownership import own_runtime_transaction
from nexus_web.runtime.availability.package.public_runtime import read_current_pointer
from nexus_web.runtime.availability.package.windows import (
    load_windows_runtime_identity,
    runtime_identity_path,
    validate_windows_runtime_package_deep,
)
from nexus_web.runtime.availability.package.windows_build_proof import validate_windows_runtime_build_proof
from nexus_web.runtime_downloader.compatible_update import compatible_update_pending


def deliver_windows_framework(source: Path, target: Path, paths: tuple[str, ...], *, recover: bool = False) -> None:
    """Use the existing complete-file recovery record and an actual fresh Blender."""
    layout = public_runtime_layout("windows", "x64")
    with own_runtime_transaction(layout):
        if read_install_pending_marker(layout) is not None or compatible_update_pending(layout):
            raise PublicRuntimeInstallError("Complete the pending runtime update before framework maintenance.")
        if recover:
            recover_framework_update(target, assert_idle=assert_windows_runtime_processes_stopped)
            return
        bridge = source / "nexus_web/bundles/windows/x64/nexus_web_bridge_windows_x64.dll"
        validate_bridge_delivery(bridge, repo_root=source)
        runtime = layout.package_root(read_current_pointer(layout).package_id)
        validate_windows_build_proof_source(validate_windows_runtime_build_proof(runtime), repo_root=source)
        runtime_identity = load_windows_runtime_identity(runtime_identity_path(runtime))
        validate_windows_runtime_package_deep(runtime, runtime_identity)
        pointer = layout.current_pointer_path.read_bytes()
        identity, _ = check_build(source)

        def confirm() -> None:
            previous = os.environ.get("NEXUS_WEB_MAINTENANCE_CONFIRM")
            os.environ["NEXUS_WEB_MAINTENANCE_CONFIRM"] = identity.fingerprint
            try:
                confirm_windows_runtime(runtime, repo_root=target)
            finally:
                if previous is None:
                    os.environ.pop("NEXUS_WEB_MAINTENANCE_CONFIRM", None)
                else:
                    os.environ["NEXUS_WEB_MAINTENANCE_CONFIRM"] = previous
            if layout.current_pointer_path.read_bytes() != pointer:
                raise ValueError("Runtime selection changed during a framework-only delivery.")
            validate_bridge_delivery(target / bridge.relative_to(source), repo_root=target)
            validate_windows_runtime_package_deep(runtime, runtime_identity)
            validate_windows_build_proof_source(validate_windows_runtime_build_proof(runtime), repo_root=target)

        publish_framework_update(
            source=source,
            target=target,
            paths=paths,
            assert_idle=assert_windows_runtime_processes_stopped,
            confirm=confirm,
        )
