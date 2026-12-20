# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Build platform-scoped test or unsigned distribution packages."""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import stat
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Final, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_write = cast(Callable[[str], None], _repo_root_module.write_line)
_repo_relative_path = cast(Callable[[str], Path], _repo_root_module.repo_relative_path)

_REPO_ROOT = cast(Path, _repo_root_module.REPO_ROOT)
_ensure_repo_root_on_path()

from nexus_web.build_scripts._shared.runtime_licenses import RuntimeLicensePackagingError  # noqa: E402
from nexus_web.build_scripts.generators.provider_build import check_build
from nexus_web.build_scripts.generators.release_version import (  # noqa: E402
    ReleaseVersionError,
    assert_release_version_current,
)
from nexus_web.build_scripts.generators.websdk import websdk_outputs_are_current  # noqa: E402
from nexus_web.build_scripts.macos.package_text import (  # noqa: E402
    macos_install_command_text,
    macos_readme_text,
)
from nexus_web.build_scripts.windows.build_proof import validate_windows_build_proof_source  # noqa: E402
from nexus_web.build_scripts.windows.package_text import (  # noqa: E402
    windows_install_bat_text,
    windows_readme_text,
)
from nexus_web.build_scripts.windows.runtime_components import (  # noqa: E402
    WindowsRuntimeComponentError,
    validate_windows_runtime_legal_sources,
)
from nexus_web.contracts.availability import WebRuntimePackageStatus  # noqa: E402
from nexus_web.identity.build_validation import BuildIdentityError, check_delivery_reader, framework_paths
from nexus_web.identity.runtime import (  # noqa: E402
    BLENDER_EXTENSION_ID,
    MACOS_RUNTIME_APP_NAME,
    WINDOWS_RUNTIME_DIR_NAME,
)
from nexus_web.runtime.availability.package.install import (  # noqa: E402
    native_layout_for_public_runtime,
    public_runtime_layout,
    validate_staged_public_runtime_package,
)
from nexus_web.runtime.availability.package.macos import (  # noqa: E402
    MACOS_INFO_PLIST,
    MACOS_RUNTIME_BUNDLE_IDENTIFIER,
    MACOS_RUNTIME_EXECUTABLE,
    MACOS_WEB_PROTOCOL_PLIST_KEY,
    expected_macos_runtime_identity,
    load_macos_runtime_identity,
    macos_runtime_identity_path,
    validate_macos_runtime_app_icon,
    validate_macos_runtime_package,
)
from nexus_web.runtime.availability.package.metadata import CURRENT_WEB_PROTOCOL  # noqa: E402
from nexus_web.runtime.availability.package.public_runtime import resolve_current_runtime_package  # noqa: E402
from nexus_web.runtime.availability.package.windows import (  # noqa: E402
    WINDOWS_RUNTIME_LICENSE_DIR,
    WindowsRuntimeIdentityError,
    expected_windows_runtime_identity,
    load_windows_runtime_identity,
    runtime_identity_path,
    validate_windows_runtime_package_deep,
)
from nexus_web.runtime.availability.package.windows_build_proof import (  # noqa: E402
    WindowsBuildProofError,
    validate_windows_runtime_build_proof_identity,
)

_DEFAULT_OUTPUT_ROOT: Final = Path.home() / "Desktop"
_MANIFEST_PATH: Final = _REPO_ROOT / "blender_manifest.toml"
_DEFAULT_MACOS_PACKAGE_DIR_NAME: Final = "NexusUIWeb-Mac测试包"
_DEFAULT_WINDOWS_PACKAGE_DIR_NAME: Final = "NexusUIWeb-Windows测试包"
_DEFAULT_MACOS_DISTRIBUTION_DIR_NAME: Final = "NexusUIWeb-Mac发行包"
_DEFAULT_WINDOWS_DISTRIBUTION_DIR_NAME: Final = "NexusUIWeb-Windows发行包"
_MACOS_INSTALL_SCRIPT_NAME: Final = "安装运行包.command"
_WINDOWS_INSTALL_SCRIPT_NAME: Final = "安装运行包.bat"
_README_NAME: Final = "说明.md"


class PackageBuildError(RuntimeError):
    """Raised when a test or distribution package cannot be produced."""


@dataclass(frozen=True, slots=True)
class PackageBuildResult:
    """Generated platform package paths."""

    package_dir: Path
    extension_zip_path: Path | None
    runtime_package_root: Path
    install_script_path: Path
    readme_path: Path
    copied_runtime_bytes: int


def build_macos_internal_test_package(
    *,
    output_root: Path = _DEFAULT_OUTPUT_ROOT,
    runtime_package_root: Path | None = None,
) -> PackageBuildResult:
    """Create a macOS internal test package directory."""

    return _build_macos_package(
        output_root=output_root,
        runtime_package_root=runtime_package_root,
        distribution=False,
    )


def build_macos_distribution_package(
    *,
    output_root: Path = _DEFAULT_OUTPUT_ROOT,
    runtime_package_root: Path | None = None,
) -> PackageBuildResult:
    """Create a macOS unsigned distribution package directory."""

    return _build_macos_package(
        output_root=output_root,
        runtime_package_root=runtime_package_root,
        distribution=True,
    )


def _build_macos_package(
    *,
    output_root: Path,
    runtime_package_root: Path | None,
    distribution: bool,
) -> PackageBuildResult:
    """Create one validated macOS package directory."""

    version = _checked_release_version()
    manifest = _read_manifest(_MANIFEST_PATH)
    if _read_manifest_string(manifest, "version") != version:
        raise PackageBuildError("Release-version check returned a manifest mismatch.")
    source_runtime = runtime_package_root or _current_public_macos_runtime_package()
    _validate_macos_runtime_source(source_runtime)
    if distribution:
        _validate_macos_runtime_signature(source_runtime)
        _validate_distribution_runtime_legal_files(source_runtime)

    package_dir_name = _DEFAULT_MACOS_DISTRIBUTION_DIR_NAME if distribution else _DEFAULT_MACOS_PACKAGE_DIR_NAME
    package_dir = _available_package_dir(output_root / package_dir_name)

    extension_zip_path = None if distribution else package_dir / f"{BLENDER_EXTENSION_ID}-{version}.zip"
    runtime_dest = package_dir / MACOS_RUNTIME_APP_NAME
    install_script_path = package_dir / _MACOS_INSTALL_SCRIPT_NAME
    readme_path = package_dir / _README_NAME

    created = False
    try:
        package_dir.mkdir(parents=True)
        created = True
        if extension_zip_path is not None:
            _write_extension_zip(extension_zip_path, manifest=manifest)
        shutil.copytree(source_runtime, runtime_dest, symlinks=True)
        _write_text_file(install_script_path, macos_install_command_text())
        _make_executable(install_script_path)
        _write_text_file(readme_path, macos_readme_text(version=version, distribution=distribution))
    except (
        OSError,
        PackageBuildError,
        BuildIdentityError,
        ReleaseVersionError,
        tomllib.TOMLDecodeError,
        zipfile.BadZipFile,
    ) as exc:
        if created:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise PackageBuildError(f"Cannot build macOS package: {exc}") from exc

    return PackageBuildResult(
        package_dir=package_dir,
        extension_zip_path=extension_zip_path,
        runtime_package_root=runtime_dest,
        install_script_path=install_script_path,
        readme_path=readme_path,
        copied_runtime_bytes=_directory_size_bytes(runtime_dest),
    )


def build_windows_internal_test_package(
    *,
    output_root: Path = _DEFAULT_OUTPUT_ROOT,
    runtime_package_root: Path | None = None,
) -> PackageBuildResult:
    """Create a Windows internal test package directory."""

    return _build_windows_package(
        output_root=output_root,
        runtime_package_root=runtime_package_root,
        distribution=False,
    )


def build_windows_distribution_package(
    *,
    output_root: Path = _DEFAULT_OUTPUT_ROOT,
    runtime_package_root: Path | None = None,
) -> PackageBuildResult:
    """Create a Windows unsigned distribution package directory."""

    return _build_windows_package(
        output_root=output_root,
        runtime_package_root=runtime_package_root,
        distribution=True,
    )


def _build_windows_package(
    *,
    output_root: Path,
    runtime_package_root: Path | None,
    distribution: bool,
) -> PackageBuildResult:
    """Create one validated Windows package directory."""

    version = _checked_release_version()
    manifest = _read_manifest(_MANIFEST_PATH)
    if _read_manifest_string(manifest, "version") != version:
        raise PackageBuildError("Release-version check returned a manifest mismatch.")
    source_runtime = runtime_package_root or _current_public_windows_runtime_package()
    _validate_windows_runtime_source(source_runtime)

    package_dir_name = _DEFAULT_WINDOWS_DISTRIBUTION_DIR_NAME if distribution else _DEFAULT_WINDOWS_PACKAGE_DIR_NAME
    package_dir = _available_package_dir(output_root / package_dir_name)

    extension_zip_path = None if distribution else package_dir / f"{BLENDER_EXTENSION_ID}-{version}.zip"
    runtime_dest = package_dir / WINDOWS_RUNTIME_DIR_NAME
    install_script_path = package_dir / _WINDOWS_INSTALL_SCRIPT_NAME
    readme_path = package_dir / _README_NAME

    created = False
    try:
        package_dir.mkdir(parents=True)
        created = True
        if extension_zip_path is not None:
            _write_extension_zip(extension_zip_path, manifest=manifest)
        shutil.copytree(source_runtime, runtime_dest, symlinks=True)
        _write_text_file(install_script_path, windows_install_bat_text())
        _write_text_file(readme_path, windows_readme_text(version=version, distribution=distribution))
    except (
        OSError,
        PackageBuildError,
        BuildIdentityError,
        ReleaseVersionError,
        tomllib.TOMLDecodeError,
        zipfile.BadZipFile,
    ) as exc:
        if created:
            shutil.rmtree(package_dir, ignore_errors=True)
        raise PackageBuildError(f"Cannot build Windows package: {exc}") from exc

    return PackageBuildResult(
        package_dir=package_dir,
        extension_zip_path=extension_zip_path,
        runtime_package_root=runtime_dest,
        install_script_path=install_script_path,
        readme_path=readme_path,
        copied_runtime_bytes=_directory_size_bytes(runtime_dest),
    )


def _validate_distribution_runtime_legal_files(app: Path) -> None:
    from nexus_web.build_scripts.macos.package_runtime import _validate_app_legal_files

    try:
        _validate_app_legal_files(app)
    except RuntimeLicensePackagingError as exc:
        raise PackageBuildError(str(exc)) from exc


def _current_public_macos_runtime_package() -> Path:
    native_layout = native_layout_for_public_runtime("macos", "arm64")
    public_layout = public_runtime_layout("macos", "arm64")
    resolution = resolve_current_runtime_package(public_layout)
    if resolution.status != WebRuntimePackageStatus.AVAILABLE or resolution.package_root is None:
        raise PackageBuildError(f"Current macOS public runtime package is unavailable: {resolution.message}")
    if not validate_staged_public_runtime_package(native_layout=native_layout, package_root=resolution.package_root):
        raise PackageBuildError(f"Current macOS public runtime package failed validation: {resolution.package_root}")
    return resolution.package_root


def _current_public_windows_runtime_package() -> Path:
    native_layout = native_layout_for_public_runtime("windows", "x64")
    public_layout = public_runtime_layout("windows", "x64")
    resolution = resolve_current_runtime_package(public_layout)
    if resolution.status != WebRuntimePackageStatus.AVAILABLE or resolution.package_root is None:
        raise PackageBuildError(f"Current Windows public runtime package is unavailable: {resolution.message}")
    if not validate_staged_public_runtime_package(native_layout=native_layout, package_root=resolution.package_root):
        raise PackageBuildError(f"Current Windows public runtime package failed validation: {resolution.package_root}")
    return resolution.package_root


def _read_manifest(path: Path) -> Mapping[str, object]:
    try:
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PackageBuildError(f"Cannot read blender_manifest.toml: {path}") from exc
    return cast(Mapping[str, object], parsed)


def _read_manifest_string(manifest: Mapping[str, object], field_name: str) -> str:
    value = manifest.get(field_name)
    if not isinstance(value, str) or not value:
        raise PackageBuildError(f"blender_manifest.toml is missing {field_name}.")
    return value


def _manifest_build_paths(manifest: Mapping[str, object]) -> tuple[Path, ...]:
    build_object = manifest.get("build")
    if not isinstance(build_object, Mapping):
        raise PackageBuildError("blender_manifest.toml is missing [build].")
    build = cast(Mapping[str, object], build_object)
    raw_paths_object = build.get("paths")
    if not isinstance(raw_paths_object, list):
        raise PackageBuildError("blender_manifest.toml is missing build.paths.")

    paths: list[Path] = []
    raw_paths = cast(list[object], raw_paths_object)
    for raw_path in raw_paths:
        if not isinstance(raw_path, str) or not raw_path:
            raise PackageBuildError("blender_manifest.toml build.paths contains a non-string path.")
        relative_path = Path(raw_path)
        _validate_manifest_relative_path(relative_path)
        if not (_REPO_ROOT / relative_path).is_file():
            raise PackageBuildError(f"Manifest path does not exist: {raw_path}")
        paths.append(relative_path)
    return tuple(paths)


def _validate_manifest_relative_path(path: Path) -> None:
    if path.is_absolute() or ".." in path.parts:
        raise PackageBuildError(f"Manifest path is not a safe relative file path: {path}")


def _available_package_dir(base_dir: Path) -> Path:
    if not base_dir.exists():
        return base_dir
    for index in range(2, 100):
        candidate = base_dir.with_name(f"{base_dir.name}-{index}")
        if not candidate.exists():
            return candidate
    raise PackageBuildError(f"Cannot find an unused package directory near: {base_dir}")


def _write_extension_zip(zip_path: Path, *, manifest: Mapping[str, object]) -> None:
    if not websdk_outputs_are_current():
        raise PackageBuildError("Generated Web SDK files are stale; run nexus_web/build_scripts/generators/websdk.py.")
    if zip_path.exists():
        raise PackageBuildError("Refusing to overwrite an existing extension delivery.")
    identity, _baselines = check_build(_REPO_ROOT)
    frozen_paths = framework_paths(manifest)
    for platform_name, arch in (("macos", "arm64"), ("windows", "x64")):
        bundle = _REPO_ROOT / "nexus_web/bundles" / platform_name / arch
        proof_name = f"bundles/{platform_name}/{arch}/bridge.build-proof.json"
        if proof_name not in frozen_paths:
            continue
        from nexus_web.native.abi import load_bridge_manifest

        bridge = bundle / load_bridge_manifest(bundle / "bridge.json").bridge_filename
        if platform_name == "macos":
            from nexus_web.build_scripts.macos.bridge_delivery import validate_bridge_delivery

            validate_bridge_delivery(
                bridge, repo_root=_REPO_ROOT, check_inputs=False, verify_signature=sys.platform == "darwin"
            )
        else:
            from nexus_web.build_scripts.windows.bridge_build_proof import (
                validate_bridge_delivery as validate_windows_bridge,
            )

            validate_windows_bridge(bridge, repo_root=_REPO_ROOT, check_inputs=False)
    relative_paths = {Path("blender_manifest.toml"), *_manifest_build_paths(manifest)}
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".nexus-extension-", suffix=".zip", dir=zip_path.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for relative_path in sorted(relative_paths, key=Path.as_posix):
                archive.write(_REPO_ROOT / relative_path, relative_path.as_posix())
        with zipfile.ZipFile(temporary) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or set(names) != {path.as_posix() for path in relative_paths}:
                raise BuildIdentityError("ZIP members differ from the frozen delivery set.")
            packed_manifest = tomllib.loads(archive.read("blender_manifest.toml").decode("utf-8"))
            if packed_manifest != manifest or packed_manifest.get("version") != identity.release_version:
                raise BuildIdentityError("ZIP manifest changed during delivery.")
            check_delivery_reader(frozen_paths, lambda path: archive.read(f"nexus_web/{path}"), expected=identity)
        os.link(temporary, zip_path)
    finally:
        temporary.unlink(missing_ok=True)


def _checked_release_version() -> str:
    try:
        return assert_release_version_current(repo_root=_REPO_ROOT).text
    except ReleaseVersionError as exc:
        raise PackageBuildError(str(exc)) from exc


def _validate_macos_runtime_source(app: Path) -> None:
    if app.name != MACOS_RUNTIME_APP_NAME or not app.is_dir():
        raise PackageBuildError(f"macOS runtime package must be {MACOS_RUNTIME_APP_NAME}: {app}")
    executable = app.joinpath(*MACOS_RUNTIME_EXECUTABLE)
    if not executable.is_file():
        raise PackageBuildError(f"macOS runtime package is missing executable: {executable}")
    identity = _read_macos_info_plist(app.joinpath(*MACOS_INFO_PLIST))
    if identity.get("CFBundleIdentifier") != MACOS_RUNTIME_BUNDLE_IDENTIFIER:
        raise PackageBuildError("macOS runtime package bundle id does not match Nexus UI Web.")
    if identity.get(MACOS_WEB_PROTOCOL_PLIST_KEY) != CURRENT_WEB_PROTOCOL:
        raise PackageBuildError("macOS runtime package Web protocol does not match this source tree.")
    if not validate_macos_runtime_app_icon(app):
        raise PackageBuildError("macOS runtime package app icon is missing, empty, unreadable, or not declared.")
    try:
        runtime_identity = load_macos_runtime_identity(
            macos_runtime_identity_path(app), expectation=expected_macos_runtime_identity()
        )
        validate_macos_runtime_package(app, runtime_identity, verify_hashes=True)
        from nexus_web.build_scripts.macos.build_proof import validate_macos_proof_source

        validate_macos_proof_source(app, repo_root=_REPO_ROOT)
    except ValueError as exc:
        raise PackageBuildError(f"macOS runtime package identity check failed: {exc}") from exc


def _validate_macos_runtime_signature(app: Path) -> None:
    from nexus_web.runtime.availability.package.macos_build_proof import (
        MacOSBuildProofError,
        verify_macos_build_signature,
    )

    try:
        verify_macos_build_signature(app)
    except MacOSBuildProofError as exc:
        raise PackageBuildError(str(exc)) from exc


def _validate_windows_runtime_source(runtime_dir: Path) -> None:
    if runtime_dir.name != WINDOWS_RUNTIME_DIR_NAME:
        raise PackageBuildError(f"Windows runtime package must be named {WINDOWS_RUNTIME_DIR_NAME}: {runtime_dir}")
    if not runtime_dir.is_dir():
        raise PackageBuildError(f"Windows runtime package is not a directory: {runtime_dir}")
    try:
        identity = load_windows_runtime_identity(
            runtime_identity_path(runtime_dir), expectation=expected_windows_runtime_identity()
        )
        validate_windows_runtime_package_deep(runtime_dir, identity)
    except WindowsRuntimeIdentityError as exc:
        raise PackageBuildError(f"Windows runtime identity validation failed: {exc}") from exc
    try:
        proof = validate_windows_runtime_build_proof_identity(
            runtime_dir,
            source_identity=identity.built_from_commit,
            built_at_utc=identity.built_at_utc,
            framework_version=identity.nexus_web_ui_version,
            cef_version=identity.cef_version,
        )
        validate_windows_build_proof_source(proof, repo_root=_REPO_ROOT)
    except WindowsBuildProofError as exc:
        raise PackageBuildError(f"Windows runtime build proof validation failed: {exc}") from exc
    try:
        validate_windows_runtime_legal_sources(runtime_dir / WINDOWS_RUNTIME_LICENSE_DIR, repo_root=_REPO_ROOT)
    except WindowsRuntimeComponentError as exc:
        raise PackageBuildError(f"Windows runtime source validation failed: {exc}") from exc


def _read_macos_info_plist(path: Path) -> Mapping[str, object]:
    try:
        parsed = plistlib.loads(path.read_bytes())
    except (OSError, plistlib.InvalidFileException) as exc:
        raise PackageBuildError(f"macOS runtime package Info.plist cannot be read: {path}") from exc
    if not isinstance(parsed, dict):
        raise PackageBuildError(f"macOS runtime package Info.plist is not a dictionary: {path}")
    return cast(Mapping[str, object], parsed)


def _write_text_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_executable(path: Path) -> None:
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _directory_size_bytes(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        if not path.is_symlink() and path.is_file():
            total += path.stat().st_size
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_platform = "windows" if sys.platform == "win32" else "macos"
    parser.add_argument("--platform", choices=("macos", "windows"), default=default_platform)
    parser.add_argument("--runtime-package", default="", help="Existing runtime package to include.")
    parser.add_argument("--output-root", default=str(_DEFAULT_OUTPUT_ROOT))
    parser.add_argument(
        "--distribution",
        action="store_true",
        help="Build an unsigned runtime distribution package instead of an internal test package.",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    platform = cast(str, args.platform)
    distribution = cast(bool, args.distribution)
    if platform == "macos" and sys.platform != "darwin":
        _write("macOS package generation requires a macOS host.")
        return 2
    if platform == "windows" and sys.platform != "win32":
        _write("Windows package generation requires a Windows host.")
        return 2

    runtime_arg = cast(str, args.runtime_package)
    runtime_package_root = _repo_relative_path(runtime_arg) if runtime_arg else None
    try:
        if platform == "macos":
            builder = build_macos_distribution_package if distribution else build_macos_internal_test_package
            result = builder(
                output_root=_repo_relative_path(cast(str, args.output_root)),
                runtime_package_root=runtime_package_root,
            )
            platform_label = "macOS"
        else:
            builder = build_windows_distribution_package if distribution else build_windows_internal_test_package
            result = builder(
                output_root=_repo_relative_path(cast(str, args.output_root)),
                runtime_package_root=runtime_package_root,
            )
            platform_label = "Windows"
    except PackageBuildError as exc:
        _write(str(exc))
        return 1

    package_label = "unsigned distribution" if distribution else "internal test"
    _write(f"Built {platform_label} {package_label} package: {result.package_dir}")
    if result.extension_zip_path is not None:
        _write(f"Internal verification extension ZIP: {result.extension_zip_path}")
    _write(f"Runtime package: {result.runtime_package_root}")
    _write(f"Install script: {result.install_script_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "PackageBuildError",
    "PackageBuildResult",
    "build_macos_distribution_package",
    "build_macos_internal_test_package",
    "build_windows_distribution_package",
    "build_windows_internal_test_package",
    "main",
]
