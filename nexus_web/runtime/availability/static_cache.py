"""Filesystem-keyed cache for static runtime availability checks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ...native.abi import BRIDGE_MANIFEST_FILENAME
from ...native.bridge import NativeBridgeCheckResult
from ...native.platforms import NativeBridgePlatform, bridge_bundle_root
from .checks.preflight import check_native_bridge_for_runtime, check_runtime_package_for_runtime
from .package import RuntimePackageCheck
from .package.public_runtime import runtime_package_layout_for_platform

_StatSignature = tuple[bool, int, int, int, int, int, int]
_ProbeKey = tuple[object, ...]
_SourceKey = tuple[object, ...]


@dataclass(frozen=True, slots=True)
class StaticAvailabilityChecks:
    """Static bridge and package facts reused between panel redraws."""

    native_bridge: NativeBridgeCheckResult
    runtime_package: RuntimePackageCheck


@dataclass(slots=True)
class StaticAvailabilityCache:
    """Keep static checks until one of their immutable inputs changes."""

    _key: _ProbeKey | None = None
    _checks: StaticAvailabilityChecks | None = None

    def get(self, *, web_root: Path, layout: NativeBridgePlatform) -> StaticAvailabilityChecks:
        current_key = _probe_key(
            web_root,
            layout,
            self._cached_package_path(),
        )
        if self._checks is not None and current_key == self._key:
            return self._checks

        checks: StaticAvailabilityChecks | None = None
        for _attempt in range(2):
            source_key = _source_key(web_root, layout)
            checks = _load_checks(web_root, layout)
            if source_key == _source_key(web_root, layout):
                self._checks = checks
                self._key = (
                    *source_key,
                    _optional_stat_signature(_package_path(checks)),
                )
                return checks

        # An installer changed an input during both probes. Return the latest
        # safe result, but do not bind it to a possibly newer filesystem key.
        assert checks is not None
        self.invalidate()
        return checks

    def invalidate(self) -> None:
        """Force the next availability probe to revalidate static inputs."""

        self._key = None
        self._checks = None

    def _cached_package_path(self) -> Path | None:
        checks = self._checks
        if checks is None or checks.runtime_package.info.package_path is None:
            return None
        return Path(checks.runtime_package.info.package_path)


def _load_checks(web_root: Path, layout: NativeBridgePlatform) -> StaticAvailabilityChecks:
    return StaticAvailabilityChecks(
        native_bridge=check_native_bridge_for_runtime(web_root, layout),
        runtime_package=check_runtime_package_for_runtime(web_root, layout),
    )


def _package_path(checks: StaticAvailabilityChecks) -> Path | None:
    path = checks.runtime_package.info.package_path
    return None if path is None else Path(path)


def _probe_key(
    web_root: Path,
    layout: NativeBridgePlatform,
    package_path: Path | None,
) -> _ProbeKey:
    return (*_source_key(web_root, layout), _optional_stat_signature(package_path))


def _source_key(
    web_root: Path,
    layout: NativeBridgePlatform,
) -> _SourceKey:
    bundle_root = bridge_bundle_root(web_root, layout)
    public_layout = runtime_package_layout_for_platform(layout)
    pointer_path = None if public_layout is None else public_layout.current_pointer_path
    return (
        str(web_root),
        layout.platform_name,
        layout.arch,
        layout.bridge_abi,
        _stat_signature(bundle_root / BRIDGE_MANIFEST_FILENAME),
        _stat_signature(bundle_root / layout.bridge_filename),
        _optional_stat_signature(pointer_path),
    )


def _optional_stat_signature(path: Path | None) -> _StatSignature | None:
    return None if path is None else _stat_signature(path)


def _stat_signature(path: Path) -> _StatSignature:
    try:
        stat = path.stat()
    except OSError:
        return (False, 0, 0, 0, 0, 0, 0)
    return (
        True,
        stat.st_dev,
        stat.st_ino,
        stat.st_mode,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


__all__ = ["StaticAvailabilityCache", "StaticAvailabilityChecks"]
