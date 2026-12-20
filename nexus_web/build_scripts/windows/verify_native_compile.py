"""Verify that Windows native sources compile without installing runtime artifacts."""

from __future__ import annotations

import argparse
import locale
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_native_compile = import_module(
    "nexus_web.build_scripts._shared.native_compile" if __package__ else "_shared.native_compile"
)
_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")

if TYPE_CHECKING:
    from nexus_web.build_scripts._shared.native_compile import (
        CompileStep,
        clean_cache_root,
        run_steps,
        validate_cache_root,
    )
else:
    CompileStep = _native_compile.CompileStep
    clean_cache_root = _native_compile.clean_cache_root
    run_steps = _native_compile.run_steps
    validate_cache_root = _native_compile.validate_cache_root

_write = cast(Callable[[str], None], _repo_root_module.write_line)
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_repo_relative_path = cast(Callable[[str], Path], _repo_root_module.repo_relative_path)
_optional_path = cast(Callable[[str, Path], Path], _repo_root_module.optional_path)
_powershell_tool_name = cast(Callable[[], str], _repo_root_module.powershell_tool_name)
_powershell_command_prefix = cast(Callable[[], tuple[str, ...]], _repo_root_module.powershell_command_prefix)

_REPO_ROOT = cast(Path, _repo_root_module.REPO_ROOT)
_ensure_repo_root_on_path()

from nexus_web.native.abi import BRIDGE_MANIFEST_FILENAME  # noqa: E402

_WEB_ROOT = cast(Path, _repo_root_module.WEB_ROOT)
_BUILD_SCRIPTS_ROOT = cast(Path, _repo_root_module.BUILD_SCRIPTS_ROOT)
_GENERATORS_ROOT = _BUILD_SCRIPTS_ROOT / "generators"
_WINDOWS_BUILD_SCRIPTS_ROOT = _BUILD_SCRIPTS_ROOT / "windows"
_PDB_RESOLVER_ROOT = _WEB_ROOT / "native" / "symbols" / "blender_pdb_resolver"
_ZIG_RESOLVER_PROJECT = _PDB_RESOLVER_ROOT / "zig"
_DEFAULT_CACHE_ROOT = _REPO_ROOT / ".cache" / "native_compile" / "windows"
_DEFAULT_CEF_ROOT = _REPO_ROOT / "CEF" / "Win" / "cef_windows_x64"
_DEFAULT_VULKAN_SDK = Path(os.environ.get("VULKAN_SDK") or r"C:\VulkanSDK\1.4.350.0")
_FALLBACK_VS_ROOT = Path(r"C:\Program Files\Microsoft Visual Studio\2022\Community")
_KNOWN_VS_ROOTS = (
    _FALLBACK_VS_ROOT,
    Path(r"C:\Program Files\Microsoft Visual Studio\2022\BuildTools"),
    Path(r"C:\Program Files\Microsoft Visual Studio\2022\Professional"),
    Path(r"C:\Program Files\Microsoft Visual Studio\2022\Enterprise"),
)
_HELPER_OUTPUT_NAME = "NexusWebUIRuntime.exe"
_BRIDGE_OUTPUT_NAME = "nexus_web_bridge_windows_x64.dll"
_PDB_EXTRACTOR_NAME = "blender_symbol_extractor.exe"

ConfigName = Literal["Debug", "Release"]


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    helper_only = cast(bool, args.helper_only)
    bridge_only = cast(bool, args.bridge_only)
    resolver_only = cast(bool, args.resolver_only)
    clean = cast(bool, args.clean)
    config = cast(ConfigName, args.config)
    cache_root = _repo_relative_path(cast(str, args.cache_root))
    cef_root = _repo_relative_path(cast(str, args.cef_root))
    vulkan_sdk = _optional_path(cast(str, args.vulkan_sdk), _DEFAULT_VULKAN_SDK)
    vs_root_arg = cast(str, args.vs_root)
    vs_root = _repo_relative_path(vs_root_arg) if vs_root_arg else _default_vs_root()

    selected_helper = not bridge_only and not resolver_only
    selected_bridge = not helper_only and not resolver_only
    selected_resolver = not helper_only and not bridge_only

    if sys.platform == "win32" and _requires_msvc_environment(
        selected_helper=selected_helper,
        selected_bridge=selected_bridge,
        selected_resolver=selected_resolver,
    ):
        if not _ensure_msvc_environment(vs_root):
            return 2

    cache_status = _validate_cache_root(cache_root)
    if cache_status != 0:
        return cache_status
    environment_status = _validate_environment(
        selected_helper=selected_helper,
        selected_bridge=selected_bridge,
        selected_resolver=selected_resolver,
        cef_root=cef_root,
        vulkan_sdk=vulkan_sdk,
        vs_root=vs_root,
        config=config,
    )
    if environment_status != 0:
        return environment_status
    if clean:
        _clean_cache_root(cache_root)

    steps = _compile_steps(
        selected_helper=selected_helper,
        selected_bridge=selected_bridge,
        selected_resolver=selected_resolver,
        cache_root=cache_root,
        cef_root=cef_root,
        vulkan_sdk=vulkan_sdk,
        vs_root=vs_root,
        config=config,
    )
    return run_steps(steps, label="windows-native-compile", reason_prefix="not verified: ")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compile Windows helper, native bridge, and PDB resolver into .cache without installing them."
    )
    target_group = parser.add_mutually_exclusive_group()
    target_group.add_argument("--helper-only", action="store_true", help="Only compile the Windows CEF helper.")
    target_group.add_argument("--bridge-only", action="store_true", help="Only compile the Windows native bridge.")
    target_group.add_argument("--resolver-only", action="store_true", help="Only compile blender_symbol_extractor.")
    parser.add_argument("--clean", action="store_true", help="Remove this verification's cache output before building.")
    parser.add_argument(
        "--config", choices=("Debug", "Release"), default="Release", help="CEF helper build configuration."
    )
    parser.add_argument("--cef-root", default=str(_DEFAULT_CEF_ROOT), help="Path to the unpacked Windows CEF root.")
    parser.add_argument("--vulkan-sdk", default="", help="Path to the Vulkan SDK root.")
    parser.add_argument("--vs-root", default="", help="Visual Studio installation root for helper/bridge MSVC.")
    parser.add_argument(
        "--cache-root", default=str(_DEFAULT_CACHE_ROOT), help="Cache root for temporary build outputs."
    )
    return parser.parse_args(argv)


def _validate_environment(
    *,
    selected_helper: bool,
    selected_bridge: bool,
    selected_resolver: bool,
    cef_root: Path,
    vulkan_sdk: Path,
    vs_root: Path,
    config: ConfigName,
) -> int:
    if sys.platform != "win32":
        _write("未验证原因: Windows native compile verification requires Windows.")
        return 2
    failed = _report_missing_tools(
        _missing_tools(
            _required_tools(
                selected_helper=selected_helper,
                selected_bridge=selected_bridge,
                selected_resolver=selected_resolver,
            )
        )
    )
    for label, missing_inputs in _selected_missing_inputs(
        selected_helper=selected_helper,
        selected_bridge=selected_bridge,
        selected_resolver=selected_resolver,
        cef_root=cef_root,
        vulkan_sdk=vulkan_sdk,
        vs_root=vs_root,
        config=config,
    ):
        failed = _report_missing_inputs(label, missing_inputs) or failed
    return 2 if failed else 0


def _report_missing_tools(missing_tools: tuple[str, ...]) -> bool:
    if missing_tools:
        _write(f"未验证原因: 缺少必要工具: {', '.join(missing_tools)}")
        return True
    return False


def _report_missing_inputs(label: str, missing_inputs: tuple[Path | str, ...]) -> bool:
    if not missing_inputs:
        return False
    _write(f"未验证原因: {label} is incomplete:")
    for item in missing_inputs:
        _write(f"- {item}")
    return True


def _selected_missing_inputs(
    *,
    selected_helper: bool,
    selected_bridge: bool,
    selected_resolver: bool,
    cef_root: Path,
    vulkan_sdk: Path,
    vs_root: Path,
    config: ConfigName,
) -> Iterator[tuple[str, tuple[Path | str, ...]]]:
    if selected_helper or selected_bridge:
        yield "Windows SDK input", _missing_windows_sdk_inputs()
    if selected_helper:
        yield "Windows CEF input", tuple(path for path in _required_cef_paths(cef_root, config) if not path.exists())
    if selected_bridge:
        yield "Vulkan SDK input", tuple(path for path in _required_vulkan_paths(vulkan_sdk) if not path.exists())
    if selected_resolver:
        yield "Zig resolver input", tuple(path for path in _required_zig_resolver_paths() if not path.exists())


def _required_tools(
    *,
    selected_helper: bool,
    selected_bridge: bool,
    selected_resolver: bool,
) -> tuple[str, ...]:
    tools: list[str] = []
    if selected_helper:
        tools.extend(("cmake", "ninja", "cl.exe", "rc.exe"))
    if selected_bridge:
        tools.extend(("cl.exe", "rc.exe"))
    # The resolver is built by the pinned repo-local Zig toolchain and needs
    # no PATH tools; zig_resolver_build.py verifies its identity itself.
    if selected_helper or selected_bridge:
        tools.append(_powershell_tool_name())
    return _dedupe(tools)


def _requires_msvc_environment(
    *,
    selected_helper: bool,
    selected_bridge: bool,
    selected_resolver: bool,
) -> bool:
    return selected_helper or selected_bridge


def _ensure_msvc_environment(vs_root: Path) -> bool:
    env = _load_vcvars_environment(vs_root)
    if env is None:
        return False
    _update_environment_case_insensitive(env)
    selected_vs = os.environ.get("VSINSTALLDIR", "").strip()
    if not selected_vs or _resolved_path(Path(selected_vs)) != _resolved_path(vs_root):
        _write("未验证原因: vcvars selected a different Visual Studio installation.")
        return False
    for tool_name in ("cl.exe", "link.exe"):
        tool = shutil.which(tool_name)
        if tool is None or not _path_is_within(Path(tool), vs_root):
            _write(f"未验证原因: {tool_name} does not belong to the selected Visual Studio root.")
            return False
    windows_sdk = os.environ.get("WindowsSdkDir", "").strip()
    rc_tool = shutil.which("rc.exe")
    if not windows_sdk or rc_tool is None or not _path_is_within(Path(rc_tool), Path(windows_sdk)):
        _write("未验证原因: rc.exe does not belong to the vcvars-selected Windows SDK.")
        return False
    return True


def _update_environment_case_insensitive(env: dict[str, str]) -> None:
    existing = {name.upper(): name for name in os.environ}
    for name, value in env.items():
        old_name = existing.get(name.upper())
        if old_name is not None and old_name != name:
            del os.environ[old_name]
        os.environ[name] = value
        existing[name.upper()] = name


def _resolved_path(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        _resolved_path(path).relative_to(_resolved_path(root))
    except ValueError:
        return False
    return True


def _default_vs_root() -> Path:
    env_root = os.environ.get("VSINSTALLDIR", "").strip()
    if env_root:
        return Path(env_root)
    discovered = _vswhere_installation_path()
    if discovered is not None:
        return discovered
    for candidate in _KNOWN_VS_ROOTS:
        if (candidate / "VC" / "Auxiliary" / "Build" / "vcvars64.bat").exists():
            return candidate
    return _FALLBACK_VS_ROOT


def _vswhere_installation_path() -> Path | None:
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    vswhere = Path(program_files_x86) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.exists():
        return None
    completed = subprocess.run(
        (
            str(vswhere),
            "-latest",
            "-products",
            "*",
            "-requires",
            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
            "-property",
            "installationPath",
        ),
        cwd=_REPO_ROOT,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding=locale.getpreferredencoding(False),
        errors="replace",
    )
    if completed.returncode != 0:
        return None
    installation_path = completed.stdout.strip()
    return Path(installation_path) if installation_path else None


def _load_vcvars_environment(vs_root: Path) -> dict[str, str] | None:
    vcvars = vs_root / "VC" / "Auxiliary" / "Build" / "vcvars64.bat"
    if not vcvars.exists():
        return None
    completed = subprocess.run(
        f'call "{vcvars}" >nul && set',
        cwd=_REPO_ROOT,
        check=False,
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding=locale.getpreferredencoding(False),
        errors="replace",
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or f"exit code {completed.returncode}"
        _write(f"未验证原因: Visual Studio build environment could not be loaded: {detail}")
        return None
    return _environment_from_set_output(completed.stdout)


def _environment_from_set_output(output: str) -> dict[str, str]:
    env: dict[str, str] = {}
    seen_names: set[str] = set()
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        normalized_key = key.upper()
        if separator and key and normalized_key not in seen_names:
            env[key] = value
            seen_names.add(normalized_key)
    return env


def _missing_tools(tool_names: Iterable[str]) -> tuple[str, ...]:
    return tuple(tool_name for tool_name in tool_names if shutil.which(tool_name) is None)


def _required_cef_paths(cef_root: Path, config: ConfigName) -> tuple[Path, ...]:
    return (
        cef_root / "cmake" / "FindCEF.cmake",
        cef_root / "libcef_dll" / "CMakeLists.txt",
        cef_root / config / "libcef.dll",
        cef_root / config / "libcef.lib",
    )


def _required_vulkan_paths(vulkan_sdk: Path) -> tuple[Path, ...]:
    return (
        vulkan_sdk / "Include" / "vulkan" / "vulkan.h",
        vulkan_sdk / "Lib" / "vulkan-1.lib",
    )


def _missing_windows_sdk_inputs() -> tuple[str, ...]:
    root_text = os.environ.get("WindowsSdkDir", "").strip()
    version_text = os.environ.get("WindowsSDKVersion", "").strip().strip("\\/")
    missing: list[str] = []
    if not root_text:
        missing.append("WindowsSdkDir environment variable")
    if not version_text:
        missing.append("WindowsSDKVersion environment variable")
    if not root_text or not version_text:
        return tuple(missing)
    root = Path(root_text)
    required_paths = (
        root / "Include" / version_text / "um" / "windows.h",
        root / "Include" / version_text / "shared" / "windef.h",
        root / "Lib" / version_text / "um" / "x64" / "kernel32.lib",
        root / "Lib" / version_text / "ucrt" / "x64" / "libucrt.lib",
    )
    missing.extend(str(path) for path in required_paths if not path.exists())
    return tuple(missing)


def _required_zig_resolver_paths() -> tuple[Path, ...]:
    return (
        _ZIG_RESOLVER_PROJECT / "build.zig",
        _ZIG_RESOLVER_PROJECT / "toolchain.json",
        _ZIG_RESOLVER_PROJECT / "app.rc",
        _ZIG_RESOLVER_PROJECT / "src" / "main.zig",
        _ZIG_RESOLVER_PROJECT / "src" / "targets_public.zig",
        _ZIG_RESOLVER_PROJECT / "vendor" / "zydis" / "Zydis.c",
        _ZIG_RESOLVER_PROJECT / "vendor" / "zydis" / "Zydis.h",
        _REPO_ROOT / "assets" / "brand" / "nexus-web-icon.ico",
    )


def _helper_compile_step(
    *,
    powershell: tuple[str, ...],
    cache_root: Path,
    cef_root: Path,
    config: ConfigName,
) -> CompileStep:
    helper_build_root = cache_root / "helper" / "build"
    return CompileStep(
        "windows-cef-helper",
        (
            *powershell,
            str(_WINDOWS_BUILD_SCRIPTS_ROOT / "Build-NexusWebUIRuntime.ps1"),
            "-CefRoot",
            str(cef_root),
            "-BuildRoot",
            str(helper_build_root),
            "-InstallRoot",
            str(cache_root / "helper" / "install"),
            "-LogRoot",
            str(cache_root / "helper" / "logs"),
            "-ResultRoot",
            str(cache_root / "helper" / "results"),
            "-Config",
            config,
            "-NoInstall",
            "-SkipSmoke",
            "-CheckContracts",
        ),
        (helper_build_root / config / _HELPER_OUTPUT_NAME,),
    )


def _contract_check_step() -> CompileStep:
    return CompileStep(
        "windows-native-contracts",
        (
            sys.executable,
            str(_GENERATORS_ROOT / "native_contracts.py"),
            "--check",
        ),
        (),
    )


def _compile_steps(
    *,
    selected_helper: bool,
    selected_bridge: bool,
    selected_resolver: bool,
    cache_root: Path,
    cef_root: Path,
    vulkan_sdk: Path,
    vs_root: Path,
    config: ConfigName,
) -> tuple[CompileStep, ...]:
    steps: list[CompileStep] = []
    powershell = _powershell_command_prefix()
    if selected_helper:
        steps.append(
            _helper_compile_step(
                powershell=powershell,
                cache_root=cache_root,
                cef_root=cef_root,
                config=config,
            )
        )
    if selected_bridge:
        if not selected_helper:
            steps.append(_contract_check_step())
        bridge_output_root = cache_root / "bridge" / "output"
        steps.append(
            CompileStep(
                "windows-native-bridge",
                (
                    *powershell,
                    str(_WINDOWS_BUILD_SCRIPTS_ROOT / "Build-WindowsBridgeMinimal.ps1"),
                    "-BuildRoot",
                    str(cache_root / "bridge" / "build"),
                    "-OutputRoot",
                    str(bridge_output_root),
                    "-LogRoot",
                    str(cache_root / "bridge" / "logs"),
                    "-VulkanSdk",
                    str(vulkan_sdk),
                ),
                (
                    bridge_output_root / _BRIDGE_OUTPUT_NAME,
                    bridge_output_root / BRIDGE_MANIFEST_FILENAME,
                ),
            )
        )
    if selected_resolver:
        resolver_root = cache_root / "pdb_resolver"
        steps.append(
            CompileStep(
                "windows-pdb-resolver",
                (
                    sys.executable,
                    str(_WINDOWS_BUILD_SCRIPTS_ROOT / "zig_resolver_build.py"),
                    "--cache-root",
                    str(resolver_root / "build"),
                    "--output",
                    str(resolver_root / _PDB_EXTRACTOR_NAME),
                    "--proof",
                    str(resolver_root / "build_proof.json"),
                ),
                (resolver_root / _PDB_EXTRACTOR_NAME, resolver_root / "build_proof.json"),
            )
        )
    return tuple(steps)


def _validate_cache_root(cache_root: Path) -> int:
    return validate_cache_root(cache_root, default_cache_root=_DEFAULT_CACHE_ROOT)


def _clean_cache_root(cache_root: Path) -> None:
    clean_cache_root(cache_root, default_cache_root=_DEFAULT_CACHE_ROOT)


def _dedupe(values: Iterable[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return tuple(result)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
