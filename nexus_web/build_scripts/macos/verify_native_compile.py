"""Verify that macOS native sources compile without installing runtime artifacts."""

from __future__ import annotations

import argparse
import platform
import shutil
import sys
from collections.abc import Callable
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
_repo_relative_path = cast(Callable[[str], Path], _repo_root_module.repo_relative_path)

_REPO_ROOT = cast(Path, _repo_root_module.REPO_ROOT)
_repo_root_module.ensure_repo_root_on_path()
_WEB_ROOT = cast(Path, _repo_root_module.WEB_ROOT)
_BUILD_SCRIPTS_ROOT = cast(Path, _repo_root_module.BUILD_SCRIPTS_ROOT)
_MACOS_BUILD_SCRIPTS_ROOT = _BUILD_SCRIPTS_ROOT / "macos"
_DEFAULT_CACHE_ROOT = _REPO_ROOT / ".cache" / "native_compile" / "macos"
_DEFAULT_CEF_ROOT = _REPO_ROOT / "CEF" / "Mac" / "cef_macos_arm64"
_BRIDGE_OUTPUT_NAME = "libnexus_web_bridge_macos_arm64.dylib"
_HELPER_TARGET_NAME = "NexusWebUIRuntime"
_BROKER_OUTPUT_NAME = "NexusWebUIFrameBroker"

ConfigName = Literal["Debug", "Release"]


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    bridge_only = cast(bool, args.bridge_only)
    helper_only = cast(bool, args.helper_only)
    clean = cast(bool, args.clean)
    config = cast(ConfigName, args.config)
    cef_root = _repo_relative_path(cast(str, args.cef_root))
    cache_root = _repo_relative_path(cast(str, args.cache_root))

    selected_bridge = not helper_only
    selected_helper = not bridge_only
    cache_status = _validate_cache_root(cache_root)
    if cache_status != 0:
        return cache_status
    environment_status = _validate_environment(selected_helper=selected_helper, cef_root=cef_root, config=config)
    if environment_status != 0:
        return environment_status
    if clean:
        _clean_cache_root(cache_root)

    steps = _compile_steps(
        selected_bridge=selected_bridge,
        selected_helper=selected_helper,
        cache_root=cache_root,
        cef_root=cef_root,
        config=config,
    )
    return run_steps(steps, label="macos-native-compile", reason_prefix="")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compile macOS native bridge and helper sources into .cache without installing them."
    )
    target_group = parser.add_mutually_exclusive_group()
    target_group.add_argument("--bridge-only", action="store_true", help="Only compile the macOS native bridge.")
    target_group.add_argument("--helper-only", action="store_true", help="Only compile the macOS CEF helper.")
    parser.add_argument("--clean", action="store_true", help="Remove this verification's cache output before building.")
    parser.add_argument(
        "--config", choices=("Debug", "Release"), default="Release", help="CEF helper build configuration."
    )
    parser.add_argument("--cef-root", default=str(_DEFAULT_CEF_ROOT), help="Path to the unpacked macOS CEF root.")
    parser.add_argument(
        "--cache-root", default=str(_DEFAULT_CACHE_ROOT), help="Cache root for temporary build outputs."
    )
    return parser.parse_args(argv)


def _validate_environment(*, selected_helper: bool, cef_root: Path, config: ConfigName) -> int:
    if sys.platform != "darwin":
        _write("Mac native compile verification requires macOS.")
        return 2
    if platform.machine().lower() not in {"arm64", "aarch64"}:
        _write("Mac native compile verification currently supports arm64 only.")
        return 2
    missing_tools = tuple(tool for tool in ("clang++", "cmake", "ninja") if shutil.which(tool) is None)
    if missing_tools:
        _write(f"Missing required tool(s): {', '.join(missing_tools)}")
        return 2
    if selected_helper:
        missing_inputs = tuple(path for path in _required_cef_paths(cef_root, config) if not path.exists())
        if missing_inputs:
            _write("Mac helper compile was not verified because CEF input is incomplete:")
            for path in missing_inputs:
                _write(f"- {path}")
            return 2
    return 0


def _validate_cache_root(cache_root: Path) -> int:
    return validate_cache_root(cache_root, default_cache_root=_DEFAULT_CACHE_ROOT)


def _required_cef_paths(cef_root: Path, config: ConfigName) -> tuple[Path, ...]:
    return (
        cef_root / "cmake" / "FindCEF.cmake",
        cef_root / "libcef_dll" / "CMakeLists.txt",
        cef_root / config / "Chromium Embedded Framework.framework",
    )


def _compile_steps(
    *,
    selected_bridge: bool,
    selected_helper: bool,
    cache_root: Path,
    cef_root: Path,
    config: ConfigName,
) -> tuple[CompileStep, ...]:
    steps: list[CompileStep] = []
    if selected_bridge:
        bridge_output = cache_root / "bridge" / _BRIDGE_OUTPUT_NAME
        steps.append(
            CompileStep(
                "macos-native-bridge",
                (
                    sys.executable,
                    str(_MACOS_BUILD_SCRIPTS_ROOT / "build_native.py"),
                    "--output",
                    str(bridge_output),
                    "--run",
                ),
                (bridge_output,),
            )
        )
    if selected_helper:
        broker_output = cache_root / "broker" / _BROKER_OUTPUT_NAME
        steps.append(
            CompileStep(
                "macos-frame-broker",
                (
                    sys.executable,
                    str(_MACOS_BUILD_SCRIPTS_ROOT / "build_frame_broker.py"),
                    "--output",
                    str(broker_output),
                    "--run",
                ),
                (broker_output,),
            )
        )
    if selected_helper:
        helper_build_dir = cache_root / "helper" / "build"
        steps.append(
            CompileStep(
                "macos-cef-helper",
                (
                    sys.executable,
                    str(_MACOS_BUILD_SCRIPTS_ROOT / "build_helper.py"),
                    "--cef-root",
                    str(cef_root),
                    "--build-dir",
                    str(helper_build_dir),
                    "--config",
                    config,
                    "--compile-only",
                ),
                (_helper_output_app(helper_build_dir, config),),
            )
        )
    return tuple(steps)


def _helper_output_app(build_dir: Path, config: ConfigName) -> Path:
    return build_dir / config / f"{_HELPER_TARGET_NAME}.app"


def _clean_cache_root(cache_root: Path) -> None:
    clean_cache_root(cache_root, default_cache_root=_DEFAULT_CACHE_ROOT)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
