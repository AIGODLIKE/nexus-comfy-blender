"""Build commands for staged local runtime artifacts on both platforms."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from nexus_web.build_scripts._shared.repo import BUILD_SCRIPTS_ROOT as _BUILD_SCRIPTS_ROOT
from nexus_web.build_scripts._shared.repo import REPO_ROOT as _REPO_ROOT
from nexus_web.build_scripts._shared.repo import powershell_command_prefix as _powershell_command_prefix
from nexus_web.identity.runtime import (
    MACOS_FRAME_BROKER_EXECUTABLE_NAME,
    RUNTIME_NAME,
    WINDOWS_RUNTIME_EXE_NAME,
    WINDOWS_RUNTIME_IDENTITY_FILENAME,
)
from nexus_web.native.abi import BRIDGE_MANIFEST_FILENAME, expected_bridge_filename
from nexus_web.runtime.availability.package.windows_build_proof import WINDOWS_BUILD_PROOF_FILENAME

_MACOS_BUILD_SCRIPTS_ROOT = _BUILD_SCRIPTS_ROOT / "macos"
_WINDOWS_BUILD_SCRIPTS_ROOT = _BUILD_SCRIPTS_ROOT / "windows"
_MACOS_CACHE_ROOT = _REPO_ROOT / ".cache/native_compile/macos"
_MACOS_HELPER_BUILD_ROOT = _MACOS_CACHE_ROOT / "helper/build"
_MACOS_PUBLISH_STAGE_ROOT = _MACOS_CACHE_ROOT / "publish"
_MACOS_BRIDGE_NAME = expected_bridge_filename("macos", "arm64")
_WINDOWS_BRIDGE_NAME = expected_bridge_filename("windows", "x64")
_PDB_EXTRACTOR_NAME = "blender_symbol_extractor.exe"
ConfigName = Literal["Debug", "Release"]


@dataclass(frozen=True)
class InstallStep:
    name: str
    command: tuple[str, ...]
    expected_outputs: tuple[Path, ...]


def _macos_steps(*, config: ConfigName, cef_root: Path, clean_build: bool) -> tuple[InstallStep, ...]:
    staged_bridge = _MACOS_PUBLISH_STAGE_ROOT / "bridge" / _MACOS_BRIDGE_NAME
    helper_command: list[str] = [
        sys.executable,
        str(_MACOS_BUILD_SCRIPTS_ROOT / "build_helper.py"),
        "--cef-root",
        str(cef_root),
        "--config",
        config,
        "--build-dir",
        str(_MACOS_HELPER_BUILD_ROOT),
        "--no-install",
        "--bridge",
        str(staged_bridge),
    ]
    if clean_build:
        helper_command.append("--clean")
    return (
        InstallStep(
            "macos-native-bridge",
            (
                sys.executable,
                str(_MACOS_BUILD_SCRIPTS_ROOT / "build_native.py"),
                "--run",
                "--output",
                str(staged_bridge),
            ),
            (staged_bridge,),
        ),
        InstallStep(
            "macos-cef-runtime",
            tuple(helper_command),
            (
                _MACOS_HELPER_BUILD_ROOT / config / "candidate" / f"{RUNTIME_NAME}.app",
                _MACOS_HELPER_BUILD_ROOT / config / MACOS_FRAME_BROKER_EXECUTABLE_NAME,
            ),
        ),
    )


def _windows_steps(
    *,
    config: ConfigName,
    cef_root: Path,
    vulkan_sdk: Path,
    vs_root: Path,
    skip_smoke: bool,
    run_root: Path,
    publish_stage_root: Path,
    helper_install_root: Path,
) -> tuple[InstallStep, ...]:
    powershell = _powershell_command_prefix()
    resolver_root = run_root / "pdb_resolver"
    return (
        _windows_helper_step(
            powershell=powershell,
            config=config,
            cef_root=cef_root,
            skip_smoke=skip_smoke,
            run_root=run_root,
            publish_stage_root=publish_stage_root,
            helper_install_root=helper_install_root,
        ),
        _windows_bridge_step(
            powershell=powershell,
            vulkan_sdk=vulkan_sdk,
            run_root=run_root,
            publish_stage_root=publish_stage_root,
        ),
        _windows_pdb_resolver_step(
            resolver_root=resolver_root,
            publish_stage_root=publish_stage_root,
        ),
    )


def _windows_helper_step(
    *,
    powershell: tuple[str, ...],
    config: ConfigName,
    cef_root: Path,
    skip_smoke: bool,
    run_root: Path,
    publish_stage_root: Path,
    helper_install_root: Path,
) -> InstallStep:
    helper_command: list[str] = [
        *powershell,
        str(_WINDOWS_BUILD_SCRIPTS_ROOT / "Build-NexusWebUIRuntime.ps1"),
        "-CefRoot",
        str(cef_root),
        "-BuildRoot",
        str(run_root / "helper" / "build"),
        "-InstallRoot",
        str(helper_install_root),
        "-LogRoot",
        str(run_root / "logs"),
        "-ResultRoot",
        str(run_root / "helper" / "smoke"),
        "-Config",
        config,
        "-Python",
        sys.executable,
        "-SourceIdentityPath",
        str(publish_stage_root / "source_identity.json"),
        "-ExternalInputsPath",
        str(publish_stage_root / "external_inputs.json"),
    ]
    if skip_smoke:
        helper_command.append("-SkipSmoke")
    return InstallStep(
        "windows-cef-runtime",
        tuple(helper_command),
        (
            helper_install_root / WINDOWS_RUNTIME_EXE_NAME,
            helper_install_root / WINDOWS_RUNTIME_IDENTITY_FILENAME,
            helper_install_root / WINDOWS_BUILD_PROOF_FILENAME,
        ),
    )


def _windows_bridge_step(
    *,
    powershell: tuple[str, ...],
    vulkan_sdk: Path,
    run_root: Path,
    publish_stage_root: Path,
) -> InstallStep:
    staged_bridge_root = publish_stage_root / "bridge"
    return InstallStep(
        "windows-native-bridge",
        (
            *powershell,
            str(_WINDOWS_BUILD_SCRIPTS_ROOT / "Build-WindowsBridgeMinimal.ps1"),
            "-VulkanSdk",
            str(vulkan_sdk),
            "-BuildRoot",
            str(run_root / "bridge" / "build"),
            "-OutputRoot",
            str(staged_bridge_root),
            "-LogRoot",
            str(run_root / "logs"),
        ),
        (
            staged_bridge_root / _WINDOWS_BRIDGE_NAME,
            staged_bridge_root / BRIDGE_MANIFEST_FILENAME,
        ),
    )


def _windows_pdb_resolver_step(
    *,
    resolver_root: Path,
    publish_stage_root: Path,
) -> InstallStep:
    staged_resolver_root = publish_stage_root / "resolver"
    return InstallStep(
        "windows-pdb-resolver",
        (
            sys.executable,
            str(_WINDOWS_BUILD_SCRIPTS_ROOT / "zig_resolver_build.py"),
            "--cache-root",
            str(resolver_root / "build"),
            "--output",
            str(staged_resolver_root / _PDB_EXTRACTOR_NAME),
            "--proof",
            str(staged_resolver_root / "build_proof.json"),
        ),
        (staged_resolver_root / _PDB_EXTRACTOR_NAME, staged_resolver_root / "build_proof.json"),
    )


__all__ = ["InstallStep", "_macos_steps", "_windows_steps"]
