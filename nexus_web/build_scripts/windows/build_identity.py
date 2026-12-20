"""Freeze repository and third-party identities for Windows native builds."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from nexus_web.build_scripts._shared.runtime_inputs import NativeTarget, input_digest, input_files, repository_paths
from nexus_web.build_scripts.generators.release_version import assert_release_version_current
from nexus_web.cef.version_config import WINDOWS_CEF_PLATFORM_KEY, load_cef_build_config
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError

ConfigName = Literal["Debug", "Release"]


@dataclass(frozen=True, slots=True)
class WindowsSourceIdentity:
    """Content identity for the repository state used by Windows native builds."""

    base_commit: str
    content_sha256: str
    native_inputs_sha256: str
    files: tuple[tuple[str, str], ...]
    framework_version: str

    @property
    def label(self) -> str:
        """Return the value embedded in the Helper runtime identity card."""

        return f"{self.base_commit}+sha256:{self.content_sha256}"


@dataclass(frozen=True, slots=True)
class WindowsExternalInputRoots:
    """Third-party roots used by one Windows native build."""

    config: ConfigName
    cef_root: Path
    vulkan_sdk: Path
    vs_root: Path


@dataclass(frozen=True, slots=True)
class WindowsExternalInputIdentity:
    """Exact content identity for one selected third-party build input."""

    name: str
    root: Path
    version: str
    content_sha256: str
    files: tuple[tuple[str, str], ...]


def freeze_windows_source_identity(
    repo_root: Path, *, target: NativeTarget = "runtime", produced_outputs: tuple[Path, ...] = ()
) -> WindowsSourceIdentity:
    """Freeze source provenance and the separate Windows native input digest."""

    base_commit = _git_output(repo_root, "rev-parse", "HEAD").strip() if (repo_root / ".git").exists() else "archive"
    return _identity_from_relative_paths(
        repo_root,
        base_commit=base_commit,
        relative_paths=(
            name
            for name in repository_paths(repo_root)
            if (repo_root / name).resolve() not in {path.resolve() for path in produced_outputs}
        ),
        target=target,
        framework_version=assert_release_version_current(repo_root=repo_root).text,
    )


def assert_windows_source_identity_unchanged(repo_root: Path, expected: WindowsSourceIdentity) -> None:
    """Fail when any native source input changes between freeze and publication."""

    current = freeze_windows_source_identity(repo_root)
    if current != expected:
        raise PublicRuntimeInstallError(
            "Windows native build inputs changed after the source identity was frozen; rebuild from the new identity."
        )


def write_windows_source_identity(path: Path, identity: WindowsSourceIdentity) -> None:
    """Persist the exact source manifest used for a Windows native build."""

    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(path, _windows_source_identity_payload(identity))


def windows_source_identity_manifest_sha256(identity: WindowsSourceIdentity) -> str:
    """Return the exact persisted source-manifest identity."""

    return _json_payload_sha256(_windows_source_identity_payload(identity))


def _windows_source_identity_payload(identity: WindowsSourceIdentity) -> Mapping[str, object]:
    return {
        "base_commit": identity.base_commit,
        "content_sha256": identity.content_sha256,
        "native_inputs_sha256": identity.native_inputs_sha256,
        "file_count": len(identity.files),
        "files": dict(identity.files),
        "identity": identity.label,
        "framework_version": identity.framework_version,
        "schema_version": 2,
    }


def freeze_windows_external_inputs(roots: WindowsExternalInputRoots) -> tuple[WindowsExternalInputIdentity, ...]:
    """Hash every selected external input for one Windows native build.

    The resolver no longer contributes external inputs: Zydis is vendored
    inside the repository (locked by zig/toolchain.json) and the pinned Zig
    toolchain identity lives in the resolver sub-proof, not here.
    """

    overrides = tuple(
        name
        for name in (
            "CL",
            "_CL_",
            "LINK",
            "_LINK_",
            "CXX",
            "CFLAGS",
            "CXXFLAGS",
            "LDFLAGS",
            "RCFLAGS",
            "CMAKE_TOOLCHAIN_FILE",
        )
        if os.environ.get(name)
    )
    if overrides:
        raise PublicRuntimeInstallError(
            "Unrecorded Windows compiler overrides are not supported: " + ", ".join(overrides)
        )
    cef_root = roots.cef_root.resolve(strict=True)
    vulkan_sdk = roots.vulkan_sdk.resolve(strict=True)
    cef_version_header = cef_root / "include" / "cef_version.h"
    actual_cef_version = _quoted_define(cef_version_header, "CEF_VERSION")
    expected_cef_version = load_cef_build_config(WINDOWS_CEF_PLATFORM_KEY).cef_version
    if actual_cef_version != expected_cef_version:
        raise PublicRuntimeInstallError(
            "Selected Windows CEF root does not match the pinned runtime version: "
            f"expected {expected_cef_version}, got {actual_cef_version}."
        )
    identities = [
        _external_input_identity(
            name="cef",
            root=cef_root,
            version=actual_cef_version,
            selected_paths=(
                cef_root / "CMakeLists.txt",
                cef_root / "cmake",
                cef_root / "include",
                cef_root / "libcef_dll",
                cef_root / roots.config / "libcef.lib",
                cef_root / roots.config / "bootstrap.exe",
            ),
        ),
        _external_input_identity(
            name="vulkan",
            root=vulkan_sdk,
            version=vulkan_sdk.name,
            selected_paths=(
                vulkan_sdk / "Include" / "vulkan",
                vulkan_sdk / "Include" / "vk_video",
                vulkan_sdk / "Lib" / "vulkan-1.lib",
            ),
        ),
    ]
    identities.extend(_windows_compiler_input_identities(roots.vs_root))
    return tuple(identities)


def _windows_compiler_input_identities(
    vs_root: Path, *, cmake_build: bool = True
) -> tuple[WindowsExternalInputIdentity, ...]:
    vs_root = vs_root.resolve(strict=True)
    msvc_root = _environment_root("VCToolsInstallDir", owner=vs_root)
    windows_sdk = _environment_root("WindowsSdkDir")
    windows_sdk_version = os.environ.get("WindowsSDKVersion", "").strip("\\/")
    if not windows_sdk_version:
        raise PublicRuntimeInstallError("vcvars did not select a Windows SDK version.")
    msvc_paths: tuple[Path, ...] = (
        vs_root / "VC" / "Auxiliary" / "Build" / "vcvars64.bat",
        # cl.exe loads sibling compiler/linker programs and DLLs. Freezing only
        # cl.exe/link.exe would allow those effective compiler inputs to drift.
        msvc_root / "bin" / "Hostx64" / "x64",
        msvc_root / "include",
        msvc_root / "lib" / "x64",
    )
    if (msvc_root / "atlmfc").is_dir():
        msvc_paths += (msvc_root / "atlmfc" / "include", msvc_root / "atlmfc" / "lib" / "x64")
    identities = [
        _external_input_identity(name="msvc", root=vs_root, version=msvc_root.name, selected_paths=msvc_paths),
        _external_input_identity(
            name="windows-sdk",
            root=windows_sdk,
            version=windows_sdk_version,
            selected_paths=(
                # rc.exe loads rcdll.dll from the same directory.
                windows_sdk / "bin" / windows_sdk_version / "x64",
                windows_sdk / "Include" / windows_sdk_version,
                windows_sdk / "Lib" / windows_sdk_version / "um" / "x64",
                windows_sdk / "Lib" / windows_sdk_version / "ucrt" / "x64",
            ),
        ),
    ]
    if cmake_build:
        cmake = _selected_tool("cmake.exe")
        cmake_root = cmake.parent.parent if cmake.parent.name.lower() == "bin" else cmake.parent
        bundled_ninja = vs_root / "Common7/IDE/CommonExtensions/Microsoft/CMake/Ninja/ninja.exe"
        ninja = bundled_ninja.resolve(strict=True) if bundled_ninja.is_file() else _selected_tool("ninja.exe")
        identities.extend(
            (
                _external_input_identity(
                    name="cmake",
                    root=cmake_root,
                    version="content-addressed",
                    selected_paths=(cmake, cmake_root / "share"),
                ),
                _external_input_identity(
                    name="ninja", root=ninja.parent, version="content-addressed", selected_paths=(ninja,)
                ),
            )
        )
    return tuple(identities)


def _environment_root(name: str, *, owner: Path | None = None) -> Path:
    value = os.environ.get(name, "").strip()
    if not value:
        raise PublicRuntimeInstallError(f"vcvars did not provide {name}.")
    try:
        root = Path(value).resolve(strict=True)
    except OSError as exc:
        raise PublicRuntimeInstallError(f"vcvars selected a missing {name}: {value}") from exc
    if owner is not None and not _path_is_within(root, owner):
        raise PublicRuntimeInstallError(f"vcvars selected {name} outside the requested Visual Studio root.")
    return root


def _selected_tool(name: str) -> Path:
    selected = shutil.which(name)
    if selected is None:
        raise PublicRuntimeInstallError(f"Required Windows build tool is missing: {name}")
    try:
        return Path(selected).resolve(strict=True)
    except OSError as exc:
        raise PublicRuntimeInstallError(f"Required Windows build tool is unreadable: {selected}") from exc


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError:
        return False
    return True


def assert_windows_external_inputs_unchanged(
    roots: WindowsExternalInputRoots,
    expected: tuple[WindowsExternalInputIdentity, ...],
) -> None:
    """Fail when a selected third-party input changes during the build."""

    current = freeze_windows_external_inputs(roots)
    if current != expected:
        raise PublicRuntimeInstallError(
            "Windows native external inputs changed after they were frozen; rebuild required."
        )


def write_windows_external_input_identities(
    path: Path,
    identities: tuple[WindowsExternalInputIdentity, ...],
) -> None:
    """Persist the selected third-party paths, versions, and file hashes."""

    if not identities:
        raise PublicRuntimeInstallError("Windows native external input identity is empty.")
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(path, _windows_external_inputs_payload(identities))


def windows_external_inputs_manifest_sha256(
    identities: tuple[WindowsExternalInputIdentity, ...],
) -> str:
    """Return the exact persisted external-input manifest identity."""

    if not identities:
        raise PublicRuntimeInstallError("Windows native external input identity is empty.")
    return _json_payload_sha256(_windows_external_inputs_payload(identities))


def _windows_external_inputs_payload(
    identities: tuple[WindowsExternalInputIdentity, ...],
) -> Mapping[str, object]:
    return {
        "inputs": [
            {
                "content_sha256": identity.content_sha256,
                "file_count": len(identity.files),
                "files": dict(identity.files),
                "name": identity.name,
                "root": str(identity.root),
                "version": identity.version,
            }
            for identity in identities
        ],
        "schema_version": 1,
    }


def _identity_from_relative_paths(
    repo_root: Path,
    *,
    base_commit: str,
    relative_paths: Iterable[str],
    framework_version: str,
    target: NativeTarget = "runtime",
) -> WindowsSourceIdentity:
    paths = tuple(sorted(set(relative_paths)))
    native_files = input_files(repo_root, "windows", "native", paths, target=target)
    if not native_files:
        raise PublicRuntimeInstallError("Windows native source identity has no build inputs.")
    # Provenance retains the actual source snapshot, including framework-only
    # changes. Its immutable identity is distinct from native reuse inputs.
    files = tuple(
        (path, sha256_file(repo_root / path))
        for path in paths
        if (path.startswith(("nexus_web/", "assets/brand/")) or path in {"blender_manifest.toml", "pyproject.toml"})
        and (repo_root / path).is_file()
    )
    return WindowsSourceIdentity(
        base_commit=base_commit,
        content_sha256=input_digest(files),
        native_inputs_sha256=input_digest(native_files),
        files=files,
        framework_version=framework_version,
    )


def _external_input_identity(
    *,
    name: str,
    root: Path,
    version: str,
    selected_paths: Iterable[Path],
) -> WindowsExternalInputIdentity:
    files = tuple(
        (relative_path, sha256_file(root / Path(relative_path)))
        for relative_path in _selected_external_relative_paths(root, selected_paths)
    )
    if not files:
        raise PublicRuntimeInstallError(f"Windows external input has no files: {name} ({root})")
    digest = hashlib.sha256()
    for relative_path, file_sha256 in files:
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_sha256.encode("ascii"))
        digest.update(b"\n")
    return WindowsExternalInputIdentity(
        name=name,
        root=root,
        version=version,
        content_sha256=digest.hexdigest(),
        files=files,
    )


def _selected_external_relative_paths(root: Path, selected_paths: Iterable[Path]) -> tuple[str, ...]:
    selected_files: set[Path] = set()
    for selected_path in selected_paths:
        if selected_path.is_symlink():
            raise PublicRuntimeInstallError(f"Windows external input must not be a symlink: {selected_path}")
        if selected_path.is_file():
            selected_files.add(selected_path)
            continue
        if not selected_path.is_dir():
            raise PublicRuntimeInstallError(f"Windows external input is missing: {selected_path}")
        for directory, directory_names, filenames in os.walk(selected_path, followlinks=False):
            directory_path = Path(directory)
            retained_directories: list[str] = []
            for directory_name in sorted(directory_names):
                if directory_name == ".git":
                    continue
                candidate_directory = directory_path / directory_name
                if candidate_directory.is_symlink():
                    raise PublicRuntimeInstallError(
                        f"Windows external input must not be a symlink: {candidate_directory}"
                    )
                retained_directories.append(directory_name)
            directory_names[:] = retained_directories
            for filename in sorted(filenames):
                candidate = directory_path / filename
                if candidate.is_symlink():
                    raise PublicRuntimeInstallError(f"Windows external input must not be a symlink: {candidate}")
                selected_files.add(candidate)
    try:
        return tuple(sorted(path.relative_to(root).as_posix() for path in selected_files))
    except ValueError as exc:
        raise PublicRuntimeInstallError(f"Windows external input escapes its declared root: {root}") from exc


def _quoted_define(path: Path, name: str) -> str:
    prefix = f'#define {name} "'
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise PublicRuntimeInstallError(f"Cannot read Windows external input version: {path}") from exc
    for line in lines:
        if line.startswith(prefix) and line.endswith('"'):
            value = line[len(prefix) : -1]
            if value:
                return value
    raise PublicRuntimeInstallError(f"Windows external input version define is missing: {name} ({path})")


def _git_output(repo_root: Path, *args: str) -> str:
    completed = subprocess.run(
        ("git", "-C", str(repo_root), *args),
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="strict",
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or f"git exited {completed.returncode}"
        raise PublicRuntimeInstallError(f"Cannot freeze Windows native source identity: {detail}")
    return completed.stdout


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.write_bytes((json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def _json_payload_sha256(payload: Mapping[str, object]) -> str:
    serialized = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


__all__ = [
    "WindowsExternalInputIdentity",
    "WindowsExternalInputRoots",
    "WindowsSourceIdentity",
    "assert_windows_external_inputs_unchanged",
    "assert_windows_source_identity_unchanged",
    "freeze_windows_external_inputs",
    "freeze_windows_source_identity",
    "windows_external_inputs_manifest_sha256",
    "windows_source_identity_manifest_sha256",
    "write_windows_external_input_identities",
    "write_windows_source_identity",
]
