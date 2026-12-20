"""Native bridge platform and bundle path selection."""

from __future__ import annotations

import platform as platform_module
from dataclasses import dataclass
from pathlib import Path

from ..contracts.platform import is_macos, is_windows
from .abi import expected_bridge_filename, supported_bridge_abi


@dataclass(frozen=True, slots=True)
class NativeBridgePlatform:
    """Supported native bridge runtime layout for the current process."""

    platform_name: str
    arch: str
    bridge_abi: int
    bridge_filename: str


_MACOS_ARM64_PLATFORM = NativeBridgePlatform(
    platform_name="macos",
    arch="arm64",
    bridge_abi=supported_bridge_abi("macos", "arm64"),
    bridge_filename=expected_bridge_filename("macos", "arm64"),
)
_WINDOWS_X64_PLATFORM = NativeBridgePlatform(
    platform_name="windows",
    arch="x64",
    bridge_abi=supported_bridge_abi("windows", "x64"),
    bridge_filename=expected_bridge_filename("windows", "x64"),
)


def current_native_bridge_platform() -> NativeBridgePlatform | None:
    """Return the platform bundle layout supported by this process."""

    machine = platform_module.machine().lower()
    if is_macos() and machine in {"arm64", "aarch64"}:
        return _MACOS_ARM64_PLATFORM
    if is_windows() and machine in {"amd64", "x86_64"}:
        return _WINDOWS_X64_PLATFORM
    return None


def bridge_bundle_root(web_root: Path, target: NativeBridgePlatform) -> Path:
    """Return the selected platform bundle root under ``nexus_web``."""

    return web_root / "bundles" / target.platform_name / target.arch


__all__ = [
    "NativeBridgePlatform",
    "bridge_bundle_root",
    "current_native_bridge_platform",
]
