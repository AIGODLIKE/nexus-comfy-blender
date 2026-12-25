"""macOS Web runtime app discovery and validation helpers."""

from __future__ import annotations

import os
import plistlib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ....contracts.availability import WebRuntimePackageStatus
from ....contracts.json import is_object_mapping
from ....identity.paths import ensure_runtime_data_root
from ....identity.runtime import (
    MACOS_RUNTIME_APP_NAME,
    MACOS_RUNTIME_BUNDLE_ID,
    MACOS_RUNTIME_EXECUTABLE_NAME,
    MACOS_RUNTIME_ICON_FILE_NAME,
    PLIST_PROTOCOL_KEY,
    PRODUCT_NAME,
)
from ....native.platforms import NativeBridgePlatform
from .fsprobe import ensure_file_readable
from .macos_identity import (
    MACOS_CEF_FRAMEWORK,
    MACOS_CEF_FRAMEWORK_EXECUTABLE,
    MACOS_FRAME_BROKER_EXECUTABLE,
    MACOS_INFO_PLIST,
    MACOS_NESTED_HELPER_EXECUTABLES,
    MACOS_REQUIRED_EXECUTABLES,
    MACOS_RUNTIME_ARCH,
    MACOS_RUNTIME_EXECUTABLE,
    MACOS_RUNTIME_HASH_CHECK_ENTRIES,
    MACOS_RUNTIME_IDENTITY_FILENAME,
    MACOS_RUNTIME_IDENTITY_RELATIVE_PATH,
    MACOS_RUNTIME_KIND,
    MACOS_RUNTIME_PLATFORM,
    MACOS_RUNTIME_REQUIRED_ENTRIES,
    MACOS_RUNTIME_SCHEMA_VERSION,
    MacOSRuntimeIdentity,
    MacOSRuntimeIdentityError,
    MacOSRuntimeIdentityExpectation,
    create_macos_runtime_identity_payload,
    current_macos_bridge_abi,
    expected_macos_runtime_identity,
    load_macos_runtime_identity,
    macos_runtime_identity_path,
    parse_macos_runtime_identity_payload,
    validate_macos_runtime_package,
)
from .metadata import CURRENT_WEB_PROTOCOL
from .result import RuntimePackageCheck, RuntimePackageIdentity, RuntimePackagePaths, missing_package, package_info

MACOS_RUNTIME_APP_BUNDLE_NAME: Final = MACOS_RUNTIME_APP_NAME
MACOS_RUNTIME_BUNDLE_IDENTIFIER: Final = MACOS_RUNTIME_BUNDLE_ID
MACOS_WEB_PROTOCOL_PLIST_KEY: Final = PLIST_PROTOCOL_KEY
MACOS_BUNDLE_ICON_PLIST_KEY: Final = "CFBundleIconFile"
MACOS_RUNTIME_ICON_RELATIVE_PATH: Final = ("Contents", "Resources", MACOS_RUNTIME_ICON_FILE_NAME)
# all 8 Mach-O magic variants:
#   0xCAFEBABE / 0xBEBAFECA -- fat binary (universal) LE/BE
#   0xCAFEBABF / 0xBFBAFECA -- fat binary 64-bit LE/BE (rarely seen)
#   0xFEEDFACE / 0xCEFAEDFE -- 32-bit Mach-O LE/BE
#   0xFEEDFACF / 0xCFFAEDFE -- 64-bit Mach-O LE/BE
MACHO_MAGIC_HEADERS: Final[frozenset[bytes]] = frozenset(
    {
        b"\xca\xfe\xba\xbe",
        b"\xbe\xba\xfe\xca",
        b"\xca\xfe\xba\xbf",
        b"\xbf\xba\xfe\xca",
        b"\xfe\xed\xfa\xce",
        b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xcf\xfa\xed\xfe",
    }
)


@dataclass(frozen=True, slots=True)
class MacOSBundleIdentity:
    name: str | None
    identifier: str | None
    icon_file: str | None
    web_protocol: int | None


def helper_app_from_candidate(candidate_path: Path) -> Path:
    if candidate_path.name == MACOS_RUNTIME_APP_BUNDLE_NAME:
        return candidate_path
    nested = candidate_path / MACOS_RUNTIME_APP_BUNDLE_NAME
    if nested.exists():
        return nested
    if candidate_path.name == MACOS_RUNTIME_EXECUTABLE_NAME and candidate_path.parent.name == "MacOS":
        contents_dir = candidate_path.parent.parent
        if contents_dir.name == "Contents":
            return contents_dir.parent
    return candidate_path


def is_macho_binary(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            magic = handle.read(4)
    except OSError:
        return False
    return magic in MACHO_MAGIC_HEADERS


def read_macos_bundle_identity(info_plist: Path) -> MacOSBundleIdentity | None:
    try:
        with info_plist.open("rb") as handle:
            payload: object = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException):
        return None
    if is_object_mapping(payload):
        bundle_name = payload.get("CFBundleName")
        bundle_identifier = payload.get("CFBundleIdentifier")
        icon_file = payload.get(MACOS_BUNDLE_ICON_PLIST_KEY)
        web_protocol = _plist_int(payload.get(MACOS_WEB_PROTOCOL_PLIST_KEY))
        return MacOSBundleIdentity(
            name=bundle_name if isinstance(bundle_name, str) and bundle_name else None,
            identifier=bundle_identifier if isinstance(bundle_identifier, str) and bundle_identifier else None,
            icon_file=icon_file if isinstance(icon_file, str) and icon_file else None,
            web_protocol=web_protocol,
        )
    return MacOSBundleIdentity(name=None, identifier=None, icon_file=None, web_protocol=None)


def macos_runtime_icon_path(helper_app: Path) -> Path:
    """Return the expected macOS runtime app icon path."""

    return helper_app.joinpath(*MACOS_RUNTIME_ICON_RELATIVE_PATH)


def validate_macos_runtime_app_icon(helper_app: Path) -> bool:
    """Return whether the runtime app declares and carries the expected icon."""

    identity = read_macos_bundle_identity(helper_app.joinpath(*MACOS_INFO_PLIST))
    return (
        identity is not None
        and identity.icon_file == MACOS_RUNTIME_ICON_FILE_NAME
        and _is_readable_nonempty_file(macos_runtime_icon_path(helper_app))
    )


def _is_readable_nonempty_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_size <= 0:
            return False
        ensure_file_readable(path)
    except OSError:
        return False
    return True


def _plist_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value:
        try:
            return int(value)
        except ValueError:
            return None
    return None


_MACOS_IDENTITY_STATUS_BY_CODE: dict[str, WebRuntimePackageStatus] = {
    "missing": WebRuntimePackageStatus.CORRUPT,
    "invalid": WebRuntimePackageStatus.CORRUPT,
    "corrupt": WebRuntimePackageStatus.CORRUPT,
    "upgrade_required": WebRuntimePackageStatus.UPGRADE_REQUIRED,
    "incompatible": WebRuntimePackageStatus.INCOMPATIBLE,
    "platform_mismatch": WebRuntimePackageStatus.INCOMPATIBLE,
}


def _macos_package_paths(
    helper_app: Path,
    executable: Path,
    *,
    data_root: Path | None = None,
) -> RuntimePackagePaths:
    return RuntimePackagePaths(
        package=helper_app,
        helper=helper_app,
        executable=executable,
        data_root=data_root,
    )


def _rejected_macos_package_check(
    provider: str,
    helper_app: Path,
    executable: Path,
    layout: NativeBridgePlatform,
    status: WebRuntimePackageStatus,
    message: str,
) -> RuntimePackageCheck:
    return RuntimePackageCheck(
        info=package_info(
            status=status,
            provider=provider,
            message=message,
            paths=_macos_package_paths(helper_app, executable),
            identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
        ),
        blocker_message=message,
    )


def _missing_required_paths(
    *,
    info_plist: Path,
    executable_paths: tuple[Path, ...],
    cef_framework: Path,
    cef_framework_executable: Path,
) -> tuple[Path, ...]:
    required_files = (info_plist, *executable_paths, cef_framework_executable)
    missing_paths = tuple(path for path in required_files if not path.is_file())
    if not cef_framework.exists():
        return (*missing_paths, cef_framework)
    return missing_paths


@dataclass(frozen=True, slots=True)
class _MacOSVerification:
    provider: str
    layout: NativeBridgePlatform
    helper_app: Path
    info_plist: Path
    executable: Path
    cef_framework: Path
    cef_framework_executable: Path
    executable_paths: tuple[Path, ...]


def _macos_verification(
    provider: str,
    candidate_path: Path,
    layout: NativeBridgePlatform,
) -> tuple[_MacOSVerification | None, RuntimePackageCheck | None]:
    helper_app = helper_app_from_candidate(candidate_path)
    if not helper_app.exists():
        return None, missing_package(provider, f"未找到 {PRODUCT_NAME} runtime 包：{helper_app}")
    if not helper_app.is_dir() or helper_app.suffix != ".app":
        message = f"{_runtime_label(provider)}不是 macOS runtime app。"
        return None, RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.INCOMPATIBLE,
                provider=provider,
                message=message,
                paths=RuntimePackagePaths(package=helper_app),
            ),
            blocker_message=message,
        )
    return (
        _MacOSVerification(
            provider=provider,
            layout=layout,
            helper_app=helper_app,
            info_plist=helper_app.joinpath(*MACOS_INFO_PLIST),
            executable=helper_app.joinpath(*MACOS_RUNTIME_EXECUTABLE),
            cef_framework=helper_app.joinpath(*MACOS_CEF_FRAMEWORK),
            cef_framework_executable=helper_app.joinpath(*MACOS_CEF_FRAMEWORK_EXECUTABLE),
            executable_paths=tuple(helper_app.joinpath(*parts) for parts in MACOS_REQUIRED_EXECUTABLES),
        ),
        None,
    )


def _reject_macos(
    verification: _MacOSVerification,
    status: WebRuntimePackageStatus,
    message: str,
) -> RuntimePackageCheck:
    return _rejected_macos_package_check(
        verification.provider,
        verification.helper_app,
        verification.executable,
        verification.layout,
        status,
        message,
    )


def _macos_file_failure(verification: _MacOSVerification) -> RuntimePackageCheck | None:
    missing_paths = _missing_required_paths(
        info_plist=verification.info_plist,
        executable_paths=verification.executable_paths,
        cef_framework=verification.cef_framework,
        cef_framework_executable=verification.cef_framework_executable,
    )
    if missing_paths:
        return _reject_macos(
            verification,
            WebRuntimePackageStatus.CORRUPT,
            f"{PRODUCT_NAME} runtime 包不完整：{missing_paths[0]}",
        )
    non_executable_paths = tuple(path for path in verification.executable_paths if not os.access(path, os.X_OK))
    if non_executable_paths:
        return _reject_macos(
            verification,
            WebRuntimePackageStatus.CORRUPT,
            f"{PRODUCT_NAME} runtime 文件没有可执行权限：{non_executable_paths[0]}",
        )
    if not is_macho_binary(verification.cef_framework_executable):
        return _reject_macos(
            verification,
            WebRuntimePackageStatus.CORRUPT,
            f"{PRODUCT_NAME} runtime 的 CEF 框架不是 Mach-O 可执行文件：{verification.cef_framework_executable}",
        )
    return None


def _macos_data_root(
    verification: _MacOSVerification,
) -> tuple[Path | None, RuntimePackageCheck | None]:
    try:
        return ensure_runtime_data_root(), None
    except OSError as exc:
        return None, _reject_macos(
            verification,
            WebRuntimePackageStatus.RUNTIME_DATA_PATH_ERROR,
            f"{PRODUCT_NAME} 运行数据目录不可写：{exc}",
        )


def _macos_bundle_identity(
    verification: _MacOSVerification,
) -> tuple[MacOSBundleIdentity | None, RuntimePackageCheck | None]:
    try:
        for executable_path in verification.executable_paths:
            ensure_file_readable(executable_path)
    except OSError as exc:
        return None, _reject_macos(
            verification,
            WebRuntimePackageStatus.CORRUPT,
            f"{PRODUCT_NAME} runtime 可执行文件无法读取：{exc}",
        )
    identity = read_macos_bundle_identity(verification.info_plist)
    if identity is None:
        return None, _reject_macos(
            verification,
            WebRuntimePackageStatus.CORRUPT,
            f"{PRODUCT_NAME} runtime 的 Info.plist 无法读取。",
        )
    if identity.identifier != MACOS_RUNTIME_BUNDLE_IDENTIFIER:
        return None, _reject_macos(
            verification,
            WebRuntimePackageStatus.INCOMPATIBLE,
            f"{_runtime_label(verification.provider)}标识不符合预期。",
        )
    if identity.web_protocol != CURRENT_WEB_PROTOCOL:
        message = f"{_runtime_label(verification.provider)}协议版本过旧，请重新构建或安装当前版本。"
        return None, RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.UPGRADE_REQUIRED,
                provider=verification.provider,
                message=message,
                paths=_macos_package_paths(verification.helper_app, verification.executable),
                identity=RuntimePackageIdentity(
                    platform=verification.layout.platform_name,
                    arch=verification.layout.arch,
                    web_protocol=identity.web_protocol,
                    bridge_abi=verification.layout.bridge_abi,
                    build_kind="debug",
                ),
            ),
            blocker_message=message,
        )
    return identity, None


def _macos_runtime_identity(
    verification: _MacOSVerification,
) -> tuple[MacOSRuntimeIdentity | None, RuntimePackageCheck | None]:
    try:
        runtime_identity = load_macos_runtime_identity(macos_runtime_identity_path(verification.helper_app))
        validate_macos_runtime_package(verification.helper_app, runtime_identity, verify_hashes=False)
    except MacOSRuntimeIdentityError as exc:
        status = _MACOS_IDENTITY_STATUS_BY_CODE.get(exc.code, WebRuntimePackageStatus.CORRUPT)
        return None, _reject_macos(verification, status, f"{PRODUCT_NAME} macOS runtime 身份卡校验失败：{exc}")
    return runtime_identity, None


def _available_macos_check(
    verification: _MacOSVerification,
    identity: MacOSBundleIdentity,
    runtime_identity: MacOSRuntimeIdentity,
    data_root: Path | None,
) -> RuntimePackageCheck:
    display_name = identity.name or MACOS_RUNTIME_APP_BUNDLE_NAME
    return RuntimePackageCheck(
        info=package_info(
            status=WebRuntimePackageStatus.AVAILABLE,
            provider=verification.provider,
            message=f"{display_name} 已可用于本地 {PRODUCT_NAME} 开发。",
            paths=_macos_package_paths(verification.helper_app, verification.executable, data_root=data_root),
            identity=RuntimePackageIdentity(
                platform=verification.layout.platform_name,
                arch=verification.layout.arch,
                runtime_version=runtime_identity.runtime_version,
                web_protocol=CURRENT_WEB_PROTOCOL,
                bridge_abi=runtime_identity.bridge_abi,
                build_kind=runtime_identity.build_kind,
            ),
        ),
        blocker_message="",
    )


def verify_macos_helper(
    provider: str,
    candidate_path: Path,
    layout: NativeBridgePlatform,
    *,
    check_data_root: bool = True,
) -> RuntimePackageCheck:
    verification, result = _macos_verification(provider, candidate_path, layout)
    if result is not None:
        return result
    if verification is None:
        raise AssertionError("macOS runtime verification returned no context")
    result = _macos_file_failure(verification)
    if result is not None:
        return result
    data_root: Path | None = None
    if check_data_root:
        data_root, result = _macos_data_root(verification)
        if result is not None:
            return result
    identity, result = _macos_bundle_identity(verification)
    if result is not None:
        return result
    runtime_identity, result = _macos_runtime_identity(verification)
    if result is not None:
        return result
    if identity is None or runtime_identity is None:
        raise AssertionError("macOS runtime verification returned incomplete state")
    return _available_macos_check(verification, identity, runtime_identity, data_root)


def _runtime_label(provider: str) -> str:
    if provider == "public":
        return f"当前公共 {PRODUCT_NAME} runtime "
    return f"选择的 {PRODUCT_NAME} runtime "


__all__ = [
    "MACOS_CEF_FRAMEWORK",
    "MACOS_CEF_FRAMEWORK_EXECUTABLE",
    "MACOS_BUNDLE_ICON_PLIST_KEY",
    "MACOS_FRAME_BROKER_EXECUTABLE",
    "MACOS_INFO_PLIST",
    "MACOS_NESTED_HELPER_EXECUTABLES",
    "MACOS_RUNTIME_ARCH",
    "MACOS_REQUIRED_EXECUTABLES",
    "MACOS_RUNTIME_HASH_CHECK_ENTRIES",
    "MACOS_RUNTIME_APP_BUNDLE_NAME",
    "MACOS_RUNTIME_BUNDLE_IDENTIFIER",
    "MACOS_RUNTIME_EXECUTABLE",
    "MACOS_RUNTIME_ICON_RELATIVE_PATH",
    "MACOS_RUNTIME_IDENTITY_FILENAME",
    "MACOS_RUNTIME_IDENTITY_RELATIVE_PATH",
    "MACOS_RUNTIME_KIND",
    "MACOS_RUNTIME_PLATFORM",
    "MACOS_RUNTIME_REQUIRED_ENTRIES",
    "MACOS_RUNTIME_SCHEMA_VERSION",
    "MACOS_WEB_PROTOCOL_PLIST_KEY",
    "MACHO_MAGIC_HEADERS",
    "MacOSBundleIdentity",
    "MacOSRuntimeIdentity",
    "MacOSRuntimeIdentityError",
    "MacOSRuntimeIdentityExpectation",
    "create_macos_runtime_identity_payload",
    "current_macos_bridge_abi",
    "expected_macos_runtime_identity",
    "helper_app_from_candidate",
    "is_macho_binary",
    "load_macos_runtime_identity",
    "macos_runtime_identity_path",
    "macos_runtime_icon_path",
    "parse_macos_runtime_identity_payload",
    "read_macos_bundle_identity",
    "validate_macos_runtime_app_icon",
    "validate_macos_runtime_package",
    "verify_macos_helper",
]


def preserve_macos_download_marker(archive_fd: int, app: Path) -> None:
    """Preserve a downloaded ZIP's Gatekeeper marker on its extracted bundles."""
    import sys

    if sys.platform != "darwin":
        return
    marker = _read_macos_download_marker(archive_fd)
    if marker is not None:
        for bundle in (app, *app.rglob("*.app")):
            if not bundle.is_symlink():
                _write_macos_download_marker(bundle, marker)


def copy_macos_download_markers(source: Path, target: Path) -> None:
    """Preserve each bundle's original marker when Python copies an application."""
    for bundle in (source, *source.rglob("*.app")):
        if not bundle.is_symlink():
            copy_macos_download_marker(bundle, target / bundle.relative_to(source))


def copy_macos_download_marker(source: Path, target: Path) -> None:
    """Copy a file or directory's system marker without interpreting or removing it."""
    marker = read_macos_download_marker(source)
    if marker is not None:
        _write_macos_download_marker(target, marker)


def read_macos_download_marker(source: Path) -> bytes | None:
    """Read the system download marker without changing Gatekeeper's decision."""
    import os
    import sys

    if sys.platform != "darwin":
        return None
    descriptor = os.open(source, os.O_RDONLY)
    try:
        return _read_macos_download_marker(descriptor)
    finally:
        os.close(descriptor)


def _read_macos_download_marker(descriptor: int) -> bytes | None:
    import ctypes
    import errno
    import os
    import sys

    if sys.platform != "darwin":
        raise RuntimeError("Reading the macOS download marker requires macOS.")

    system = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    get_attribute = system.fgetxattr
    get_attribute.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.c_int,
    )
    get_attribute.restype = ctypes.c_ssize_t
    attribute = b"com.apple.quarantine"
    size = get_attribute(descriptor, attribute, None, 0, 0, 0)
    if size < 0:
        error = ctypes.get_errno()
        if error == errno.ENOATTR:
            return None
        raise OSError(error, os.strerror(error))
    buffer = ctypes.create_string_buffer(size)
    if get_attribute(descriptor, attribute, buffer, size, 0, 0) != size:
        error = ctypes.get_errno()
        raise OSError(error, "Cannot read the system download marker")
    return buffer.raw


def _write_macos_download_marker(target: Path, marker: bytes) -> None:
    import ctypes
    import os

    system = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    set_attribute = system.setxattr
    set_attribute.argtypes = (
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.c_int,
    )
    set_attribute.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(marker)
    if set_attribute(os.fsencode(target), b"com.apple.quarantine", buffer, len(marker), 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))
