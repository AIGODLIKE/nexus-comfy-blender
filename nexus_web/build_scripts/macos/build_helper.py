# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Build and install the local macOS Nexus UI Web CEF runtime."""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Literal, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_write = cast(Callable[[str], None], _repo_root_module.write_line)
_repo_relative_path = cast(Callable[[str], Path], _repo_root_module.repo_relative_path)

_REPO_ROOT = cast(Path, _repo_root_module.REPO_ROOT)
_ensure_repo_root_on_path()

from nexus_web.build_scripts._shared.runtime_licenses import (  # noqa: E402
    RUNTIME_LICENSE_DIR_NAME,
    RuntimeLicensePackagingError,
    install_runtime_legal_files,
)
from nexus_web.build_scripts.generators.release_version import (  # noqa: E402
    ReleaseVersionError,
    assert_release_version_current,
)
from nexus_web.build_scripts.macos.build_inputs import (  # noqa: E402
    BUILD_RECORD_NAME,
    MacOSBuildInputs,
    assert_macos_build_inputs_unchanged,
    cmake_build_paths_match,
    freeze_macos_build_inputs,
    native_build_is_current,
    selected_macos_toolchain,
    write_macos_build_record,
)
from nexus_web.build_scripts.macos.build_proof import (  # noqa: E402
    candidate_bridge,
    runtime_artifacts,
    validate_native_inputs,
    write_native_build_proof,
)
from nexus_web.build_scripts.macos.runtime_candidate import assemble_runtime_candidate  # noqa: E402
from nexus_web.build_scripts.macos.signing import require_signing_identity  # noqa: E402
from nexus_web.build_scripts.macos.signing import sign_runtime_app as _sign_app
from nexus_web.contracts.json import stable_json_file_text  # noqa: E402
from nexus_web.identity.runtime import (  # noqa: E402
    MACOS_FRAME_BROKER_EXECUTABLE_NAME,
    RUNTIME_NAME,
)
from nexus_web.runtime.availability.package.file_operations import sha256_file  # noqa: E402
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError  # noqa: E402
from nexus_web.runtime.availability.package.macos import (  # noqa: E402
    MACOS_NESTED_HELPER_EXECUTABLES,
    MACOS_RUNTIME_HASH_CHECK_ENTRIES,
    MACOS_RUNTIME_REQUIRED_ENTRIES,
    create_macos_runtime_identity_payload,
    macos_runtime_identity_path,
)
from nexus_web.runtime.availability.package.macos_build_proof import (  # noqa: E402
    load_native_build_proof,
    proof_path,
)
from nexus_web.runtime.availability.package.metadata import (  # noqa: E402
    runtime_release_relative_path,
    write_runtime_release,
)

_WEB_ROOT = _REPO_ROOT / "nexus_web"
_HELPER_SOURCE = _WEB_ROOT / "cef" / "helper_src" / "macos"
_DEFAULT_LAB_ROOT = _REPO_ROOT / "CEF" / "Mac"
_DEFAULT_CEF_ROOT = _DEFAULT_LAB_ROOT / "cef_macos_arm64"
_DEFAULT_BUILD_DIR = _DEFAULT_LAB_ROOT / "build" / RUNTIME_NAME
_HELPER_TARGET = RUNTIME_NAME
_FRAME_BROKER_TARGET = MACOS_FRAME_BROKER_EXECUTABLE_NAME
_PROJECT_NOTICE = _WEB_ROOT / "cef" / "packaging" / "licenses" / "godwinmix" / "NEXUS_UI_WEB_NOTICE.txt"
_MACOS_RUNTIME_LICENSE_DIR = Path("Contents", "Resources", RUNTIME_LICENSE_DIR_NAME)


@dataclass(frozen=True, slots=True)
class _BuildOptions:
    cef_root: Path
    build_dir: Path
    output_app: Path | None
    config: str
    arch: str
    generator: str
    build_only: bool
    configure_only: bool
    clean: bool
    no_install: bool
    compile_only: bool = False
    bridge: Path | None = None


def _require_tool(name: str) -> str | None:
    path = shutil.which(name)
    if path is None:
        _write(f"Required tool not found: {name}")
    return path


def _run(command: tuple[str, ...]) -> int:
    _write(shlex.join(command))
    completed = subprocess.run(command, check=False)
    return completed.returncode


def _validate_cef_root(cef_root: Path, config: str) -> bool:
    required_paths = (
        cef_root / "cmake" / "FindCEF.cmake",
        cef_root / "libcef_dll" / "CMakeLists.txt",
        cef_root / config / "Chromium Embedded Framework.framework",
        cef_root / "LICENSE.txt",
        cef_root / "CREDITS.html",
    )
    for path in required_paths:
        if not path.exists():
            _write(f"CEF binary root is incomplete: {path}")
            return False
    return True


def install_macos_runtime_legal_files(*, cef_root: Path, app: Path) -> None:
    """Install all legal files required by a distributable macOS runtime."""

    install_runtime_legal_files(
        repo_root=_REPO_ROOT,
        project_notice=_PROJECT_NOTICE,
        cef_root=cef_root,
        license_dir=app / _MACOS_RUNTIME_LICENSE_DIR,
    )


def _configure(
    *,
    cmake: str,
    cef_root: Path,
    build_dir: Path,
    config: str,
    arch: str,
    generator: str,
    inputs: MacOSBuildInputs,
) -> int:
    return _run(
        (
            cmake,
            "-G",
            generator,
            "-S",
            str(_HELPER_SOURCE),
            "-B",
            str(build_dir),
            f"-DCEF_ROOT={cef_root}",
            f"-DPROJECT_ARCH={arch}",
            f"-DCMAKE_BUILD_TYPE={config}",
            f"-DCMAKE_C_COMPILER={inputs.toolchain.cc}",
            f"-DCMAKE_CXX_COMPILER={inputs.toolchain.cxx}",
            f"-DCMAKE_OBJCXX_COMPILER={inputs.toolchain.cxx}",
            f"-DCMAKE_OSX_SYSROOT={inputs.toolchain.sdk}",
            f"-DCMAKE_MAKE_PROGRAM={inputs.toolchain.ninja}",
        )
    )


def _build(*, cmake: str, build_dir: Path, config: str, clean_first: bool = False) -> int:
    build_exit = _run(
        (
            cmake,
            "--build",
            str(build_dir),
            *(("--clean-first",) if clean_first else ()),
            "--config",
            config,
            "--target",
            _HELPER_TARGET,
            "--parallel",
        )
    )
    if build_exit != 0:
        return build_exit
    return _run(
        (
            cmake,
            "--build",
            str(build_dir),
            "--config",
            config,
            "--target",
            "NexusWebHelperCommonCheck",
            "--parallel",
        )
    )


def _built_helper_app(build_dir: Path, config: str) -> Path:
    return build_dir / config / f"{_HELPER_TARGET}.app"


def _built_frame_broker(build_dir: Path, config: str) -> Path:
    return build_dir / config / _FRAME_BROKER_TARGET


def _resolved(path: Path) -> Path:
    return path.resolve(strict=False)


def _paths_match(left: Path, right: Path) -> bool:
    return _resolved(left) == _resolved(right)


def _path_contains(parent: Path, child: Path) -> bool:
    return _resolved(child).is_relative_to(_resolved(parent))


def _install_app(source_app: Path, output_app: Path) -> bool:
    from nexus_web.runtime.availability.package.macos import copy_macos_download_markers
    from nexus_web.runtime.availability.package.macos_build_proof import verify_macos_build_signature

    if _paths_match(source_app, output_app):
        verify_macos_build_signature(source_app)
        return True
    if _path_contains(output_app, source_app) or _path_contains(source_app, output_app):
        _write("Runtime copy source and destination must be separate directories.")
        return False
    if output_app.exists() or output_app.is_symlink():
        _write("Runtime output already exists; choose a new directory for the sealed candidate.")
        return False
    output_app.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nexus-copy-", dir=output_app.parent) as temporary:
        staged = Path(temporary) / output_app.name
        shutil.copytree(source_app, staged, symlinks=True)
        copy_macos_download_markers(source_app, staged)
        verify_macos_build_signature(staged)
        staged.rename(output_app)
    return True


def install_frame_broker(source_broker: Path, output_app: Path) -> bool:
    if not source_broker.is_file():
        _write(f"Frame broker was not produced: {source_broker}")
        return False
    target_broker = output_app / "Contents" / "MacOS" / _FRAME_BROKER_TARGET
    target_broker.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_broker, target_broker)
    target_broker.chmod(target_broker.stat().st_mode | 0o111)
    return True


def sign_runtime_app(app: Path) -> bool:
    try:
        _sign_app(app)
    except subprocess.CalledProcessError as exc:
        _write(f"Runtime app signing failed: {exc.stderr.strip() or str(exc)}")
        return False
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _write(f"Runtime app signing failed: {exc}")
        return False
    return True


def _web_version_text() -> str:
    return assert_release_version_current(repo_root=_REPO_ROOT).text


def _collect_macos_file_hashes(app: Path) -> dict[str, str]:
    entries = (*MACOS_RUNTIME_HASH_CHECK_ENTRIES, runtime_release_relative_path("macos").as_posix())
    return {relative: sha256_file(app / relative) for relative in entries if (app / relative).is_file()}


def write_macos_runtime_identity(*, app: Path, config: str) -> Path:
    _web_version_text()
    native = load_native_build_proof(proof_path(app), artifacts_root=app)
    if native.target != "runtime" or native.config != config:
        raise ValueError("Original macOS native proof does not match this runtime configuration.")
    file_hashes = _collect_macos_file_hashes(app)
    payload = create_macos_runtime_identity_payload(
        nexus_web_ui_version=native.framework_version,
        runtime_version=f"local-{native.config.lower()}",
        build_kind=native.config.lower(),
        file_sha256=file_hashes,
        built_from_commit=native.source_identity,
        built_at_utc=native.built_at_utc,
    )
    payload["required_entries"] = [
        str(entry) for entry in sorted(set(MACOS_RUNTIME_REQUIRED_ENTRIES) | set(file_hashes))
    ]
    identity_path = macos_runtime_identity_path(app)
    identity_path.parent.mkdir(parents=True, exist_ok=True)
    identity_path.write_text(stable_json_file_text(payload), encoding="utf-8")
    return identity_path


def _install_public_runtime_app(*, built_app: Path, bridge: Path, config: str) -> int:
    from nexus_web.build_scripts.delivery.install_local_runtime import _write_bridge_manifest
    from nexus_web.build_scripts.macos.runtime_confirmation import confirm_macos_runtime
    from nexus_web.build_scripts.macos.runtime_transaction import publish_macos_runtime_transaction
    from nexus_web.native.abi import BRIDGE_MANIFEST_FILENAME

    _web_version_text()
    try:
        with tempfile.TemporaryDirectory(prefix="nexus-macos-install-") as temporary:
            manifest = Path(temporary) / BRIDGE_MANIFEST_FILENAME
            _write_bridge_manifest(
                manifest_path=manifest,
                platform_name="macos",
                arch="arm64",
                bridge_filename=bridge.name,
                bridge_path=bridge,
            )
            installed = publish_macos_runtime_transaction(
                config=cast(Literal["Debug", "Release"], config),
                built_app=built_app,
                staged_bridge=bridge,
                staged_manifest=manifest,
                bridge_root=_REPO_ROOT / "nexus_web/bundles/macos/arm64",
                confirm_runtime=confirm_macos_runtime,
            )
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        _write(str(exc))
        return 3
    _write(f"Installed and confirmed public runtime: {installed}")
    return 0


def _install_direct_runtime_app(*, built_app: Path, output_app: Path) -> int:
    _web_version_text()
    if not _install_app(built_app, output_app):
        return 2
    _write(f"Copied sealed runtime app: {output_app}")
    return 0


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cef-root", default=str(_DEFAULT_CEF_ROOT), help="Path to the unpacked CEF binary root.")
    parser.add_argument("--build-dir", default=str(_DEFAULT_BUILD_DIR), help="CMake build directory.")
    parser.add_argument("--output-app", default="", help="Optional direct helper .app output path for diagnostics.")
    parser.add_argument("--config", choices=("Debug", "Release"), default="Release", help="CEF build configuration.")
    parser.add_argument("--arch", default="arm64", help="macOS CEF project architecture.")
    parser.add_argument("--generator", default="Ninja", help="CMake generator.")
    parser.add_argument("--build-only", action="store_true", help="Skip CMake configure and only build.")
    parser.add_argument("--configure-only", action="store_true", help="Run CMake configure and stop before build.")
    parser.add_argument("--clean", action="store_true", help="Remove the build directory before configuring.")
    parser.add_argument("--no-install", action="store_true", help="Do not replace the active helper app.")
    parser.add_argument(
        "--compile-only", action="store_true", help="Only check compilation; do not assemble or sign a candidate."
    )
    parser.add_argument("--bridge", default=None, help="Already-built bridge with its original build proof.")
    return parser.parse_args(argv)


def _build_options(args: argparse.Namespace) -> _BuildOptions:
    output_app_arg = cast(str, args.output_app)
    return _BuildOptions(
        cef_root=_repo_relative_path(cast(str, args.cef_root)),
        build_dir=_repo_relative_path(cast(str, args.build_dir)),
        output_app=_repo_relative_path(output_app_arg) if output_app_arg else None,
        config=cast(str, args.config),
        arch=cast(str, args.arch),
        generator=cast(str, args.generator),
        build_only=cast(bool, args.build_only),
        configure_only=cast(bool, args.configure_only),
        clean=cast(bool, args.clean),
        no_install=cast(bool, args.no_install),
        compile_only=cast(bool, args.compile_only),
        bridge=_repo_relative_path(cast(str, args.bridge)) if args.bridge else None,
    )


def _validated_cmake(options: _BuildOptions) -> str | None:
    if options.generator != "Ninja" or options.arch != "arm64":
        _write("The recorded macOS build supports Ninja and arm64 only.")
        return None
    if options.build_only and options.configure_only:
        _write("--build-only and --configure-only cannot be used together.")
        return None
    if options.build_only and options.clean:
        _write("--clean cannot be used with --build-only.")
        return None
    cmake = _require_tool("cmake")
    if cmake is None:
        return None
    if options.generator == "Ninja" and _require_tool("ninja") is None:
        return None
    if not _HELPER_SOURCE.is_dir():
        _write(f"Helper source does not exist: {_HELPER_SOURCE}")
        return None
    if not _validate_cef_root(options.cef_root, options.config):
        return None
    return cmake


def _can_reuse_native_build(options: _BuildOptions, inputs: MacOSBuildInputs, outputs: tuple[Path, ...]) -> bool:
    return (
        not options.clean
        and proof_path(_built_helper_app(options.build_dir, options.config)).is_file()
        and native_build_is_current(options.build_dir / BUILD_RECORD_NAME, inputs, outputs)
        and cmake_build_paths_match(options.build_dir, _HELPER_SOURCE, options.cef_root)
    )


def _run_requested_cmake(options: _BuildOptions, cmake: str, inputs: MacOSBuildInputs) -> int:
    app = _built_helper_app(options.build_dir, options.config)
    outputs = (
        app,
        _built_frame_broker(options.build_dir, options.config),
        options.build_dir / "CMakeCache.txt",
        options.build_dir / "build.ninja",
        options.build_dir / "CMakeFiles" / "rules.ninja",
    )
    record = options.build_dir / BUILD_RECORD_NAME
    reuse = _can_reuse_native_build(options, inputs, outputs)
    if options.build_only and not reuse:
        _write("--build-only requires matching recorded native inputs and outputs; configure a fresh build first.")
        return 2
    if options.clean and options.build_dir.exists():
        shutil.rmtree(options.build_dir)
    if not options.build_only:
        if not reuse:
            cache = options.build_dir / "CMakeCache.txt"
            cache.unlink(missing_ok=True)
            cmake_files = options.build_dir / "CMakeFiles"
            if cmake_files.exists():
                shutil.rmtree(cmake_files)
        configure_exit = _configure(
            cmake=cmake,
            cef_root=options.cef_root,
            build_dir=options.build_dir,
            config=options.config,
            arch=options.arch,
            generator=options.generator,
            inputs=inputs,
        )
        if configure_exit != 0:
            return configure_exit
    if options.configure_only:
        return 0
    original = load_native_build_proof(proof_path(app), artifacts_root=app) if reuse else None
    if original is not None:
        validate_native_inputs(original, inputs)
    result = _build(cmake=cmake, build_dir=options.build_dir, config=options.config, clean_first=not reuse)
    if result == 0:
        built_app = _built_helper_app(options.build_dir, options.config)
        for parts in MACOS_NESTED_HELPER_EXECUTABLES:
            plist = Path(parts[2], "Contents", "Info.plist")
            shutil.copy2(built_app.parent / plist, built_app / "Contents" / "Frameworks" / plist)
        install_macos_runtime_legal_files(cef_root=options.cef_root, app=built_app)
        write_runtime_release(built_app, "macos")
        if original is None:
            write_native_build_proof(
                path=proof_path(built_app),
                inputs=inputs,
                target="runtime",
                artifacts_root=built_app,
                artifacts=runtime_artifacts(built_app),
            )
        else:
            load_native_build_proof(proof_path(built_app), artifacts_root=built_app)
        write_macos_runtime_identity(app=built_app, config=options.config)
        assert_macos_build_inputs_unchanged(_REPO_ROOT, inputs, cef_root=options.cef_root)
        write_macos_build_record(record, inputs, outputs)
    return result


def _built_runtime_products(options: _BuildOptions) -> tuple[Path, Path] | None:
    built_app = _built_helper_app(options.build_dir, options.config)
    if not built_app.is_dir():
        _write(f"Helper app was not produced: {built_app}")
        return None
    built_broker = _built_frame_broker(options.build_dir, options.config)
    if not built_broker.is_file():
        _write(f"Frame broker was not produced: {built_broker}")
        return None
    return built_app, built_broker


def _install_built_runtime(options: _BuildOptions, inputs: MacOSBuildInputs) -> int:
    products = _built_runtime_products(options)
    if products is None:
        return 3
    built_app, built_broker = products
    if options.compile_only:
        return 0
    bridge = candidate_bridge(options.build_dir, options.bridge)
    candidate = assemble_runtime_candidate(
        built_app=built_app,
        built_broker=built_broker,
        cef_root=options.cef_root,
        inputs=inputs,
        bridge=bridge,
    )
    if options.no_install:
        _write(f"Signed runtime candidate (not installed): {candidate}")
        return 0
    if options.output_app is None:
        return _install_public_runtime_app(built_app=candidate, bridge=bridge, config=options.config)
    return _install_direct_runtime_app(built_app=candidate, output_app=options.output_app)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    try:
        assert_release_version_current(repo_root=_REPO_ROOT)
    except ReleaseVersionError as exc:
        _write(str(exc))
        return 2

    if sys.platform != "darwin":
        _write("The macOS Nexus UI Web runtime can only be built on macOS.")
        return 2
    options = _build_options(args)
    cmake = _validated_cmake(options)
    if cmake is None:
        return 2
    try:
        if not options.compile_only and not options.configure_only:
            require_signing_identity()
        inputs = freeze_macos_build_inputs(
            _REPO_ROOT, toolchain=selected_macos_toolchain(), config=options.config, cef_root=options.cef_root
        )
        build_exit = _run_requested_cmake(options, cmake, inputs)
        return build_exit if build_exit != 0 or options.configure_only else _install_built_runtime(options, inputs)
    except (OSError, ValueError, RuntimeLicensePackagingError, subprocess.SubprocessError) as exc:
        _write(f"macOS build failed: {exc}")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
