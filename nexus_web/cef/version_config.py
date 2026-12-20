"""Pinned CEF build configuration helpers."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias, cast

TomlValue: TypeAlias = str | int | dict[str, "TomlValue"]
TomlTable: TypeAlias = dict[str, TomlValue]

CEF_VERSION_CONFIG_PATH = Path(__file__).with_name("cef_version.toml")
MACOS_CEF_PLATFORM_KEY = "macos.arm64"
WINDOWS_CEF_PLATFORM_KEY = "windows.x64"


class CefVersionConfigError(ValueError):
    """Raised when the pinned CEF configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class CefBuildConfig:
    platform_key: str
    cef_version: str
    chromium_version: str
    download_url: str
    sha256: str


def _selected_table(config: TomlTable, platform_key: str) -> dict[str, str]:
    current = config
    for part in platform_key.split("."):
        raw = current.get(part)
        if not isinstance(raw, dict):
            return {}
        current = cast(TomlTable, raw)
    return {name: value for name, value in current.items() if isinstance(value, str)}


def load_cef_build_config(platform_key: str, *, config_path: Path = CEF_VERSION_CONFIG_PATH) -> CefBuildConfig:
    """Load one pinned CEF build table from ``cef_version.toml``."""

    try:
        raw_config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CefVersionConfigError(f"CEF version config cannot be read: {config_path}") from exc
    config = cast(TomlTable, raw_config)
    table = _selected_table(config, platform_key)
    cef_version = table.get("cef_version", "")
    download_url = table.get("download_url", "")
    sha256 = table.get("sha256", "")
    if not cef_version or not download_url or not sha256:
        raise CefVersionConfigError(f"CEF version config for {platform_key} is incomplete.")
    chromium_version = _chromium_version_from_cef_version(cef_version, platform_key=platform_key)
    return CefBuildConfig(
        platform_key=platform_key,
        cef_version=cef_version,
        chromium_version=chromium_version,
        download_url=download_url,
        sha256=sha256,
    )


def _chromium_version_from_cef_version(cef_version: str, *, platform_key: str) -> str:
    marker = "+chromium-"
    _cef_prefix, separator, chromium_version = cef_version.rpartition(marker)
    components = chromium_version.split(".")
    if not separator or len(components) != 4 or any(not component.isdigit() for component in components):
        raise CefVersionConfigError(f"CEF version config for {platform_key} has no valid Chromium version.")
    return chromium_version


MACOS_CHROMIUM_VERSION = load_cef_build_config(MACOS_CEF_PLATFORM_KEY).chromium_version
WINDOWS_CHROMIUM_VERSION = load_cef_build_config(WINDOWS_CEF_PLATFORM_KEY).chromium_version


__all__ = [
    "CEF_VERSION_CONFIG_PATH",
    "CefBuildConfig",
    "CefVersionConfigError",
    "MACOS_CEF_PLATFORM_KEY",
    "MACOS_CHROMIUM_VERSION",
    "WINDOWS_CEF_PLATFORM_KEY",
    "WINDOWS_CHROMIUM_VERSION",
    "load_cef_build_config",
]
