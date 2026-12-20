"""Validate the pinned third-party files in a Windows runtime package."""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from json import JSONDecodeError
from pathlib import Path, PurePosixPath
from typing import Final, cast

from nexus_web.build_scripts._shared.runtime_licenses import (
    COMMON_LEGAL_FILENAMES,
    PROJECT_APACHE_FILENAME,
    PROJECT_GPL_FILENAME,
    PROJECT_NOTICE_FILENAME,
    RuntimeLicensePackagingError,
    install_runtime_legal_files,
    third_party_archives,
    uses_godwinmix_materials,
    validate_runtime_legal_files,
)
from nexus_web.cef.version_config import WINDOWS_CEF_PLATFORM_KEY, load_cef_build_config
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.metadata import read_runtime_release, release_version_key
from nexus_web.runtime.availability.package.windows import (
    WINDOWS_HELPER_DLL_NAME,
    WINDOWS_RUNTIME_COMPONENTS_FILE,
    WINDOWS_RUNTIME_DXC_LICENSE_FILE,
    WINDOWS_RUNTIME_DXC_NOTICES_FILE,
    WINDOWS_RUNTIME_NOTICE_FILE,
)

_WEB_ROOT: Final = Path(__file__).resolve().parents[2]
_LICENSE_SOURCES: Final = Path("nexus_web/cef/packaging/licenses")
_GODWINMIX_DIR: Final = _WEB_ROOT.parent / _LICENSE_SOURCES / "godwinmix"
_WINDOWS_PROJECT_NOTICE: Final = "WINDOWS_PROJECT_NOTICE.txt"
WINDOWS_COMPONENT_MANIFEST_SOURCE: Final = _GODWINMIX_DIR / WINDOWS_RUNTIME_COMPONENTS_FILE
WINDOWS_RUNTIME_COMPONENT_PATHS: Final[tuple[str, ...]] = (
    "NexusWebUIRuntime.exe",
    "chrome_100_percent.pak",
    "chrome_200_percent.pak",
    "chrome_elf.dll",
    "d3dcompiler_47.dll",
    "dxcompiler.dll",
    "dxil.dll",
    "icudtl.dat",
    "libcef.dll",
    "resources.pak",
    "v8_context_snapshot.bin",
    "vk_swiftshader.dll",
    "vk_swiftshader_icd.json",
    "vulkan-1.dll",
)
_ROOT_KEYS: Final = frozenset({"schema_version", "cef_distribution", "components"})
_DISTRIBUTION_KEYS: Final = frozenset({"cef_version", "download_url", "sha256"})
_COMPONENT_KEYS: Final = frozenset(
    {"package_path", "source_path", "size", "sha256", "version", "authenticode", "license_coverage"}
)
_HEX_DIGITS: Final = frozenset("0123456789abcdef")


def _windows_legal_sources(directory: Path, manifest: Path) -> tuple[tuple[Path, str], ...]:
    names = (WINDOWS_RUNTIME_NOTICE_FILE, WINDOWS_RUNTIME_DXC_LICENSE_FILE, WINDOWS_RUNTIME_DXC_NOTICES_FILE)
    return (*((directory / name, name) for name in names), (manifest, WINDOWS_RUNTIME_COMPONENTS_FILE))


WINDOWS_RUNTIME_LEGAL_FILENAMES: Final[tuple[str, ...]] = (
    *COMMON_LEGAL_FILENAMES,
    WINDOWS_RUNTIME_NOTICE_FILE,
    WINDOWS_RUNTIME_DXC_LICENSE_FILE,
    WINDOWS_RUNTIME_DXC_NOTICES_FILE,
    WINDOWS_RUNTIME_COMPONENTS_FILE,
)


class WindowsRuntimeComponentError(RuntimeError):
    """Raised when a pinned Windows runtime component cannot be proven."""


@dataclass(frozen=True, slots=True)
class _ComponentRecord:
    package_path_text: str
    package_path: Path
    source_path: Path
    size: int
    sha256: str
    license_coverage: tuple[str, ...]


def _expect_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise WindowsRuntimeComponentError(f"{label} must be an object.")
    raw_mapping = cast(dict[object, object], value)
    if any(not isinstance(key, str) for key in raw_mapping):
        raise WindowsRuntimeComponentError(f"{label} must use string keys.")
    return cast(Mapping[str, object], raw_mapping)


def _expect_string(mapping: Mapping[str, object], key: str, label: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise WindowsRuntimeComponentError(f"{label}.{key} must be a non-empty string.")
    return value


def _safe_relative_path(raw_path: str, label: str) -> Path:
    path = PurePosixPath(raw_path)
    if path.is_absolute() or not path.parts or ".." in path.parts or any(":" in part for part in path.parts):
        raise WindowsRuntimeComponentError(f"{label} contains an invalid relative path: {raw_path}")
    return Path(*path.parts)


def _expect_sha256(mapping: Mapping[str, object], key: str, label: str) -> str:
    value = _expect_string(mapping, key, label).lower()
    if len(value) != 64 or any(character not in _HEX_DIGITS for character in value):
        raise WindowsRuntimeComponentError(f"{label}.{key} must be a lowercase SHA-256 digest.")
    return value


def _load_manifest(manifest_path: Path) -> Mapping[str, object]:
    try:
        raw: object = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, JSONDecodeError) as exc:
        raise WindowsRuntimeComponentError(f"Cannot read Windows runtime component manifest: {manifest_path}") from exc
    return _expect_mapping(raw, "Windows runtime component manifest")


def install_windows_runtime_legal_files(*, cef_root: Path, license_dir: Path) -> None:
    """Install the common and Windows-specific legal records."""

    try:
        install_runtime_legal_files(
            repo_root=_WEB_ROOT.parent,
            project_notice=_GODWINMIX_DIR / _WINDOWS_PROJECT_NOTICE,
            cef_root=cef_root,
            license_dir=license_dir,
        )
    except RuntimeLicensePackagingError as exc:
        raise WindowsRuntimeComponentError(str(exc)) from exc
    for source, destination_name in _windows_legal_sources(_GODWINMIX_DIR, WINDOWS_COMPONENT_MANIFEST_SOURCE):
        if not source.is_file() or source.stat().st_size == 0:
            raise WindowsRuntimeComponentError(f"Windows runtime legal source is missing or empty: {source}")
        shutil.copy2(source, license_dir / destination_name)


def validate_windows_runtime_legal_sources(license_dir: Path, *, repo_root: Path, cef_root: Path | None = None) -> None:
    """Compare a maintainer's package with the selected repository materials."""
    release = read_runtime_release(license_dir.parent, "windows")
    version = release_version_key(release) if release is not None else (0, 0, 0)
    uses_apache_license = version >= (0, 2, 13)
    godwinmix = uses_godwinmix_materials("windows", release)
    base = repo_root / _LICENSE_SOURCES
    if godwinmix:
        directory = base / "godwinmix"
        manifest = directory / WINDOWS_RUNTIME_COMPONENTS_FILE
    else:
        directory = base
        manifest = base.parent / "windows/runtime_components.json"
    notice = directory / _WINDOWS_PROJECT_NOTICE
    gpl = repo_root / "COPYING"
    historical_layout = not uses_apache_license and not gpl.exists()
    if historical_layout:
        gpl = repo_root / "nexus_web/LICENSE"
        # Windows 0.2.12 was the first release with a separate source offer.
        if version < (0, 2, 12):
            notice = notice.with_name(PROJECT_NOTICE_FILENAME)
    selected_notice = notice if uses_apache_license or historical_layout else None
    licenses = None
    if version >= (0, 2, 14):
        licenses = (PROJECT_APACHE_FILENAME,)
    if version in _HISTORICAL_PROJECT_NOTICES:
        selected_notice = None
        _require_historical_notice(license_dir, PROJECT_NOTICE_FILENAME, _HISTORICAL_PROJECT_NOTICES[version])
    try:
        if version >= (0, 2, 15):
            third_party_archives(license_dir, "windows", godwinmix=godwinmix)
        validate_runtime_legal_files(
            license_dir,
            cef_root=cef_root,
            apache_repo_root=repo_root if uses_apache_license else None,
            project_notice=selected_notice,
            project_licenses=licenses,
            godwinmix_notice_dir=notice.parent if godwinmix else None,
        )
    except RuntimeLicensePackagingError as exc:
        raise WindowsRuntimeComponentError(str(exc)) from exc
    if not uses_apache_license:
        _compare_windows_legal_sources(license_dir, ((gpl, PROJECT_GPL_FILENAME),))
    _validate_distribution_materials(license_dir, directory, manifest, version, godwinmix=godwinmix)


def _validate_distribution_materials(
    license_dir: Path, directory: Path, manifest: Path, version: tuple[int, int, int], *, godwinmix: bool
) -> None:
    sources = _windows_legal_sources(directory, manifest)
    original_notice = _matches_notice(license_dir / WINDOWS_RUNTIME_NOTICE_FILE, {_HISTORICAL_WINDOWS_NOTICE})
    if version in _HISTORICAL_PROJECT_NOTICES and not original_notice:
        raise WindowsRuntimeComponentError(
            f"Historical Windows notice differs from its original: {WINDOWS_RUNTIME_NOTICE_FILE}"
        )
    if version < (0, 2, 15) and original_notice:
        sources = tuple((path, name) for path, name in sources if name != WINDOWS_RUNTIME_NOTICE_FILE)
    _compare_windows_legal_sources(license_dir, sources)
    if godwinmix:
        validate_windows_runtime_components(
            package_root=license_dir.parent, license_dir=license_dir, manifest_path=manifest, cef_root=None
        )


def _compare_windows_legal_sources(license_dir: Path, sources: tuple[tuple[Path, str], ...]) -> None:
    for source, filename in sources:
        try:
            content = source.read_bytes()
            packaged = (license_dir / filename).read_bytes()
        except OSError as exc:
            raise WindowsRuntimeComponentError(f"Cannot compare Windows legal source {source}: {exc}") from exc
        if not content or packaged != content:
            raise WindowsRuntimeComponentError(f"Windows legal source changed; repackage the runtime: {filename}")


# Windows 0.2.13 had two original source offers, before and after the move to GitHub.
_HISTORICAL_PROJECT_NOTICES: Final = {
    (0, 2, 13): {
        "3311d4dcf5a2a47cb47ddd63ffafd9e0d27cd6a16ee927d8f7c2944f84d87bf3",
        "2250ebb81de1aba8cbd3a0fe37ca568f7d0af30e6bb24b60ec7337573f729283",
    },
    (0, 2, 14): {"317b4cb119015e712c7cd621165bf4b07f195ffe25d27c54805d4352aca59024"},
}
_HISTORICAL_WINDOWS_NOTICE: Final = "7e08d98b8bd495d66a50c864f6475a8919c0f5a6b0b42d9cc2f23bfaa2e9ba87"


def _matches_notice(path: Path, digests: set[str]) -> bool:
    return path.is_file() and not path.is_symlink() and sha256_file(path) in digests


def _require_historical_notice(directory: Path, name: str, digests: set[str]) -> None:
    if not _matches_notice(directory / name, digests):
        raise WindowsRuntimeComponentError(f"Historical Windows notice differs from its original: {name}")


def _validate_distribution(manifest: Mapping[str, object]) -> None:
    if frozenset(manifest) != _ROOT_KEYS or manifest.get("schema_version") != 1:
        raise WindowsRuntimeComponentError("Windows runtime component manifest has an unsupported schema.")
    distribution = _expect_mapping(manifest.get("cef_distribution"), "cef_distribution")
    if frozenset(distribution) != _DISTRIBUTION_KEYS:
        raise WindowsRuntimeComponentError("cef_distribution contains unexpected fields.")
    config = load_cef_build_config(WINDOWS_CEF_PLATFORM_KEY)
    expected = {"cef_version": config.cef_version, "download_url": config.download_url, "sha256": config.sha256}
    actual = {key: _expect_string(distribution, key, "cef_distribution") for key in _DISTRIBUTION_KEYS}
    if actual != expected:
        raise WindowsRuntimeComponentError("Windows runtime component manifest does not match cef_version.toml.")


def _expect_component_list(manifest: Mapping[str, object]) -> list[object]:
    raw_components = manifest.get("components")
    if not isinstance(raw_components, list) or not raw_components:
        raise WindowsRuntimeComponentError("Windows runtime component manifest has no components.")
    return cast(list[object], raw_components)


def _expect_string_list(mapping: Mapping[str, object], key: str, label: str) -> tuple[str, ...]:
    value = mapping.get(key)
    if not isinstance(value, list) or not value:
        raise WindowsRuntimeComponentError(f"{label}.{key} must be a non-empty string list.")
    result: list[str] = []
    for item in cast(list[object], value):
        if not isinstance(item, str) or not item:
            raise WindowsRuntimeComponentError(f"{label}.{key} must be a non-empty string list.")
        result.append(item)
    return tuple(result)


def _parse_component(raw_component: object, index: int) -> _ComponentRecord:
    label = f"components[{index}]"
    component = _expect_mapping(raw_component, label)
    if frozenset(component) != _COMPONENT_KEYS:
        raise WindowsRuntimeComponentError(f"{label} contains unexpected fields.")
    package_path_text = _expect_string(component, "package_path", label)
    size = component.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise WindowsRuntimeComponentError(f"{label}.size must be a positive integer.")
    _expect_string(component, "version", label)
    _expect_string(component, "authenticode", label)
    return _ComponentRecord(
        package_path_text=package_path_text,
        package_path=_safe_relative_path(package_path_text, f"{label}.package_path"),
        source_path=_safe_relative_path(_expect_string(component, "source_path", label), f"{label}.source_path"),
        size=size,
        sha256=_expect_sha256(component, "sha256", label),
        license_coverage=_expect_string_list(component, "license_coverage", label),
    )


def _validate_notice_coverage(record: _ComponentRecord, license_dir: Path) -> None:
    for license_name in record.license_coverage:
        license_path = license_dir / _safe_relative_path(license_name, "license_coverage")
        if not license_path.is_file() or license_path.stat().st_size == 0:
            raise WindowsRuntimeComponentError(
                f"Missing notice coverage for {record.package_path_text}: {license_name}"
            )


def _validate_component_file(record: _ComponentRecord, path: Path, role: str) -> None:
    if not path.is_file() or path.stat().st_size != record.size:
        raise WindowsRuntimeComponentError(f"{role} size mismatch for {record.package_path_text}: {path}")
    if sha256_file(path) != record.sha256:
        raise WindowsRuntimeComponentError(f"{role} SHA-256 mismatch for {record.package_path_text}: {path}")


def _validate_component_file_set(seen_paths: set[str]) -> None:
    expected_paths = set(WINDOWS_RUNTIME_COMPONENT_PATHS)
    if seen_paths == expected_paths:
        return
    missing = sorted(expected_paths - seen_paths)
    extra = sorted(seen_paths - expected_paths)
    detail = missing[0] if missing else extra[0]
    raise WindowsRuntimeComponentError(f"Windows runtime component manifest file set mismatch: {detail}")


def _validate_runtime_dlls(package_root: Path) -> None:
    allowed = {name.casefold() for name in (*WINDOWS_RUNTIME_COMPONENT_PATHS, WINDOWS_HELPER_DLL_NAME)}
    for path in package_root.iterdir():
        if path.suffix.lower() == ".dll" and path.name.casefold() not in allowed:
            raise WindowsRuntimeComponentError(f"Unlisted Windows runtime DLL in the package: {path.name}")


def validate_windows_runtime_components(
    *,
    cef_root: Path | None,
    package_root: Path,
    license_dir: Path,
    manifest_path: Path = WINDOWS_COMPONENT_MANIFEST_SOURCE,
) -> None:
    """Verify every pinned CEF/Chromium Windows sidecar and its notice coverage."""

    manifest = _load_manifest(manifest_path)
    _validate_distribution(manifest)
    _validate_runtime_dlls(package_root)
    seen_paths: set[str] = set()
    for index, raw_component in enumerate(_expect_component_list(manifest)):
        record = _parse_component(raw_component, index)
        if record.package_path_text in seen_paths:
            raise WindowsRuntimeComponentError(f"Duplicate Windows runtime component: {record.package_path_text}")
        seen_paths.add(record.package_path_text)
        _validate_notice_coverage(record, license_dir)
        if cef_root is not None:
            _validate_component_file(record, cef_root / record.source_path, "CEF source")
        _validate_component_file(record, package_root / record.package_path, "runtime package")
    _validate_component_file_set(seen_paths)


__all__ = [
    "WINDOWS_COMPONENT_MANIFEST_SOURCE",
    "WINDOWS_RUNTIME_COMPONENT_PATHS",
    "WINDOWS_RUNTIME_LEGAL_FILENAMES",
    "WindowsRuntimeComponentError",
    "install_windows_runtime_legal_files",
    "validate_windows_runtime_legal_sources",
    "validate_windows_runtime_components",
]
