# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Build native/runtime artifacts and install them into the active local layout."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], None], _repo_root_module.ensure_repo_root_on_path)
_write = cast(Callable[[str], None], _repo_root_module.write_line)
_repo_relative_path = cast(Callable[[str], Path], _repo_root_module.repo_relative_path)
_optional_path = cast(Callable[[str, Path], Path], _repo_root_module.optional_path)
_powershell_command_prefix = cast(Callable[[], tuple[str, ...]], _repo_root_module.powershell_command_prefix)

_REPO_ROOT = cast(Path, _repo_root_module.REPO_ROOT)
_WEB_ROOT = cast(Path, _repo_root_module.WEB_ROOT)
_BUILD_SCRIPTS_ROOT = cast(Path, _repo_root_module.BUILD_SCRIPTS_ROOT)
_ensure_repo_root_on_path()

from nexus_web.build_scripts.delivery.framework_update import deliver_macos_framework  # noqa: E402
from nexus_web.build_scripts.delivery.install_steps import InstallStep, _macos_steps, _windows_steps
from nexus_web.build_scripts.generators.release_version import (  # noqa: E402
    ReleaseVersionError,
    assert_release_version_current,
)
from nexus_web.build_scripts.macos.runtime_confirmation import confirm_macos_runtime
from nexus_web.build_scripts.macos.runtime_transaction import (  # noqa: E402
    publish_macos_runtime_transaction,
)
from nexus_web.build_scripts.windows.build_identity import (  # noqa: E402
    WindowsExternalInputIdentity,
    WindowsExternalInputRoots,
    WindowsSourceIdentity,
    assert_windows_external_inputs_unchanged,
    assert_windows_source_identity_unchanged,
    freeze_windows_external_inputs,
    freeze_windows_source_identity,
    write_windows_external_input_identities,
    write_windows_source_identity,
)
from nexus_web.build_scripts.windows.framework_delivery import deliver_windows_framework  # noqa: E402
from nexus_web.build_scripts.windows.runtime_confirmation import confirm_windows_runtime
from nexus_web.build_scripts.windows.runtime_transaction import (  # noqa: E402
    WindowsFrameworkDelivery,
    WindowsPublishResult,
    WindowsPublishStage,
    WindowsPublishTargets,
    publish_windows_runtime_transaction,
    recover_windows_runtime_transaction,
)
from nexus_web.identity.runtime import (  # noqa: E402
    RUNTIME_NAME,
)
from nexus_web.native.abi import BRIDGE_MANIFEST_FILENAME, expected_bridge_filename, supported_bridge_abi  # noqa: E402
from nexus_web.runtime.availability.package.file_operations import sha256_file  # noqa: E402
from nexus_web.runtime.availability.package.install import (  # noqa: E402
    native_layout_for_public_runtime,
    public_runtime_layout,
)
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError  # noqa: E402

_WINDOWS_BUILD_SCRIPTS_ROOT = _BUILD_SCRIPTS_ROOT / "windows"
_PDB_RESOLVER_ROOT = _WEB_ROOT / "native" / "symbols" / "blender_pdb_resolver"
_MACOS_CACHE_ROOT = _REPO_ROOT / ".cache" / "native_compile" / "macos"
_MACOS_HELPER_BUILD_ROOT = _MACOS_CACHE_ROOT / "helper" / "build"
_MACOS_PUBLISH_STAGE_ROOT = _MACOS_CACHE_ROOT / "publish"
_WINDOWS_CACHE_ROOT = _REPO_ROOT / ".cache" / "native_compile" / "windows"
_MACOS_BRIDGE_ROOT = _WEB_ROOT / "bundles" / "macos" / "arm64"
_WINDOWS_BRIDGE_ROOT = _WEB_ROOT / "bundles" / "windows" / "x64"
_MACOS_BRIDGE_NAME = expected_bridge_filename("macos", "arm64")
_WINDOWS_BRIDGE_NAME = expected_bridge_filename("windows", "x64")
_PDB_EXTRACTOR_NAME = "blender_symbol_extractor.exe"
_DEFAULT_MACOS_CEF_ROOT = _REPO_ROOT / "CEF" / "Mac" / "cef_macos_arm64"
_DEFAULT_WINDOWS_CEF_ROOT = _REPO_ROOT / "CEF" / "Win" / "cef_windows_x64"
_DEFAULT_WINDOWS_VULKAN_SDK = Path(r"C:\VulkanSDK\1.4.350.0")
_FALLBACK_VS_ROOT = Path(r"C:\Program Files\Microsoft Visual Studio\2022\Community")

ConfigName = Literal["Debug", "Release"]


def _deliver_framework(args: argparse.Namespace) -> int:
    if sys.platform not in {"darwin", "win32"}:
        _write("Framework maintenance supports macOS and Windows only.")
        return 2

    deliver_framework = deliver_macos_framework if sys.platform == "darwin" else deliver_windows_framework
    source = Path(args.framework_source or _REPO_ROOT)
    try:
        deliver_framework(source, _REPO_ROOT, tuple(args.changed_path), recover=args.recover_framework)
    except (OSError, ValueError, RuntimeError) as exc:
        _write(str(exc))
        return 3
    _write("Framework maintenance completed; public runtime selection preserved.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    if args.recover_windows:
        recover_windows_runtime_transaction(
            layout=public_runtime_layout("windows", "x64"),
            rollback_parent=(Path(args.activate_to) if args.activate_to else _REPO_ROOT)
            / ".cache/windows_runtime_rollback",
        )
        return 0
    if args.framework_source or args.recover_framework:
        return _deliver_framework(args)
    return _install_runtime(args)


def _install_runtime(args: argparse.Namespace) -> int:
    try:
        assert_release_version_current(repo_root=_REPO_ROOT)
    except ReleaseVersionError as exc:
        _write(str(exc))
        return 2
    keep_cache = cast(bool, args.keep_cache)
    clean_build = cast(bool, args.clean_build)
    config_arg = cast(str | None, args.config)

    if sys.platform == "darwin":
        config: ConfigName = cast(ConfigName, config_arg or "Release")
        status = _install_macos(
            config=config,
            cef_root=_repo_relative_path(cast(str, args.cef_root) or str(_DEFAULT_MACOS_CEF_ROOT)),
            clean_build=clean_build,
        )
        if status == 0 and not keep_cache:
            _clean_cache_root(_MACOS_CACHE_ROOT)
        return status
    if sys.platform == "win32":
        return _install_windows_from_args(args)
    _write("Local native runtime install supports macOS arm64 and Windows x64 only.")
    return 2


def _install_windows_from_args(args: argparse.Namespace) -> int:
    config = cast(ConfigName, cast(str | None, args.config) or "Release")
    run_root = Path(args.run_root) if args.run_root else _new_windows_run_root()
    status = _install_windows(
        config=config,
        cef_root=_repo_relative_path(cast(str, args.cef_root) or str(_DEFAULT_WINDOWS_CEF_ROOT)),
        vulkan_sdk=_optional_path(cast(str, args.vulkan_sdk), _DEFAULT_WINDOWS_VULKAN_SDK),
        vs_root=_repo_relative_path(cast(str, args.vs_root)) if cast(str, args.vs_root) else _FALLBACK_VS_ROOT,
        clean_build=cast(bool, args.clean_build),
        skip_smoke=not cast(bool, args.run_windows_smoke),
        run_root=run_root,
        options=WindowsInstallOptions(
            blender=Path(args.blender) if args.blender else None,
            prepare_only=args.prepare_only,
            prepared=args.prepared,
            target_repo=Path(args.activate_to) if args.activate_to else None,
            changed_paths=tuple(args.changed_path),
            resolver_source=Path(args.resolver_source) if args.resolver_source else None,
        ),
    )
    if status == 0 and not args.keep_cache and not args.prepare_only:
        _clean_cache_root(run_root)
    return status


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    framework_mode = parser.add_mutually_exclusive_group()
    framework_mode.add_argument(
        "--framework-source",
        default="",
        help="Deliver a complete prepared framework candidate without updating the public runtime.",
    )
    parser.add_argument(
        "--changed-path",
        action="append",
        default=[],
        help="Exact framework delivery path; repeat for every changed file.",
    )
    framework_mode.add_argument(
        "--recover-framework",
        action="store_true",
        help="Recover an interrupted framework delivery before further maintenance.",
    )
    parser.add_argument("--config", choices=("Debug", "Release"), default=None)
    parser.add_argument("--cef-root", default="", help="Platform CEF root. Defaults to the repository lab root.")
    parser.add_argument("--vulkan-sdk", default="", help="Windows Vulkan SDK root.")
    parser.add_argument("--vs-root", default="", help="Windows Visual Studio root.")
    parser.add_argument("--clean-build", action="store_true", help="Clean build directories before compiling.")
    parser.add_argument(
        "--keep-cache", action="store_true", help="Keep .cache/native_compile after successful install."
    )
    parser.add_argument(
        "--run-windows-smoke",
        action="store_true",
        help="Run the Windows helper smoke before publishing the runtime.",
    )
    parser.add_argument("--blender", default="", help="Explicit Blender executable for validation and confirmation.")
    runtime_phase = parser.add_mutually_exclusive_group()
    runtime_phase.add_argument(
        "--prepare-only", action="store_true", help="Build and validate without activating any files."
    )
    runtime_phase.add_argument(
        "--prepared", action="store_true", help="Activate the frozen candidate at --run-root without rebuilding."
    )
    parser.add_argument(
        "--run-root", default="", help="Exact isolated Windows build directory under the repository cache."
    )
    parser.add_argument(
        "--activate-to", default="", help="Destination repository for a combined framework/runtime transaction."
    )
    parser.add_argument(
        "--resolver-source", default="", help="Prevalidated resolver and adjacent build_proof.json to reuse."
    )
    parser.add_argument(
        "--recover-windows", action="store_true", help="Recover the original combined Windows transaction."
    )
    args = parser.parse_args(argv)
    _validate_windows_options(parser, args)
    if (args.framework_source or args.recover_framework) and (
        args.prepare_only or args.prepared or args.activate_to or args.recover_windows
    ):
        parser.error("Framework-only and combined runtime modes cannot be mixed")
    if args.prepared and args.clean_build:
        parser.error("A prepared candidate must not be cleaned before activation")
    if args.prepared and not args.run_root:
        parser.error("--prepared requires --run-root")
    if not args.recover_windows and bool(args.changed_path) != bool(args.framework_source or args.activate_to):
        parser.error("--framework-source and --changed-path must be supplied together")
    return args


def _validate_windows_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    windows_names = (
        "blender",
        "prepare_only",
        "prepared",
        "run_root",
        "activate_to",
        "resolver_source",
        "recover_windows",
    )
    if any(getattr(args, name) for name in windows_names) and sys.platform != "win32":
        parser.error("Windows runtime options require Windows")
    candidate_names = ("prepare_only", "prepared", "changed_path", "resolver_source")
    if args.recover_windows and any(getattr(args, name) for name in candidate_names):
        parser.error("Recovery cannot be mixed with candidate preparation or activation")


def _install_macos(*, config: ConfigName, cef_root: Path, clean_build: bool) -> int:
    if platform.machine().lower() not in {"arm64", "aarch64"}:
        _write("macOS local install currently supports arm64 only.")
        return 2
    if _MACOS_PUBLISH_STAGE_ROOT.exists():
        shutil.rmtree(_MACOS_PUBLISH_STAGE_ROOT)
    steps = _macos_steps(config=config, cef_root=cef_root, clean_build=clean_build)
    for step in steps:
        status = _run_step("local-install", step)
        if status != 0:
            return status

    staged_bridge = _MACOS_PUBLISH_STAGE_ROOT / "bridge" / _MACOS_BRIDGE_NAME
    staged_manifest = _MACOS_PUBLISH_STAGE_ROOT / "bridge" / BRIDGE_MANIFEST_FILENAME
    _write_bridge_manifest(
        manifest_path=staged_manifest,
        platform_name="macos",
        arch="arm64",
        bridge_filename=_MACOS_BRIDGE_NAME,
        bridge_path=staged_bridge,
    )
    try:
        installed_app = publish_macos_runtime_transaction(
            config=config,
            built_app=_MACOS_HELPER_BUILD_ROOT / config / "candidate" / f"{RUNTIME_NAME}.app",
            staged_bridge=staged_bridge,
            staged_manifest=staged_manifest,
            bridge_root=_MACOS_BRIDGE_ROOT,
            confirm_runtime=confirm_macos_runtime,
        )
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        _write(str(exc))
        return 3
    _write(f"Mac runtime confirmed and old versions removed: {installed_app}")
    return 0


@dataclass(frozen=True)
class WindowsInstallOptions:
    blender: Path | None = None
    prepare_only: bool = False
    prepared: bool = False
    target_repo: Path | None = None
    changed_paths: tuple[str, ...] = ()
    resolver_source: Path | None = None


def _install_windows(
    *,
    config: ConfigName,
    cef_root: Path,
    vulkan_sdk: Path,
    vs_root: Path,
    clean_build: bool,
    skip_smoke: bool,
    run_root: Path,
    options: WindowsInstallOptions | None = None,
) -> int:
    options = options or WindowsInstallOptions()
    blender, prepare_only, prepared = options.blender, options.prepare_only, options.prepared
    resolver_source = options.resolver_source
    publish_stage_root = run_root / "publish"
    helper_install_root = run_root / "helper" / "install" / "nexus_web_ui_runtime"
    if clean_build:
        _clean_cache_root(run_root)
    if not prepared:
        _reset_windows_publish_stage(publish_stage_root)
    try:
        _ensure_windows_build_environment(vs_root)
        external_input_roots, external_inputs, source_identity = _freeze_windows_build_inputs(
            config=config,
            cef_root=cef_root,
            vulkan_sdk=vulkan_sdk,
            vs_root=vs_root,
            publish_stage_root=publish_stage_root,
            reuse=prepared,
        )
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        _write(str(exc))
        return 3
    steps = _windows_steps(
        config=config,
        cef_root=cef_root,
        vulkan_sdk=vulkan_sdk,
        vs_root=vs_root,
        skip_smoke=skip_smoke,
        run_root=run_root,
        publish_stage_root=publish_stage_root,
        helper_install_root=helper_install_root,
    )
    if not prepared:
        steps = _reuse_windows_artifacts(steps, publish_stage_root=publish_stage_root, resolver_source=resolver_source)
        if not prepare_only and any(step.name != "windows-cef-runtime" for step in steps):
            raise PublicRuntimeInstallError(
                "Finalize bundled native artifacts and framework identity before combined delivery."
            )
        for step in steps:
            status = _run_step("local-install", step)
            if status != 0:
                return status
    try:
        assert_windows_external_inputs_unchanged(external_input_roots, external_inputs)
        assert_windows_source_identity_unchanged(_REPO_ROOT, source_identity)
        staged_bridge_root = publish_stage_root / "bridge"
        staged_resolver_root = publish_stage_root / "resolver"
        _validate_windows_staged_executables(
            bridge_root=staged_bridge_root,
            resolver=staged_resolver_root / _PDB_EXTRACTOR_NAME,
            resolver_proof=staged_resolver_root / "build_proof.json",
            blender=blender,
        )
        assert_windows_external_inputs_unchanged(external_input_roots, external_inputs)
        assert_windows_source_identity_unchanged(_REPO_ROOT, source_identity)
        if prepare_only:
            _write(f"Windows candidate prepared without activation: {run_root}")
            return 0
        result = _activate_windows_candidate(config, run_root, source_identity, external_inputs, options)
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        _write(str(exc))
        return 3
    _write(f"Windows runtime transaction committed: {result.package_id}")
    _write("Windows execution confirmation and transaction cleanup completed.")
    return 0


def _activate_windows_candidate(
    config: ConfigName,
    run_root: Path,
    source_identity: WindowsSourceIdentity,
    external_inputs: tuple[WindowsExternalInputIdentity, ...],
    options: WindowsInstallOptions,
) -> WindowsPublishResult:
    helper_install_root = run_root / "helper/install/nexus_web_ui_runtime"
    staged_bridge_root = run_root / "publish/bridge"
    staged_resolver_root = run_root / "publish/resolver"
    native_layout = native_layout_for_public_runtime("windows", "x64")
    destination = options.target_repo or _REPO_ROOT
    return publish_windows_runtime_transaction(
        config=config,
        source_identity=source_identity,
        external_inputs=external_inputs,
        native_layout=native_layout,
        layout=public_runtime_layout("windows", "x64"),
        stage=WindowsPublishStage(
            runtime_root=helper_install_root,
            bridge=staged_bridge_root / _WINDOWS_BRIDGE_NAME,
            bridge_manifest=staged_bridge_root / BRIDGE_MANIFEST_FILENAME,
            resolver=staged_resolver_root / _PDB_EXTRACTOR_NAME,
            framework=WindowsFrameworkDelivery(_REPO_ROOT, options.target_repo, options.changed_paths)
            if options.target_repo is not None
            else None,
            confirm_runtime=lambda runtime: confirm_windows_runtime(
                runtime, repo_root=destination, blender=options.blender
            ),
        ),
        targets=WindowsPublishTargets(
            bridge=destination / _WINDOWS_BRIDGE_ROOT.relative_to(_REPO_ROOT) / _WINDOWS_BRIDGE_NAME,
            bridge_manifest=destination / _WINDOWS_BRIDGE_ROOT.relative_to(_REPO_ROOT) / BRIDGE_MANIFEST_FILENAME,
            resolver=destination / _PDB_RESOLVER_ROOT.relative_to(_REPO_ROOT) / _PDB_EXTRACTOR_NAME,
        ),
        rollback_parent=destination / ".cache/windows_runtime_rollback",
    )


def _freeze_windows_build_inputs(
    *,
    config: ConfigName,
    cef_root: Path,
    vulkan_sdk: Path,
    vs_root: Path,
    publish_stage_root: Path,
    reuse: bool = False,
) -> tuple[WindowsExternalInputRoots, tuple[WindowsExternalInputIdentity, ...], WindowsSourceIdentity]:
    external_input_roots = WindowsExternalInputRoots(
        config=config,
        cef_root=cef_root,
        vulkan_sdk=vulkan_sdk,
        vs_root=vs_root,
    )
    external_inputs = freeze_windows_external_inputs(external_input_roots)
    source_identity = freeze_windows_source_identity(_REPO_ROOT)
    if reuse:
        from nexus_web.build_scripts.windows.build_identity import (
            windows_external_inputs_manifest_sha256,
            windows_source_identity_manifest_sha256,
        )

        if sha256_file(publish_stage_root / "source_identity.json") != windows_source_identity_manifest_sha256(
            source_identity
        ) or sha256_file(publish_stage_root / "external_inputs.json") != windows_external_inputs_manifest_sha256(
            external_inputs
        ):
            raise PublicRuntimeInstallError("Prepared Windows candidate inputs changed; do not activate it.")
    else:
        write_windows_external_input_identities(publish_stage_root / "external_inputs.json", external_inputs)
        write_windows_source_identity(publish_stage_root / "source_identity.json", source_identity)
    return external_input_roots, external_inputs, source_identity


def _ensure_windows_build_environment(vs_root: Path) -> None:
    verify_native_compile = import_module(
        "nexus_web.build_scripts.windows.verify_native_compile" if __package__ else "windows.verify_native_compile"
    )
    ensure_msvc_environment = cast(Callable[[Path], bool], verify_native_compile._ensure_msvc_environment)
    if not ensure_msvc_environment(vs_root):
        raise PublicRuntimeInstallError("Cannot load the requested Visual Studio and Windows SDK build environment.")


def _reuse_windows_artifacts(
    steps: tuple[InstallStep, ...], *, publish_stage_root: Path, resolver_source: Path | None
) -> tuple[InstallStep, ...]:
    from nexus_web.build_scripts.windows.bridge_build_proof import validate_bridge_delivery

    remaining: list[InstallStep] = []
    for step in steps:
        if step.name == "windows-native-bridge":
            source = _WINDOWS_BRIDGE_ROOT / _WINDOWS_BRIDGE_NAME
            try:
                validate_bridge_delivery(source, repo_root=_REPO_ROOT)
            except (OSError, ValueError):
                remaining.append(step)
                continue
            names: tuple[str, ...] = (_WINDOWS_BRIDGE_NAME, BRIDGE_MANIFEST_FILENAME, "bridge.build-proof.json")
            target = publish_stage_root / "bridge"
        elif step.name == "windows-pdb-resolver":
            source = resolver_source or _PDB_RESOLVER_ROOT / _PDB_EXTRACTOR_NAME
            if not _reusable_resolver(source, explicit=resolver_source is not None):
                remaining.append(step)
                continue
            names = (_PDB_EXTRACTOR_NAME, "build_proof.json")
            target = publish_stage_root / "resolver"
        else:
            remaining.append(step)
            continue
        target.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copy2(source.parent / name, target / name)
        _write(f"Reused verified {step.name}; original build proof preserved.")
    return tuple(remaining)


def _reusable_resolver(source: Path, *, explicit: bool) -> bool:
    from nexus_web.build_scripts.windows.zig_resolver_build import ResolverBuildError, validate_resolver_build_proof

    try:
        validate_resolver_build_proof(source, source.parent / "build_proof.json")
    except ResolverBuildError:
        if explicit:
            raise
        return False
    return True


def _validate_windows_staged_executables(
    *, bridge_root: Path, resolver: Path, resolver_proof: Path, blender: Path | None = None
) -> None:
    from nexus_web.build_scripts.windows.zig_resolver_build import (
        ResolverBuildError,
        validate_resolver_build_proof,
    )

    try:
        validate_resolver_build_proof(resolver, resolver_proof)
    except ResolverBuildError as exc:
        raise PublicRuntimeInstallError(f"Staged Windows PDB resolver proof is invalid: {exc}") from exc
    bridge_script = (
        "from pathlib import Path; "
        "from nexus_web.native.bridge import check_native_bridge; "
        "r=check_native_bridge(Path(__import__('sys').argv[1])); "
        "print(r.message); raise SystemExit(0 if r.available else 1)"
    )
    _run_validation_command(
        "staged Windows bridge ABI self-check", (sys.executable, "-c", bridge_script, str(bridge_root))
    )

    blender_exe = blender or _find_blender_executable()
    blender_pdb = blender_exe.with_suffix(".pdb")
    if not blender_pdb.is_file():
        raise PublicRuntimeInstallError(f"Blender PDB is missing for resolver validation: {blender_pdb}")
    _run_validation_command(
        "staged Windows PDB resolver full extraction",
        (
            str(resolver),
            "--exe",
            str(blender_exe),
            "--pdb-path",
            str(blender_pdb),
        ),
    )


def _find_blender_executable() -> Path:
    for parent in (_REPO_ROOT, *_REPO_ROOT.parents):
        candidate = parent / "blender.exe"
        if candidate.is_file():
            return candidate
    raise PublicRuntimeInstallError("Cannot locate blender.exe above the repository for PDB resolver validation.")


def _run_validation_command(name: str, command: tuple[str, ...]) -> None:
    completed = subprocess.run(command, cwd=_REPO_ROOT, check=False, capture_output=True, text=True)
    if completed.returncode == 0:
        _write(f"{name}: ok")
        return
    detail = completed.stderr.strip() or completed.stdout.strip() or f"exit code {completed.returncode}"
    raise PublicRuntimeInstallError(f"{name} failed: {detail}")


def _write_bridge_manifest(
    *,
    manifest_path: Path,
    platform_name: str,
    arch: str,
    bridge_filename: str,
    bridge_path: Path,
) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "status": "ready",
        "platform": platform_name,
        "arch": arch,
        "bridge_filename": bridge_filename,
        "bridge_abi": supported_bridge_abi(platform_name, arch),
        "sha256": sha256_file(bridge_path),
    }
    manifest_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _run_step(prefix: str, step: InstallStep) -> int:
    _write(f"[{prefix}] {step.name}")
    completed = subprocess.run(step.command, cwd=_REPO_ROOT, check=False)
    if completed.returncode != 0:
        _write(f"{step.name} failed with exit code {completed.returncode}.")
        return int(completed.returncode)
    missing_outputs = tuple(path for path in step.expected_outputs if not path.exists())
    if missing_outputs:
        _write(f"{step.name} did not produce expected output:")
        for path in missing_outputs:
            _write(f"- {path}")
        return 3
    return 0


def _clean_cache_root(cache_root: Path) -> None:
    resolved_cache = cache_root.resolve(strict=False)
    resolved_allowed = (_REPO_ROOT / ".cache" / "native_compile").resolve(strict=False)
    if resolved_cache != resolved_allowed and not resolved_cache.is_relative_to(resolved_allowed):
        raise ValueError(f"Refusing to clean cache root outside {resolved_allowed}: {cache_root}")
    if cache_root.exists():
        shutil.rmtree(cache_root)
    parent = cache_root.parent
    while parent == resolved_allowed or parent.resolve(strict=False).is_relative_to(resolved_allowed):
        try:
            parent.rmdir()
        except OSError:
            break
        if parent == resolved_allowed:
            break
        parent = parent.parent


def _new_windows_run_root() -> Path:
    return _WINDOWS_CACHE_ROOT / uuid4().hex[:8]


def _reset_windows_publish_stage(publish_stage_root: Path) -> None:
    _clean_cache_root(publish_stage_root)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "InstallStep",
    "main",
]
