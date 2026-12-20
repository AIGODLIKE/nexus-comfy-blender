"""Internal runtime package check result helpers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ....contracts.availability import WebRuntimePackageInfo, WebRuntimePackageStatus


@dataclass(frozen=True, slots=True)
class RuntimePackageCheck:
    """Internal package check result with a stable blocker mapping."""

    info: WebRuntimePackageInfo
    blocker_message: str


@dataclass(frozen=True, slots=True)
class RuntimePackagePaths:
    """Filesystem paths attached to one runtime package result."""

    package: Path | None = None
    helper: Path | None = None
    executable: Path | None = None
    data_root: Path | None = None


@dataclass(frozen=True, slots=True)
class RuntimePackageIdentity:
    """Version and compatibility identity for one runtime package result."""

    platform: str | None = None
    arch: str | None = None
    runtime_version: str | None = None
    web_protocol: int | None = None
    bridge_abi: int | None = None
    build_kind: str | None = None


_EMPTY_PACKAGE_PATHS: Final = RuntimePackagePaths()
_EMPTY_PACKAGE_IDENTITY: Final = RuntimePackageIdentity()


def package_info(
    *,
    status: WebRuntimePackageStatus,
    provider: str,
    message: str,
    paths: RuntimePackagePaths = _EMPTY_PACKAGE_PATHS,
    identity: RuntimePackageIdentity = _EMPTY_PACKAGE_IDENTITY,
) -> WebRuntimePackageInfo:
    return WebRuntimePackageInfo(
        status=status,
        provider=provider,
        package_path=str(paths.package) if paths.package is not None else None,
        helper_path=str(paths.helper) if paths.helper is not None else None,
        helper_executable=str(paths.executable) if paths.executable is not None else None,
        platform=identity.platform,
        arch=identity.arch,
        runtime_version=identity.runtime_version,
        web_protocol=identity.web_protocol,
        bridge_abi=identity.bridge_abi,
        build_kind=identity.build_kind,
        data_root=str(paths.data_root) if paths.data_root is not None else None,
        message=message,
    )


def missing_package(provider: str, message: str) -> RuntimePackageCheck:
    return RuntimePackageCheck(
        info=package_info(status=WebRuntimePackageStatus.MISSING, provider=provider, message=message),
        blocker_message=message,
    )


__all__ = [
    "RuntimePackageCheck",
    "RuntimePackageIdentity",
    "RuntimePackagePaths",
    "missing_package",
    "package_info",
]
