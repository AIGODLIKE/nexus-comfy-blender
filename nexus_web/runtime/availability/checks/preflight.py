"""Preflight checks shared by WebRuntime orchestration paths."""

from __future__ import annotations

import platform as platform_module
from pathlib import Path

from ....contracts.availability import (
    WebHelperProcessInfo,
    WebHelperStatus,
)
from ....native.bridge import NativeBridgeCheckResult, check_native_bridge
from ....native.platforms import NativeBridgePlatform, bridge_bundle_root, current_native_bridge_platform
from ..package import RuntimePackageCheck, check_runtime_package


def machine_arch() -> str:
    """Return the normalized machine architecture for diagnostics."""

    return platform_module.machine().lower()


def current_platform() -> NativeBridgePlatform | None:
    """Return the native bridge platform supported by this process."""

    return current_native_bridge_platform()


def check_native_bridge_for_runtime(web_root: Path, layout: NativeBridgePlatform) -> NativeBridgeCheckResult:
    """Check the native bridge bundle for one runtime root."""

    return check_native_bridge(bridge_bundle_root(web_root, layout))


def check_runtime_package_for_runtime(web_root: Path, layout: NativeBridgePlatform) -> RuntimePackageCheck:
    """Find and validate the helper/runtime package for one runtime root."""

    return check_runtime_package(web_root, layout)


def helper_start_failed(message: str) -> WebHelperProcessInfo:
    """Return a stable helper failure record without touching the lifecycle."""

    return WebHelperProcessInfo(
        status=WebHelperStatus.START_FAILED,
        pid=None,
        executable=None,
        working_dir=None,
        data_root=None,
        started_at_monotonic=None,
        last_exit_code=None,
        restart_count=0,
        message=message,
    )


__all__ = [
    "check_native_bridge",
    "check_native_bridge_for_runtime",
    "check_runtime_package_for_runtime",
    "current_platform",
    "helper_start_failed",
    "machine_arch",
]
