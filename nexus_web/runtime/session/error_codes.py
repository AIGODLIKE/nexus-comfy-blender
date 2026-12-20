"""Internal mappings to Web session error codes."""

from __future__ import annotations

from typing import Final

from ...contracts.availability import WebHelperStatus, WebRuntimePackageStatus
from ...contracts.errors import WebSessionErrorCode
from ...native.bridge_load_types import NativeBridgeLoadErrorCode

_HELPER_STATUS_SESSION_ERROR_CODES: Final[dict[WebHelperStatus, WebSessionErrorCode]] = {
    WebHelperStatus.STOPPED: WebSessionErrorCode.STOPPED,
    WebHelperStatus.STARTING: WebSessionErrorCode.STARTING,
    WebHelperStatus.STOPPING: WebSessionErrorCode.STOPPING,
    WebHelperStatus.EXITED: WebSessionErrorCode.EXITED,
    WebHelperStatus.CRASHED: WebSessionErrorCode.CRASHED,
    WebHelperStatus.START_FAILED: WebSessionErrorCode.START_FAILED,
    WebHelperStatus.RESTART_LIMITED: WebSessionErrorCode.RESTART_LIMITED,
}

_RUNTIME_PACKAGE_SESSION_ERROR_CODES: Final[dict[WebRuntimePackageStatus, WebSessionErrorCode]] = {
    WebRuntimePackageStatus.MISSING: WebSessionErrorCode.MISSING,
    WebRuntimePackageStatus.INCOMPATIBLE: WebSessionErrorCode.INCOMPATIBLE,
    WebRuntimePackageStatus.PLATFORM_MISMATCH: WebSessionErrorCode.PLATFORM_MISMATCH,
    WebRuntimePackageStatus.CORRUPT: WebSessionErrorCode.CORRUPT,
    WebRuntimePackageStatus.DOWNLOAD_REQUIRED: WebSessionErrorCode.DOWNLOAD_REQUIRED,
    WebRuntimePackageStatus.UPGRADE_REQUIRED: WebSessionErrorCode.UPGRADE_REQUIRED,
    WebRuntimePackageStatus.RUNTIME_DATA_PATH_ERROR: WebSessionErrorCode.RUNTIME_DATA_PATH_ERROR,
}

_NATIVE_BRIDGE_SESSION_ERROR_CODES: Final[dict[str, WebSessionErrorCode]] = {
    NativeBridgeLoadErrorCode.MANIFEST_MISSING.value: WebSessionErrorCode.MANIFEST_MISSING,
    NativeBridgeLoadErrorCode.MANIFEST_INVALID.value: WebSessionErrorCode.MANIFEST_INVALID,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_NOT_READY.value: WebSessionErrorCode.NATIVE_BRIDGE_NOT_READY,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_MISSING.value: WebSessionErrorCode.NATIVE_BRIDGE_MISSING,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_PATH_INVALID.value: WebSessionErrorCode.NATIVE_BRIDGE_PATH_INVALID,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_LOAD_FAILED.value: WebSessionErrorCode.NATIVE_BRIDGE_LOAD_FAILED,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_MISSING.value: WebSessionErrorCode.NATIVE_BRIDGE_SYMBOL_MISSING,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_ABI_MISMATCH.value: WebSessionErrorCode.NATIVE_BRIDGE_ABI_MISMATCH,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH.value: (
        WebSessionErrorCode.NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_INVALID_METADATA.value: WebSessionErrorCode.NATIVE_BRIDGE_INVALID_METADATA,
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED.value: (
        WebSessionErrorCode.NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING.value: (
        WebSessionErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING
    ),
    NativeBridgeLoadErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED.value: (
        WebSessionErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED
    ),
}

FRAME_BROKER_SESSION_ERROR_CODES: Final[frozenset[WebSessionErrorCode]] = frozenset(
    (
        WebSessionErrorCode.PACKAGE_PATH_MISSING,
        WebSessionErrorCode.BROKER_MISSING,
        WebSessionErrorCode.BROKER_NOT_EXECUTABLE,
        WebSessionErrorCode.PLIST_WRITE_FAILED,
        WebSessionErrorCode.LAUNCHCTL_USER_UNAVAILABLE,
        WebSessionErrorCode.LAUNCHCTL_FAILED,
    )
)


def helper_status_session_error_code(status: WebHelperStatus) -> WebSessionErrorCode:
    return _HELPER_STATUS_SESSION_ERROR_CODES[status]


def runtime_package_session_error_code(status: WebRuntimePackageStatus) -> WebSessionErrorCode:
    return _RUNTIME_PACKAGE_SESSION_ERROR_CODES[status]


def native_bridge_session_error_code(code: NativeBridgeLoadErrorCode | str) -> WebSessionErrorCode:
    raw_code = code.value if isinstance(code, NativeBridgeLoadErrorCode) else code
    return _NATIVE_BRIDGE_SESSION_ERROR_CODES[raw_code]


def symbol_resolution_session_error_code(code: WebSessionErrorCode | str | None) -> WebSessionErrorCode:
    if code is None:
        return WebSessionErrorCode.NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED
    if isinstance(code, WebSessionErrorCode):
        return code
    return WebSessionErrorCode(code)


def first_frame_timeout_session_error_code(category: WebSessionErrorCode | None) -> WebSessionErrorCode:
    if (
        category in {WebSessionErrorCode.FIRST_FRAME_PENDING, WebSessionErrorCode.FRAME_FILE_UNAVAILABLE}
        or category is None
    ):
        return WebSessionErrorCode.FIRST_FRAME_TIMEOUT
    return category


def frame_broker_session_error_code(status: WebSessionErrorCode | str) -> WebSessionErrorCode:
    try:
        code = WebSessionErrorCode(status)
    except ValueError as exc:
        raise KeyError(status) from exc
    if code not in FRAME_BROKER_SESSION_ERROR_CODES:
        raise KeyError(status)
    return code


__all__ = [
    "first_frame_timeout_session_error_code",
    "FRAME_BROKER_SESSION_ERROR_CODES",
    "frame_broker_session_error_code",
    "helper_status_session_error_code",
    "native_bridge_session_error_code",
    "runtime_package_session_error_code",
    "symbol_resolution_session_error_code",
]
