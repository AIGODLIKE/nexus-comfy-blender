# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Build and deeply verify the public macOS runtime ZIP."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path, PurePosixPath
from typing import Final, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_REPO_ROOT = cast(Path, _repo_root_module.REPO_ROOT)
_ensure_repo_root_on_path()

from nexus_web.build_scripts._shared.runtime_licenses import (  # noqa: E402
    COMMON_LEGAL_FILENAMES,
    GODWINMIX_NOTICES,
    PROJECT_APACHE_FILENAME,
    PROJECT_GPL_FILENAME,
    PROJECT_NOTICE_FILENAME,
    RUNTIME_LICENSE_DIR_NAME,
    RuntimeLicensePackagingError,
    archive_records,
    third_party_archives,
    uses_godwinmix_materials,
    validate_runtime_legal_files,
)
from nexus_web.build_scripts.generators.release_version import (  # noqa: E402
    ReleaseVersionError,
    assert_release_version_current,
)
from nexus_web.contracts.availability import WebRuntimePackageStatus  # noqa: E402
from nexus_web.identity.runtime import MACOS_RUNTIME_APP_NAME  # noqa: E402
from nexus_web.runtime.availability.package.file_operations import sha256_file  # noqa: E402
from nexus_web.runtime.availability.package.install import public_runtime_layout  # noqa: E402
from nexus_web.runtime.availability.package.macos import (  # noqa: E402
    MacOSRuntimeIdentity,
    MacOSRuntimeIdentityError,
    expected_macos_runtime_identity,
    load_macos_runtime_identity,
    macos_runtime_identity_path,
    validate_macos_runtime_app_icon,
    validate_macos_runtime_package,
)
from nexus_web.runtime.availability.package.metadata import (  # noqa: E402
    MACOS_RUNTIME_RELEASE_VERSION,
    parse_runtime_release,
    read_runtime_release,
    release_version_key,
    runtime_release_relative_path,
)
from nexus_web.runtime.availability.package.public_runtime import (  # noqa: E402
    PublicRuntimePackageLayout,
    resolve_current_runtime_package,
)
from nexus_web.runtime_downloader.model import JobSource  # noqa: E402
from nexus_web.runtime_downloader.package import (  # noqa: E402
    PackageArtifactInput,
    PackageError,
    PackageHooks,
    prepare_runtime_package,
)
from nexus_web.runtime_downloader.update_model import compatibility_identity  # noqa: E402

_MACOS_LICENSE_DIR: Final = Path("Contents", "Resources", RUNTIME_LICENSE_DIR_NAME)
_SOURCE_IDENTITY_RE: Final = re.compile(r"(?:[0-9a-f]{40}|archive)\+sha256:[0-9a-f]{64}")
_VERIFY_JOB_ID: Final = "0123456789abcdef"


class MacOSRuntimePackagingError(RuntimeError):
    """Raised when the macOS runtime ZIP cannot be produced safely."""


@dataclass(frozen=True, slots=True)
class MacOSRuntimePackageResult:
    zip_path: Path
    zip_sha256: str
    unpacked_size_bytes: int
    source_identity: str
    runtime_version: str


def _write_stdout(message: str) -> None:
    sys.stdout.write(message + "\n")


def _write_stderr(message: str) -> None:
    sys.stderr.write(message + "\n")


def _release_version_text() -> str:
    try:
        return assert_release_version_current(repo_root=_REPO_ROOT).text
    except ReleaseVersionError as exc:
        raise MacOSRuntimePackagingError(str(exc)) from exc


def _current_public_runtime_app() -> Path:
    layout = public_runtime_layout("macos", "arm64")
    resolution = resolve_current_runtime_package(layout)
    if resolution.status != WebRuntimePackageStatus.AVAILABLE or resolution.package_root is None:
        raise MacOSRuntimePackagingError(f"Current macOS public runtime is unavailable: {resolution.message}")
    return resolution.package_root


def _default_zip_name(identity: MacOSRuntimeIdentity) -> str:
    return (
        f"nexus-web-ui-runtime-macos-arm64-{MACOS_RUNTIME_RELEASE_VERSION}"
        f"-p{identity.web_protocol}-a{identity.bridge_abi}-s{identity.built_from_commit.rsplit(':', 1)[-1][:24]}.zip"
    )


def _is_macos_metadata_part(part: str) -> bool:
    folded = part.casefold()
    return folded in {"__macosx", ".ds_store"} or part.startswith("._")


def _assert_source_tree_has_no_metadata_payload(app: Path) -> None:
    for path in app.rglob("*"):
        relative = path.relative_to(app)
        if any(_is_macos_metadata_part(part) for part in relative.parts):
            raise MacOSRuntimePackagingError(f"macOS runtime contains forbidden metadata payload: {relative}")


def _assert_publishable_source_identity(identity: MacOSRuntimeIdentity) -> None:
    if _SOURCE_IDENTITY_RE.fullmatch(identity.built_from_commit) is None:
        raise MacOSRuntimePackagingError(
            "macOS runtime source identity must identify the original frozen source content."
        )
    if identity.build_kind != "release":
        raise MacOSRuntimePackagingError("macOS runtime ZIP requires a Release build.")


def _verify_codesign(app: Path) -> None:
    from nexus_web.runtime.availability.package.macos_build_proof import (
        MacOSBuildProofError,
        verify_macos_build_signature,
    )

    try:
        verify_macos_build_signature(app)
    except MacOSBuildProofError as exc:
        raise MacOSRuntimePackagingError(str(exc)) from exc


# Exact notices in the two signed dual-license packages.
_DUAL_LICENSE_NOTICES: Final = {
    "0.2.14": "98830a0967d01b6f8446b4ab7680a4f764e007597caac9de636066f84da7300a",
    "0.2.15": "db9a93eb07c909df696d20832ddef9d8a9ef8c64f74f4f1d84fca85d3e03bfa7",
}

_HISTORICAL_NOTICES: Final = {
    **_DUAL_LICENSE_NOTICES,
    "0.2.16": "5a90713ceccd09af31ae43c21856ca83dfef63406a8f5c04262905dadbe7e900",
}


def _project_licenses(release: str | None) -> tuple[str, ...]:
    if release is None or release_version_key(release) < (0, 2, 14):
        return (PROJECT_GPL_FILENAME,)
    if release in _DUAL_LICENSE_NOTICES:
        return (PROJECT_GPL_FILENAME, PROJECT_APACHE_FILENAME)
    return (PROJECT_APACHE_FILENAME,)


def _requires_source_archives(release: str | None) -> bool:
    return release is not None and release_version_key(release) >= (0, 2, 17)


def _validate_app_legal_files(app: Path) -> None:
    release = read_runtime_release(app, "macos")
    licenses = _project_licenses(release)
    directory = app / _MACOS_LICENSE_DIR
    godwinmix = uses_godwinmix_materials("macos", release)
    source = _REPO_ROOT / "nexus_web/cef/packaging/licenses"
    notice = (source / "godwinmix" if godwinmix else source) / PROJECT_NOTICE_FILENAME
    validate_runtime_legal_files(
        directory,
        apache_repo_root=_REPO_ROOT if PROJECT_APACHE_FILENAME in licenses else None,
        project_notice=notice
        if licenses == (PROJECT_APACHE_FILENAME,) and release not in _HISTORICAL_NOTICES
        else None,
        project_licenses=licenses,
        godwinmix_notice_dir=notice.parent if godwinmix else None,
    )
    if _requires_source_archives(release):
        third_party_archives(directory, "macos", godwinmix=godwinmix)
    if (
        release in _HISTORICAL_NOTICES
        and sha256_file(directory / PROJECT_NOTICE_FILENAME) != _HISTORICAL_NOTICES[release]
    ):
        raise RuntimeLicensePackagingError("Historical macOS runtime notice differs from its original signed package.")


def _validate_source_app(app: Path) -> MacOSRuntimeIdentity:
    if app.name != MACOS_RUNTIME_APP_NAME or not app.is_dir():
        raise MacOSRuntimePackagingError(f"macOS runtime must be an existing {MACOS_RUNTIME_APP_NAME}: {app}")
    _assert_source_tree_has_no_metadata_payload(app)
    try:
        identity = load_macos_runtime_identity(
            macos_runtime_identity_path(app), expectation=expected_macos_runtime_identity()
        )
        validate_macos_runtime_package(app, identity, verify_hashes=True)
    except MacOSRuntimeIdentityError as exc:
        raise MacOSRuntimePackagingError(f"macOS runtime identity validation failed: {exc}") from exc
    _release_version_text()
    if not validate_macos_runtime_app_icon(app):
        raise MacOSRuntimePackagingError("macOS runtime app icon is missing or invalid.")
    try:
        _validate_app_legal_files(app)
    except RuntimeLicensePackagingError as exc:
        raise MacOSRuntimePackagingError(str(exc)) from exc
    _assert_publishable_source_identity(identity)
    _verify_codesign(app)
    from nexus_web.build_scripts.macos.build_proof import validate_macos_proof_source

    try:
        validate_macos_proof_source(app, repo_root=_REPO_ROOT)
    except ValueError as exc:
        raise MacOSRuntimePackagingError(str(exc)) from exc
    return identity


def _create_zip_with_ditto(app: Path, zip_path: Path) -> None:
    ditto = shutil.which("ditto")
    if ditto is None:
        raise MacOSRuntimePackagingError("ditto is required to package the macOS runtime.")
    command = (ditto, "-c", "-k", "--norsrc", "--keepParent", str(app), str(zip_path))
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    if completed.returncode == 0 and zip_path.is_file():
        return
    detail = completed.stderr.strip() or completed.stdout.strip() or f"ditto exited {completed.returncode}"
    raise MacOSRuntimePackagingError(f"macOS runtime ZIP creation failed: {detail}")


def _archive_members(zip_path: Path) -> tuple[tuple[zipfile.ZipInfo, ...], str | None]:
    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            members = tuple(archive.infolist())
            release_name = f"{MACOS_RUNTIME_APP_NAME}/{runtime_release_relative_path('macos').as_posix()}"
            if release_name not in archive.namelist():
                return members, None
            if archive.getinfo(release_name).file_size > 1024:
                raise MacOSRuntimePackagingError("Invalid runtime release metadata size.")
            return members, parse_runtime_release(archive.read(release_name).decode("utf-8"))
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP cannot be read: {exc}") from exc


def _validated_archive_parts(name: str) -> tuple[str, ...]:
    if "\\" in name or "\0" in name or name.startswith("/"):
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP contains an unsafe member: {name!r}")
    parts = name.split("/")
    if parts and parts[-1] == "":
        parts = parts[:-1]
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP contains an unsafe member: {name!r}")
    if any(_is_macos_metadata_part(part) for part in parts):
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP contains forbidden macOS archive metadata: {name}")
    return tuple(parts)


def _archive_files(members: tuple[zipfile.ZipInfo, ...]) -> dict[str, zipfile.ZipInfo]:
    if not members:
        raise MacOSRuntimePackagingError("macOS runtime ZIP is empty.")
    files: dict[str, zipfile.ZipInfo] = {}
    for info in members:
        parts = _validated_archive_parts(info.filename)
        if parts[0] != MACOS_RUNTIME_APP_NAME:
            raise MacOSRuntimePackagingError(f"macOS runtime ZIP has an invalid top-level root: {info.filename}")
        if len(parts) > 1 and parts[1] == MACOS_RUNTIME_APP_NAME:
            raise MacOSRuntimePackagingError("macOS runtime ZIP contains a nested duplicate app root.")
        if not info.is_dir():
            files[PurePosixPath(*parts).as_posix()] = info
    return files


def validate_macos_runtime_zip_structure(zip_path: Path) -> None:
    """Reject unsafe roots, macOS metadata payloads, and incomplete legal files."""

    members, release = _archive_members(zip_path)
    files = _archive_files(members)
    prefix = f"{MACOS_RUNTIME_APP_NAME}/"
    licenses = _project_licenses(release)
    legal_names = (*licenses, *COMMON_LEGAL_FILENAMES)
    godwinmix = uses_godwinmix_materials("macos", release)
    if godwinmix:
        legal_names += GODWINMIX_NOTICES
    if _requires_source_archives(release):
        legal_names += tuple(name for name, _ in archive_records("macos", godwinmix=godwinmix))
    if (
        PROJECT_GPL_FILENAME not in licenses
        and prefix + (_MACOS_LICENSE_DIR / PROJECT_GPL_FILENAME).as_posix() in files
    ):
        raise MacOSRuntimePackagingError("Unexpected project GPL license in Apache-only runtime ZIP.")
    required = (
        prefix
        + macos_runtime_identity_path(Path(MACOS_RUNTIME_APP_NAME)).relative_to(MACOS_RUNTIME_APP_NAME).as_posix(),
        *(prefix + (_MACOS_LICENSE_DIR / filename).as_posix() for filename in legal_names),
    )
    missing = tuple(name for name in required if name not in files)
    if missing:
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP is missing a required file: {missing[0]}")
    empty_legal = tuple(name for name in required[-len(legal_names) :] if files[name].file_size == 0)
    if empty_legal:
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP contains an empty legal file: {empty_legal[0]}")


def _verification_layout(root: Path) -> PublicRuntimePackageLayout:
    return PublicRuntimePackageLayout(
        platform_name="macos",
        arch="arm64",
        platform_slug="macos-arm64",
        channel="v1",
        root=root,
        versions_dir=root / "versions",
        staging_dir=root / "staging",
        current_pointer_path=root / "current.json",
        lock_path=root / "install.lock",
        package_leaf_name=MACOS_RUNTIME_APP_NAME,
    )


def _validate_built_zip(
    zip_path: Path,
    *,
    source_identity: MacOSRuntimeIdentity,
    verification_root: Path,
) -> tuple[str, int]:
    validate_macos_runtime_zip_structure(zip_path)
    layout = _verification_layout(verification_root)
    hooks = PackageHooks(
        check_control=lambda _stage: None,
        report_stage=lambda _stage: None,
    )
    try:
        prepared = prepare_runtime_package(
            zip_path=zip_path,
            source=JobSource.LOCAL,
            layout=layout,
            job_id=_VERIFY_JOB_ID,
            identity=compatibility_identity(source_identity),
            artifact=PackageArtifactInput(),
            hooks=hooks,
        )
    except PackageError as exc:
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP extraction validation failed: {exc}") from exc
    extracted_app = prepared.staging_path / MACOS_RUNTIME_APP_NAME
    try:
        extracted_identity = load_macos_runtime_identity(macos_runtime_identity_path(extracted_app))
        _validate_app_legal_files(extracted_app)
    except (MacOSRuntimeIdentityError, RuntimeLicensePackagingError) as exc:
        raise MacOSRuntimePackagingError(f"macOS runtime ZIP extracted metadata validation failed: {exc}") from exc
    if extracted_identity != source_identity:
        raise MacOSRuntimePackagingError("macOS runtime ZIP source identity changed during packaging.")
    _verify_codesign(extracted_app)
    actual_sha256 = sha256_file(zip_path)
    if prepared.zip_sha256 != actual_sha256:
        raise MacOSRuntimePackagingError("macOS runtime ZIP SHA-256 changed during verification.")
    return actual_sha256, prepared.unpacked_size_bytes


def build_macos_runtime_package(
    *,
    app: Path | None = None,
    output_dir: Path | None = None,
    output_path: Path | None = None,
) -> MacOSRuntimePackageResult:
    """Build one locally verified macOS runtime ZIP without publishing it."""

    if sys.platform != "darwin":
        raise MacOSRuntimePackagingError("macOS runtime ZIP packaging requires a macOS host.")
    if output_path is not None and output_dir is not None:
        raise MacOSRuntimePackagingError("--output and --output-dir cannot be used together.")
    source_app = _current_public_runtime_app() if app is None else app.expanduser().resolve()
    identity = _validate_source_app(source_app)
    target_dir = Path.home() / "Desktop" if output_dir is None else output_dir.expanduser().resolve()
    zip_path = (
        output_path.expanduser().resolve() if output_path is not None else target_dir / _default_zip_name(identity)
    )
    if zip_path.suffix.lower() != ".zip":
        raise MacOSRuntimePackagingError("macOS runtime output must be a .zip file.")
    if zip_path.exists():
        raise MacOSRuntimePackagingError(f"macOS runtime output already exists: {zip_path}")
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".nexus-runtime-package-", dir=zip_path.parent) as temp_dir:
        temp_root = Path(temp_dir)
        temp_zip = temp_root / zip_path.name
        if read_runtime_release(source_app, "macos") != MACOS_RUNTIME_RELEASE_VERSION:
            raise MacOSRuntimePackagingError(
                "Runtime release materials changed; assemble and sign a new candidate first."
            )
        _create_zip_with_ditto(source_app, temp_zip)
        zip_sha256, unpacked_size_bytes = _validate_built_zip(
            temp_zip,
            source_identity=identity,
            verification_root=temp_root / "verification",
        )
        # Both paths share a filesystem; link publishes the verified bytes
        # atomically and refuses a target created by another packager.
        try:
            os.link(temp_zip, zip_path)
        except FileExistsError as exc:
            raise MacOSRuntimePackagingError(f"macOS runtime output already exists: {zip_path}") from exc

    return MacOSRuntimePackageResult(
        zip_path=zip_path,
        zip_sha256=zip_sha256,
        unpacked_size_bytes=unpacked_size_bytes,
        source_identity=identity.built_from_commit,
        runtime_version=MACOS_RUNTIME_RELEASE_VERSION,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", default=None, help="Signed runtime app. Defaults to the active public runtime.")
    parser.add_argument("--output-dir", default=None, help="Directory for the generated ZIP. Defaults to Desktop.")
    parser.add_argument("--output", default=None, help="Exact ZIP path to create.")
    args = parser.parse_args(argv)
    try:
        result = build_macos_runtime_package(
            app=None if args.app is None else Path(args.app),
            output_dir=None if args.output_dir is None else Path(args.output_dir),
            output_path=None if args.output is None else Path(args.output),
        )
    except (MacOSRuntimePackagingError, OSError) as exc:
        _write_stderr(str(exc))
        return 1
    _write_stdout(f"Built verified macOS runtime ZIP: {result.zip_path}")
    _write_stdout(f"SHA-256: {result.zip_sha256}")
    _write_stdout(f"Source identity: {result.source_identity}")
    _write_stdout(f"Unpacked bytes: {result.unpacked_size_bytes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "MacOSRuntimePackageResult",
    "MacOSRuntimePackagingError",
    "build_macos_runtime_package",
    "validate_macos_runtime_zip_structure",
]
