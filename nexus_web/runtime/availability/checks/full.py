"""Availability and blocker assembly for Web runtime diagnostics."""

from __future__ import annotations

import platform as platform_module
import sys
from pathlib import Path

from ....contracts.availability import (
    WebHelperProcessInfo,
    WebHelperStatus,
    WebRuntimeAvailability,
    WebRuntimeAvailabilityStatus,
    WebRuntimeBlocker,
    WebRuntimeBlockerCode,
    WebRuntimeDiagnostic,
    WebRuntimeInfo,
    WebRuntimePackageStatus,
    WebRuntimeProgress,
)
from ....contracts.errors import WebSessionErrorCode
from ....contracts.session import WebSessionSummary
from ....native.bridge import NativeBridgeCheckResult
from ....native.bridge_load_types import NativeBridgeLoadErrorCode
from ....native.platforms import NativeBridgePlatform
from ..package import RuntimePackageCheck
from ..static_cache import StaticAvailabilityChecks
from .preflight import check_native_bridge_for_runtime, check_runtime_package_for_runtime

_NATIVE_BRIDGE_BLOCKER_CODES: dict[str, WebRuntimeBlockerCode] = {
    NativeBridgeLoadErrorCode.MANIFEST_MISSING.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_MANIFEST_MISSING,
    NativeBridgeLoadErrorCode.MANIFEST_INVALID.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_MANIFEST_INVALID,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_NOT_READY.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_NOT_READY,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_MISSING.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_MISSING,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_PATH_INVALID.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_PATH_INVALID,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_LOAD_FAILED.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_LOAD_FAILED,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_MISSING.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_SYMBOL_MISSING,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_ABI_MISMATCH.value: WebRuntimeBlockerCode.NATIVE_BRIDGE_ABI_MISMATCH,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH.value: (
        WebRuntimeBlockerCode.NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA.value: (
        WebRuntimeBlockerCode.NATIVE_BRIDGE_INVALID_METADATA
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED.value: (
        WebRuntimeBlockerCode.NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING.value: (
        WebRuntimeBlockerCode.NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED.value: (
        WebRuntimeBlockerCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED
    ),
}
_NATIVE_BRIDGE_AVAILABILITY_BLOCKER_CODES = frozenset(_NATIVE_BRIDGE_BLOCKER_CODES.values())
_RUNTIME_PACKAGE_BLOCKER_CODES: dict[WebRuntimePackageStatus, WebRuntimeBlockerCode] = {
    WebRuntimePackageStatus.MISSING: WebRuntimeBlockerCode.RUNTIME_PACKAGE_MISSING,
    WebRuntimePackageStatus.INCOMPATIBLE: WebRuntimeBlockerCode.RUNTIME_PACKAGE_INCOMPATIBLE,
    WebRuntimePackageStatus.PLATFORM_MISMATCH: WebRuntimeBlockerCode.RUNTIME_PACKAGE_PLATFORM_MISMATCH,
    WebRuntimePackageStatus.CORRUPT: WebRuntimeBlockerCode.RUNTIME_PACKAGE_CORRUPT,
    WebRuntimePackageStatus.DOWNLOAD_REQUIRED: WebRuntimeBlockerCode.RUNTIME_PACKAGE_DOWNLOAD_REQUIRED,
    WebRuntimePackageStatus.UPGRADE_REQUIRED: WebRuntimeBlockerCode.RUNTIME_PACKAGE_UPGRADE_REQUIRED,
    WebRuntimePackageStatus.RUNTIME_DATA_PATH_ERROR: WebRuntimeBlockerCode.RUNTIME_DATA_PATH_ERROR,
}
_HELPER_BLOCKER_CODES: dict[WebHelperStatus, WebRuntimeBlockerCode] = {
    WebHelperStatus.CRASHED: WebRuntimeBlockerCode.HELPER_CRASHED,
    WebHelperStatus.START_FAILED: WebRuntimeBlockerCode.HELPER_START_FAILED,
    WebHelperStatus.RESTART_LIMITED: WebRuntimeBlockerCode.HELPER_RESTART_LIMITED,
}


def unsupported_platform_availability(
    *,
    runtime: WebRuntimeInfo,
    helper: WebHelperProcessInfo,
    sessions: WebSessionSummary,
) -> WebRuntimeAvailability:
    """Return the availability result for unsupported platforms."""

    return WebRuntimeAvailability(
        available=False,
        status=WebRuntimeAvailabilityStatus.UNSUPPORTED_PLATFORM,
        reason="Nexus UI Web is not available on this platform.",
        blockers=(
            WebRuntimeBlocker(
                code=WebRuntimeBlockerCode.PLATFORM_UNSUPPORTED,
                message=f"Unsupported platform: {sys.platform} / {platform_module.machine()}.",
            ),
        ),
        runtime=runtime,
        helper=helper,
        sessions=sessions,
    )


def probe_available_runtime(
    *,
    web_root: Path,
    layout: NativeBridgePlatform,
    runtime: WebRuntimeInfo,
    helper: WebHelperProcessInfo,
    sessions: WebSessionSummary,
    static_checks: StaticAvailabilityChecks | None = None,
) -> WebRuntimeAvailability:
    """Return availability after checking native bridge, package, and helper facts."""

    native_bridge = (
        check_native_bridge_for_runtime(web_root, layout) if static_checks is None else static_checks.native_bridge
    )
    blockers = [] if native_bridge.available else [_native_bridge_blocker(native_bridge)]
    diagnostics: list[WebRuntimeDiagnostic] = []
    progress: list[WebRuntimeProgress] = []
    if not blockers and getattr(native_bridge, "self_check", None) is not None and layout.platform_name == "windows":
        _append_windows_symbol_resolution(blockers, diagnostics, progress, web_root)
    runtime_package = (
        check_runtime_package_for_runtime(web_root, layout) if static_checks is None else static_checks.runtime_package
    )
    if runtime_package.info.status != WebRuntimePackageStatus.AVAILABLE:
        blockers.append(_runtime_package_blocker(runtime_package.info.status, runtime_package.blocker_message))
    helper_blocker = _helper_blocker(helper)
    if helper_blocker is not None:
        blockers.append(helper_blocker)
    if blockers:
        return _blocked_availability(
            runtime=runtime,
            runtime_package=runtime_package,
            helper=helper,
            sessions=sessions,
            blockers=tuple(blockers),
            diagnostics=tuple(diagnostics),
            progress=tuple(progress),
        )
    if progress:
        return _preparing_availability(
            runtime=runtime,
            runtime_package=runtime_package,
            helper=helper,
            sessions=sessions,
            diagnostics=tuple(diagnostics),
            progress=tuple(progress),
        )
    return WebRuntimeAvailability(
        available=True,
        status=WebRuntimeAvailabilityStatus.AVAILABLE,
        reason="Nexus UI Web is available.",
        runtime=runtime,
        runtime_package=runtime_package.info,
        helper=helper,
        sessions=sessions,
        diagnostics=tuple(diagnostics),
    )


def web_runtime_unavailable_availability(error: RuntimeError) -> WebRuntimeAvailability:
    """Convert a shared-runtime readiness failure into a non-throwing status."""

    return WebRuntimeAvailability(
        available=False,
        status=WebRuntimeAvailabilityStatus.WEB_RUNTIME_UNAVAILABLE,
        reason="Nexus UI Web shared runtime is unavailable.",
        blockers=(
            WebRuntimeBlocker(
                code=WebRuntimeBlockerCode.WEB_RUNTIME_UNAVAILABLE,
                message=str(error),
            ),
        ),
    )


def _blocked_availability(
    *,
    runtime: WebRuntimeInfo,
    runtime_package: RuntimePackageCheck,
    helper: WebHelperProcessInfo,
    sessions: WebSessionSummary,
    blockers: tuple[WebRuntimeBlocker, ...],
    diagnostics: tuple[WebRuntimeDiagnostic, ...] = (),
    progress: tuple[WebRuntimeProgress, ...] = (),
) -> WebRuntimeAvailability:
    return WebRuntimeAvailability(
        available=False,
        status=_availability_status_for_blockers(runtime_package.info.status, helper.status, blockers),
        reason=_availability_reason_for_blockers(runtime_package.info.status, helper.status, blockers),
        blockers=blockers,
        runtime=runtime,
        runtime_package=runtime_package.info,
        helper=helper,
        sessions=sessions,
        diagnostics=diagnostics,
        progress=progress,
    )


def _preparing_availability(
    *,
    runtime: WebRuntimeInfo,
    runtime_package: RuntimePackageCheck,
    helper: WebHelperProcessInfo,
    sessions: WebSessionSummary,
    diagnostics: tuple[WebRuntimeDiagnostic, ...],
    progress: tuple[WebRuntimeProgress, ...],
) -> WebRuntimeAvailability:
    return WebRuntimeAvailability(
        available=False,
        status=WebRuntimeAvailabilityStatus.NATIVE_BRIDGE_PREPARING,
        reason="Nexus UI Web native bridge is preparing Blender symbols.",
        runtime=runtime,
        runtime_package=runtime_package.info,
        helper=helper,
        sessions=sessions,
        diagnostics=diagnostics,
        progress=progress,
    )


def _native_bridge_blocker(result: NativeBridgeCheckResult) -> WebRuntimeBlocker:
    code = _NATIVE_BRIDGE_BLOCKER_CODES.get(result.code, WebRuntimeBlockerCode.NATIVE_BRIDGE_MISSING)
    return WebRuntimeBlocker(code=code, message=result.message)


def _append_windows_symbol_resolution(
    blockers: list[WebRuntimeBlocker],
    diagnostics: list[WebRuntimeDiagnostic],
    progress: list[WebRuntimeProgress],
    web_root: Path,
) -> None:
    # deferred import: the native.symbols module touches win32 APIs
    # that don't exist on macOS/Linux -- importing at module level would fail
    # on those platforms even though this function is never called there.
    from ....native.symbols import (
        SymbolResolutionStatus,
        format_symbol_resolution_failure_message,
        probe_windows_blender_symbol_resolution,
    )

    result = probe_windows_blender_symbol_resolution(web_root)
    diagnostics.extend(
        WebRuntimeDiagnostic(code=warning.code, message=warning.message, severity="warning")
        for warning in result.warnings
    )
    # READY: symbols available. NOT_APPLICABLE: OpenGL backend needs none. Neither
    # is a blocker or a progress item.
    if result.status in (SymbolResolutionStatus.READY, SymbolResolutionStatus.NOT_APPLICABLE):
        return
    if result.status == SymbolResolutionStatus.IN_PROGRESS:
        progress.append(WebRuntimeProgress(code="native_bridge_preparing", message=result.message))
        return
    if result.status == SymbolResolutionStatus.FAILED:
        detail_message = format_symbol_resolution_failure_message(result)
        diagnostics.append(
            WebRuntimeDiagnostic(
                code="windows_blender_symbol_resolution",
                message="Windows Blender symbol resolution details: " + detail_message,
                severity="info",
            )
        )
        blockers.append(_symbol_resolution_blocker(result.error_code, detail_message))


def _symbol_resolution_blocker(error_code: WebSessionErrorCode | str | None, message: str) -> WebRuntimeBlocker:
    from ....native.symbols.models import SYMBOL_CONFIG_MISSING_RESOLVER_CODES, coerce_symbol_resolver_error_code

    code = WebRuntimeBlockerCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED
    if error_code is not None and coerce_symbol_resolver_error_code(error_code) in SYMBOL_CONFIG_MISSING_RESOLVER_CODES:
        code = WebRuntimeBlockerCode.NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING
    return WebRuntimeBlocker(code=code, message=message)


def _runtime_package_blocker(status: WebRuntimePackageStatus, message: str) -> WebRuntimeBlocker:
    code = _RUNTIME_PACKAGE_BLOCKER_CODES.get(status, WebRuntimeBlockerCode.RUNTIME_PACKAGE_MISSING)
    return WebRuntimeBlocker(code=code, message=message)


def _helper_blocker(helper: WebHelperProcessInfo) -> WebRuntimeBlocker | None:
    code = _HELPER_BLOCKER_CODES.get(helper.status)
    if code is None:
        return None
    return WebRuntimeBlocker(code=code, message=helper.message)


def _availability_status_for_blockers(
    package_status: WebRuntimePackageStatus,
    helper_status: WebHelperStatus,
    blockers: tuple[WebRuntimeBlocker, ...],
) -> WebRuntimeAvailabilityStatus:
    if package_status != WebRuntimePackageStatus.AVAILABLE:
        return WebRuntimeAvailabilityStatus.RUNTIME_PACKAGE_MISSING
    if helper_status in {
        WebHelperStatus.CRASHED,
        WebHelperStatus.START_FAILED,
        WebHelperStatus.RESTART_LIMITED,
    }:
        return WebRuntimeAvailabilityStatus.HELPER_UNAVAILABLE
    if any(blocker.code in _NATIVE_BRIDGE_AVAILABILITY_BLOCKER_CODES for blocker in blockers):
        return WebRuntimeAvailabilityStatus.NATIVE_BRIDGE_UNAVAILABLE
    return WebRuntimeAvailabilityStatus.WEB_RUNTIME_UNAVAILABLE


def _availability_reason_for_blockers(
    package_status: WebRuntimePackageStatus,
    helper_status: WebHelperStatus,
    blockers: tuple[WebRuntimeBlocker, ...],
) -> str:
    if package_status != WebRuntimePackageStatus.AVAILABLE:
        return "Nexus UI Web runtime package is missing or incomplete."
    if helper_status == WebHelperStatus.CRASHED:
        return "Nexus UI Web helper exited unexpectedly."
    if helper_status == WebHelperStatus.START_FAILED:
        return "Nexus UI Web helper failed to start."
    if helper_status == WebHelperStatus.RESTART_LIMITED:
        return "Nexus UI Web helper restart limit reached."
    if any(blocker.code in _NATIVE_BRIDGE_AVAILABILITY_BLOCKER_CODES for blocker in blockers):
        return "Nexus UI Web native bridge is unavailable."
    return "Nexus UI Web shared runtime is unavailable."


__all__ = [
    "probe_available_runtime",
    "unsupported_platform_availability",
    "web_runtime_unavailable_availability",
]
