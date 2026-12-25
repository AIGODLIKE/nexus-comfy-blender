"""Side-effect-light availability probe for panels and diagnostics."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from ....contracts.availability import (
    WebHelperProcessInfo,
    WebHelperStatus,
    WebRuntimeAvailability,
    WebRuntimeAvailabilityStatus,
    WebRuntimeBlocker,
    WebRuntimeBlockerCode,
    WebRuntimeInfo,
    WebRuntimePackageInfo,
    WebRuntimePackageStatus,
)
from ....contracts.session import WebSessionSummary
from ....identity.runtime import PRODUCT_NAME
from ....native.platforms import current_native_bridge_platform
from ..package.discovery import check_runtime_package
from .preflight import machine_arch

_RUNTIME_PACKAGE_BLOCKER_CODES: dict[WebRuntimePackageStatus, WebRuntimeBlockerCode] = {
    WebRuntimePackageStatus.MISSING: WebRuntimeBlockerCode.RUNTIME_PACKAGE_MISSING,
    WebRuntimePackageStatus.INCOMPATIBLE: WebRuntimeBlockerCode.RUNTIME_PACKAGE_INCOMPATIBLE,
    WebRuntimePackageStatus.PLATFORM_MISMATCH: WebRuntimeBlockerCode.RUNTIME_PACKAGE_PLATFORM_MISMATCH,
    WebRuntimePackageStatus.CORRUPT: WebRuntimeBlockerCode.RUNTIME_PACKAGE_CORRUPT,
    WebRuntimePackageStatus.DOWNLOAD_REQUIRED: WebRuntimeBlockerCode.RUNTIME_PACKAGE_DOWNLOAD_REQUIRED,
    WebRuntimePackageStatus.UPGRADE_REQUIRED: WebRuntimeBlockerCode.RUNTIME_PACKAGE_UPGRADE_REQUIRED,
    WebRuntimePackageStatus.RUNTIME_DATA_PATH_ERROR: WebRuntimeBlockerCode.RUNTIME_DATA_PATH_ERROR,
}


def probe_lightweight_availability(web_root: Path) -> WebRuntimeAvailability:
    """Return panel-safe availability without creating runtime or loading native bridge."""

    layout = current_native_bridge_platform()
    runtime = _runtime_info(layout_platform=None if layout is None else layout.platform_name)
    helper = _stopped_helper()
    sessions = _empty_sessions()
    if layout is None:
        return _unsupported_platform_availability(runtime=runtime, helper=helper, sessions=sessions)
    package_check = check_runtime_package(web_root, layout, check_data_root=False)
    package = package_check.info
    if package.status != WebRuntimePackageStatus.AVAILABLE:
        return _unavailable_runtime_package_availability(
            runtime=runtime,
            helper=helper,
            sessions=sessions,
            package=package,
            blocker_code=_runtime_package_blocker_code(package.status),
        )
    return _available_runtime_package_availability(
        runtime=runtime,
        helper=helper,
        sessions=sessions,
        package=package,
    )


def _unsupported_platform_availability(
    *,
    runtime: WebRuntimeInfo,
    helper: WebHelperProcessInfo,
    sessions: WebSessionSummary,
) -> WebRuntimeAvailability:
    return WebRuntimeAvailability(
        available=False,
        status=WebRuntimeAvailabilityStatus.UNSUPPORTED_PLATFORM,
        reason="Nexus UI Web is not available on this platform.",
        blockers=(
            WebRuntimeBlocker(
                code=WebRuntimeBlockerCode.PLATFORM_UNSUPPORTED,
                message=f"Current platform is not supported by {PRODUCT_NAME}.",
            ),
        ),
        runtime=runtime,
        helper=helper,
        sessions=sessions,
    )


def _unavailable_runtime_package_availability(
    *,
    runtime: WebRuntimeInfo,
    helper: WebHelperProcessInfo,
    sessions: WebSessionSummary,
    package: WebRuntimePackageInfo,
    blocker_code: WebRuntimeBlockerCode,
) -> WebRuntimeAvailability:
    return WebRuntimeAvailability(
        available=False,
        status=WebRuntimeAvailabilityStatus.RUNTIME_PACKAGE_MISSING,
        reason="Nexus UI Web public runtime package is unavailable.",
        blockers=(WebRuntimeBlocker(code=blocker_code, message=package.message),),
        runtime=runtime,
        runtime_package=package,
        helper=helper,
        sessions=sessions,
    )


def _available_runtime_package_availability(
    *,
    runtime: WebRuntimeInfo,
    helper: WebHelperProcessInfo,
    sessions: WebSessionSummary,
    package: WebRuntimePackageInfo,
) -> WebRuntimeAvailability:
    return WebRuntimeAvailability(
        available=True,
        status=WebRuntimeAvailabilityStatus.AVAILABLE,
        reason="Nexus UI Web lightweight prerequisites are present.",
        runtime=runtime,
        runtime_package=package,
        helper=helper,
        sessions=sessions,
    )


def _runtime_info(*, layout_platform: str | None) -> WebRuntimeInfo:
    return WebRuntimeInfo(
        runtime_id="lightweight_probe",
        process_id=os.getpid(),
        platform=layout_platform or sys.platform,
        arch=machine_arch(),
        platform_supported=layout_platform is not None,
        created_at_monotonic=time.monotonic(),
        process_token=None,
        helper_pool_status="not_created",
    )


def _stopped_helper() -> WebHelperProcessInfo:
    return WebHelperProcessInfo(
        status=WebHelperStatus.STOPPED,
        pid=None,
        executable=None,
        working_dir=None,
        data_root=None,
        started_at_monotonic=None,
        last_exit_code=None,
        restart_count=0,
        message="WebRuntime has not been created by the lightweight probe.",
    )


def _empty_sessions() -> WebSessionSummary:
    return WebSessionSummary(
        sessions=(),
        max_slots=0,
        active_count=0,
        occupied_slots=0,
        message="No WebRuntime session state was touched by the lightweight probe.",
    )


def _runtime_package_blocker_code(status: WebRuntimePackageStatus) -> WebRuntimeBlockerCode:
    return _RUNTIME_PACKAGE_BLOCKER_CODES.get(status, WebRuntimeBlockerCode.RUNTIME_PACKAGE_MISSING)


__all__ = ["probe_lightweight_availability"]
