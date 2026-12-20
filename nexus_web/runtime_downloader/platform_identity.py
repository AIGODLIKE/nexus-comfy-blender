"""Runtime package compatibility identity for the current platform."""

from __future__ import annotations

from pathlib import Path

from ..contracts.availability import WebRuntimePackageInfo
from ..native.platforms import current_native_bridge_platform
from ..runtime.availability.checks.preflight import check_runtime_package_for_runtime
from ..runtime.availability.package.install_model import PublicRuntimeInstallError
from ..runtime.availability.package.metadata import CURRENT_WEB_PROTOCOL
from .update_model import RuntimeRequirement


def current_compatibility_identity() -> RuntimeRequirement:
    layout = current_native_bridge_platform()
    if layout is None:
        raise PublicRuntimeInstallError("Nexus UI Web is not available on this platform.")
    return RuntimeRequirement(
        platform=layout.platform_name,
        arch=layout.arch,
        web_protocol=CURRENT_WEB_PROTOCOL,
        bridge_abi=layout.bridge_abi,
    )


def current_runtime_package_info(web_root: Path) -> WebRuntimePackageInfo | None:
    """Return the current platform package info, or ``None`` when unsupported."""

    layout = current_native_bridge_platform()
    if layout is None:
        return None
    return check_runtime_package_for_runtime(web_root, layout).info


__all__ = ["current_compatibility_identity", "current_runtime_package_info"]
