"""Copy and validate legal files required by distributable runtime packages."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Final, Literal

from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.metadata import read_runtime_release, release_version_key

RUNTIME_LICENSE_DIR_NAME: Final = "licenses"
PROJECT_APACHE_FILENAME: Final = "NEXUS_UI_WEB_APACHE-2.0.txt"
PROJECT_GPL_FILENAME: Final = "NEXUS_UI_WEB_GPL-3.0.txt"
PROJECT_NOTICE_FILENAME: Final = "NEXUS_UI_WEB_NOTICE.txt"
CEF_LICENSE_FILENAME: Final = "LICENSE.txt"
CHROMIUM_CREDITS_FILENAME: Final = "CREDITS.html"
COMMON_LEGAL_FILENAMES: Final = (
    PROJECT_NOTICE_FILENAME,
    CEF_LICENSE_FILENAME,
    CHROMIUM_CREDITS_FILENAME,
)

RUNTIME_LEGAL_FILENAMES: Final = (PROJECT_GPL_FILENAME, *COMMON_LEGAL_FILENAMES)
_BOTH_PROJECT_LICENSES: Final = (PROJECT_GPL_FILENAME, PROJECT_APACHE_FILENAME)

_FIRST_APACHE_RELEASE: Final = {"macos": (0, 2, 14), "windows": (0, 2, 13)}
_FIRST_GODWINMIX_RELEASE: Final = {"macos": (0, 2, 25), "windows": (0, 2, 23)}


# Exact upstream inputs are cached beside the two unpacked SDKs.
_FFMPEG_ARCHIVE: Final = (
    "ffmpeg-ad41607c61898cf7150e0fb20fe4bbabd44922a3.tar.gz",
    "beea2875217ae5170ee245caffd09d4360fe4ead07b3002c0a51e40fba3855e9",
)
_CEF_ARCHIVES: Final = {
    "macos": (
        "cef-a61e9a5c7b50330dbf35c559c37be9927a8ae5b3.tar.gz",
        "1fc7bf96dab319f09e8fc3b3193ea6871e4de8a1ed517e8704e13f81ad69a92a",
    ),
    "windows": (
        "cef-c1a097eaa7738483abe2ea9d6297a937d6a884c0.tar.gz",
        "7472e96eef44ee68e13af65601504c0b60adc8be867e1b135d81b1191802d15f",
    ),
}
GODWINMIX_NOTICES: Final = ("GODWINMIX_CEF_NOTICE_zh.md", "GODWINMIX_CEF_NOTICE_en.md")
_GODWINMIX_ARCHIVES: Final = (
    (
        "cef-14c5a089e8452874cb1a556dc3fde26ed2d87723.tar.gz",
        "38abc4abef529a8d35d746688f39358405d52321651b6e8d3b1d190a16c8e52b",
    ),
    (
        "ffmpeg-a06d51a20a28f980b2ddc6b7d73d69b2d29bf323.tar.gz",
        "ba67d7ce57ebed899d696bdb362c8fa2ff5c3f09fb1e5206105f3ab90946850a",
    ),
    (
        "godwinmix-build-acfb55b74f6b6b9212a94a59d201127cf32390a2.tar.gz",
        "28f79461a48e94155ff04bbf8231527920a41adc12fa1cd32b87a5debb3daf5c",
    ),
)


class RuntimeLicensePackagingError(RuntimeError):
    """Raised when a runtime legal file is unavailable or empty."""


def uses_godwinmix_materials(platform: str, release: str | None) -> bool:
    return release is not None and release_version_key(release) >= _FIRST_GODWINMIX_RELEASE[platform]


def archive_records(platform: str, *, godwinmix: bool) -> tuple[tuple[str, str], ...]:
    return _GODWINMIX_ARCHIVES if godwinmix else (_CEF_ARCHIVES[platform], _FFMPEG_ARCHIVE)


def third_party_archives(directory: Path, platform: str, *, godwinmix: bool = True) -> tuple[Path, ...]:
    files: list[Path] = []
    for name, expected in archive_records(platform, godwinmix=godwinmix):
        archive = directory / name
        if archive.is_symlink() or not archive.is_file() or sha256_file(archive) != expected:
            raise RuntimeLicensePackagingError(f"Missing or incorrect third-party archive: {archive}")
        files.append(archive)
    return tuple(files)


def project_legal_sources(
    repo_root: Path, licenses: tuple[str, ...] = _BOTH_PROJECT_LICENSES
) -> tuple[tuple[Path, str], ...]:
    sources = (
        (repo_root / "COPYING", PROJECT_GPL_FILENAME),
        (repo_root / "nexus_web" / "LICENSE", PROJECT_APACHE_FILENAME),
    )
    return tuple((path, name) for path, name in sources if name in licenses)


def runtime_uses_apache_license(package_root: Path, platform: Literal["macos", "windows"]) -> bool:
    release = read_runtime_release(package_root, platform)
    return release is not None and release_version_key(release) >= _FIRST_APACHE_RELEASE[platform]


def _superseded_archives(license_dir: Path) -> tuple[tuple[Path, str], ...]:
    return tuple(
        (license_dir / name, digest)
        for name, digest in (*_CEF_ARCHIVES.values(), _FFMPEG_ARCHIVE)
        if (license_dir / name).exists() or (license_dir / name).is_symlink()
    )


def remove_superseded_legal_files(license_dir: Path, *, repo_root: Path, apache_only: bool) -> None:
    """Remove only verified originals from a reused build output."""
    obsolete = list(_superseded_archives(license_dir))
    old_gpl = license_dir / PROJECT_GPL_FILENAME
    if apache_only and (old_gpl.exists() or old_gpl.is_symlink()):
        obsolete.append((old_gpl, sha256_file(repo_root / "COPYING")))
    for path, digest in obsolete:
        if path.is_symlink() or not path.is_file() or sha256_file(path) != digest:
            raise RuntimeLicensePackagingError(f"Unexpected existing legal file: {path}")
    for path, _ in obsolete:
        path.unlink()


def install_runtime_legal_files(
    *,
    repo_root: Path,
    project_notice: Path,
    cef_root: Path,
    license_dir: Path,
) -> None:
    """Copy all legal files required by a distributable runtime package."""

    if not project_notice.is_file():
        raise RuntimeLicensePackagingError(f"Runtime project notice is missing: {project_notice}")
    apache_only = "SPDX-License-Identifier: Apache-2.0" in project_notice.read_text(encoding="utf-8").splitlines()
    licenses = (PROJECT_APACHE_FILENAME,) if apache_only else _BOTH_PROJECT_LICENSES
    sources = (
        *project_legal_sources(repo_root, licenses),
        (project_notice, PROJECT_NOTICE_FILENAME),
        (cef_root / "LICENSE.txt", CEF_LICENSE_FILENAME),
        (cef_root / "CREDITS.html", CHROMIUM_CREDITS_FILENAME),
        *((project_notice.parent / name, name) for name in GODWINMIX_NOTICES),
    )
    platform = "windows" if project_notice.name == "WINDOWS_PROJECT_NOTICE.txt" else "macos"
    for archive in third_party_archives(repo_root / "CEF" / "upstream", platform):
        sources += ((archive, archive.name),)
    for source, _destination_name in sources:
        if not source.is_file() or source.stat().st_size == 0:
            raise RuntimeLicensePackagingError(f"Runtime legal source is missing or empty: {source}")

    license_dir.mkdir(parents=True, exist_ok=True)
    remove_superseded_legal_files(license_dir, repo_root=repo_root, apache_only=apache_only)
    for source, destination_name in sources:
        shutil.copy2(source, license_dir / destination_name)
    validate_runtime_legal_files(
        license_dir,
        cef_root=cef_root,
        apache_repo_root=repo_root,
        project_licenses=licenses,
        project_notice=project_notice,
        godwinmix_notice_dir=project_notice.parent,
    )


def validate_runtime_legal_files(
    license_dir: Path,
    *,
    cef_root: Path | None = None,
    apache_repo_root: Path | None = None,
    project_licenses: tuple[str, ...] | None = None,
    project_notice: Path | None = None,
    godwinmix_notice_dir: Path | None = None,
) -> None:
    """Validate legacy legal files and compare any explicitly selected legal sources."""

    if project_licenses is None:
        project_licenses = (PROJECT_GPL_FILENAME,) if apache_repo_root is None else _BOTH_PROJECT_LICENSES
    old_gpl = license_dir / PROJECT_GPL_FILENAME
    if PROJECT_GPL_FILENAME not in project_licenses and (old_gpl.exists() or old_gpl.is_symlink()):
        raise RuntimeLicensePackagingError(f"Unexpected project GPL license in Apache-only runtime: {old_gpl}")
    for filename in (*project_licenses, *COMMON_LEGAL_FILENAMES):
        path = license_dir / filename
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeLicensePackagingError(f"Runtime package legal file is missing or empty: {path}")

    sources = () if apache_repo_root is None else project_legal_sources(apache_repo_root, project_licenses)
    if project_notice is not None:
        sources += ((project_notice, PROJECT_NOTICE_FILENAME),)
    if godwinmix_notice_dir is not None:
        _validate_godwinmix_notices(license_dir, godwinmix_notice_dir)
    if cef_root is not None:
        validate_cef_legal_files(license_dir, cef_root)
    for source, filename in sources:
        _compare_legal_file(source, license_dir / filename)


def validate_cef_legal_files(license_dir: Path, cef_root: Path) -> None:
    for filename in (CEF_LICENSE_FILENAME, CHROMIUM_CREDITS_FILENAME):
        _compare_legal_file(cef_root / filename, license_dir / filename)


def _validate_godwinmix_notices(license_dir: Path, source_dir: Path) -> None:
    stale = _superseded_archives(license_dir)
    if stale:
        raise RuntimeLicensePackagingError(f"CEF 150 source archive in a GodwinMix runtime: {stale[0][0].name}")
    for name in GODWINMIX_NOTICES:
        _compare_legal_file(source_dir / name, license_dir / name)


def _compare_legal_file(source: Path, packaged: Path) -> None:
    try:
        source_content = source.read_bytes()
        package_content = packaged.read_bytes()
    except OSError as exc:
        raise RuntimeLicensePackagingError(
            f"Cannot compare runtime legal file {packaged.name} with {source}: {exc}"
        ) from exc
    if not source_content:
        raise RuntimeLicensePackagingError(f"Runtime legal source is empty: {source}")
    if package_content != source_content:
        raise RuntimeLicensePackagingError(
            f"Runtime legal file differs from its source; repackage the runtime: {packaged.name}"
        )


__all__ = [
    "CEF_LICENSE_FILENAME",
    "COMMON_LEGAL_FILENAMES",
    "CHROMIUM_CREDITS_FILENAME",
    "GODWINMIX_NOTICES",
    "PROJECT_APACHE_FILENAME",
    "PROJECT_GPL_FILENAME",
    "PROJECT_NOTICE_FILENAME",
    "RUNTIME_LEGAL_FILENAMES",
    "RUNTIME_LICENSE_DIR_NAME",
    "RuntimeLicensePackagingError",
    "archive_records",
    "install_runtime_legal_files",
    "project_legal_sources",
    "remove_superseded_legal_files",
    "runtime_uses_apache_license",
    "third_party_archives",
    "uses_godwinmix_materials",
    "validate_cef_legal_files",
    "validate_runtime_legal_files",
]
