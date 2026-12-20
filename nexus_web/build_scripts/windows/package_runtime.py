"""Package the Windows Nexus UI Web runtime ZIP."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Final, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_REPO_ROOT = cast(Path, _repo_root_module.REPO_ROOT)
_ensure_repo_root_on_path()

from nexus_web.build_scripts._shared.runtime_licenses import (  # noqa: E402
    RuntimeLicensePackagingError,
    remove_superseded_legal_files,
)
from nexus_web.build_scripts.generators.release_version import (  # noqa: E402
    ReleaseVersionError,
    assert_release_version_current,
)
from nexus_web.build_scripts.windows.build_proof import validate_windows_build_proof_source  # noqa: E402
from nexus_web.build_scripts.windows.pe_imports import PeImportError, read_imported_dlls  # noqa: E402
from nexus_web.build_scripts.windows.runtime_components import (  # noqa: E402
    WindowsRuntimeComponentError,
    install_windows_runtime_legal_files,
    validate_windows_runtime_components,
)
from nexus_web.build_scripts.windows.runtime_zip import (  # noqa: E402
    _RUNTIME_ZIP_PREFIX,
    _WINDOWS_DISTRIBUTION_REQUIRED_ENTRIES,
    WindowsRuntimePackagingError,
    _is_forbidden_dir,
    _is_forbidden_file,
    validate_windows_runtime_zip,
)
from nexus_web.cef.version_config import WINDOWS_CEF_PLATFORM_KEY, load_cef_build_config  # noqa: E402
from nexus_web.contracts.json import stable_json_file_text  # noqa: E402
from nexus_web.identity.runtime import RUNTIME_NAME, RUNTIME_TEMP_DIR_PREFIX  # noqa: E402
from nexus_web.runtime.availability.package.file_operations import sha256_file  # noqa: E402
from nexus_web.runtime.availability.package.metadata import (  # noqa: E402
    RUNTIME_RELEASE_FILENAME,
    RUNTIME_RELEASE_VERSION,
    write_runtime_release,
)
from nexus_web.runtime.availability.package.windows import (  # noqa: E402
    WINDOWS_HELPER_DIR_NAME,
    WINDOWS_HELPER_DLL_NAME,
    WINDOWS_HELPER_EXE_NAME,
    WINDOWS_RUNTIME_IDENTITY_FILENAME,
    WINDOWS_RUNTIME_LICENSE_DIR,
    create_windows_runtime_identity_payload,
    load_windows_runtime_identity,
    validate_windows_runtime_package_deep,
)
from nexus_web.runtime.availability.package.windows_build_proof import (  # noqa: E402
    WINDOWS_BUILD_PROOF_FILENAME,
    WindowsBuildProofError,
    load_windows_build_proof,
)

_DEFAULT_HELPER_DIR: Final = _REPO_ROOT / "CEF" / "Win" / WINDOWS_HELPER_DIR_NAME
_DEFAULT_CEF_ROOT: Final = _REPO_ROOT / "CEF" / "Win" / "cef_windows_x64"
_SYSTEM_DLL_NAMES: Final[frozenset[str]] = frozenset(
    {
        "advapi32.dll",
        "bcrypt.dll",
        "cfgmgr32.dll",
        "comctl32.dll",
        "comdlg32.dll",
        "crypt32.dll",
        "d3d11.dll",
        "dcomp.dll",
        "dwmapi.dll",
        "dxgi.dll",
        "gdi32.dll",
        "imm32.dll",
        "kernel32.dll",
        "ntdll.dll",
        "ole32.dll",
        "oleaut32.dll",
        "powrprof.dll",
        "propsys.dll",
        "psapi.dll",
        "secur32.dll",
        "setupapi.dll",
        "shell32.dll",
        "shlwapi.dll",
        "user32.dll",
        "userenv.dll",
        "uxtheme.dll",
        "version.dll",
        "winhttp.dll",
        "winmm.dll",
        "ws2_32.dll",
    }
)
_MSVC_RUNTIME_PREFIXES: Final[tuple[str, ...]] = ("concrt", "msvcp", "vcruntime")


@dataclass(frozen=True, slots=True)
class DependencyReport:
    imported_dlls: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WindowsRuntimePackageResult:
    zip_path: Path
    zip_sha256: str
    build_id: str
    identity_path: Path | None
    copied_file_count: int
    dependency_report: DependencyReport | None


@dataclass(frozen=True, slots=True)
class WindowsRuntimeMetadataSyncResult:
    identity_path: Path
    copied_file_count: int
    dependency_report: DependencyReport | None


@dataclass(frozen=True, slots=True)
class _WindowsRuntimeStageResult:
    copied_file_count: int
    dependency_report: DependencyReport | None


def _write_stdout(message: str) -> None:
    sys.stdout.write(message + "\n")


def _write_stderr(message: str) -> None:
    sys.stderr.write(message + "\n")


def _desktop_dir() -> Path:
    candidates: list[Path] = []
    user_profile = os.environ.get("USERPROFILE")
    if user_profile:
        candidates.append(Path(user_profile) / "Desktop")
    one_drive = os.environ.get("OneDrive")
    if one_drive:
        candidates.append(Path(one_drive) / "Desktop")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return Path.home() / "Desktop"


def _release_version_text() -> str:
    try:
        return assert_release_version_current(repo_root=_REPO_ROOT).text
    except ReleaseVersionError as exc:
        raise WindowsRuntimePackagingError(str(exc)) from exc


def _default_zip_name(*, built_at_utc: str, build_id: str) -> str:
    date_text = built_at_utc[:10].replace("-", "")
    identity_suffix = build_id.removeprefix("windows-x64-")
    cef_major = load_cef_build_config(WINDOWS_CEF_PLATFORM_KEY).cef_version.split(".", 1)[0]
    return f"{RUNTIME_NAME}_Windows_x64_{RUNTIME_RELEASE_VERSION}_CEF{cef_major}_{date_text}_{identity_suffix}.zip"


def _copy_helper_tree(helper_dir: Path, staging_root: Path) -> int:
    copied = 0
    for current_root, dirnames, filenames in os.walk(helper_dir):
        current_path = Path(current_root)
        dirnames[:] = [dirname for dirname in dirnames if not _is_forbidden_dir(dirname)]
        for filename in filenames:
            if _is_forbidden_file(filename):
                continue
            src_path = current_path / filename
            relative_path = src_path.relative_to(helper_dir)
            dst_path = staging_root / relative_path
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dst_path)
            copied += 1
    return copied


def _ensure_required_entries(package_root: Path) -> None:
    for relative_path in _WINDOWS_DISTRIBUTION_REQUIRED_ENTRIES:
        required = package_root / Path(relative_path)
        if not required.exists():
            raise WindowsRuntimePackagingError(f"Windows 运行包缺少必要文件：{required}")


def _collect_file_hashes(package_root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(package_root.rglob("*")):
        if not path.is_file() or path.name == WINDOWS_RUNTIME_IDENTITY_FILENAME:
            continue
        relative_path = path.relative_to(package_root).as_posix()
        hashes[relative_path] = sha256_file(path)
    return hashes


def _write_identity(
    *,
    package_root: Path,
    nexus_web_ui_version: str,
    built_from_commit: str,
    built_at_utc: str,
) -> Path:
    write_runtime_release(package_root, "windows")
    payload = create_windows_runtime_identity_payload(
        nexus_web_ui_version=nexus_web_ui_version,
        file_sha256=_collect_file_hashes(package_root),
        built_from_commit=built_from_commit,
        built_at_utc=built_at_utc,
    )
    identity_path = package_root / WINDOWS_RUNTIME_IDENTITY_FILENAME
    identity_path.write_text(stable_json_file_text(payload), encoding="utf-8")
    return identity_path


def _is_system_dll(name: str) -> bool:
    lower_name = name.lower()
    return lower_name in _SYSTEM_DLL_NAMES or lower_name.startswith(("api-ms-win-", "ext-ms-win-"))


def _is_msvc_runtime_dll(name: str) -> bool:
    lower_name = name.lower()
    return lower_name.startswith(_MSVC_RUNTIME_PREFIXES)


def check_helper_dependencies(package_root: Path) -> DependencyReport:
    """Check the helper's direct PE DLL imports against package contents."""

    helper_path = package_root / WINDOWS_HELPER_EXE_NAME
    try:
        imported_dlls = tuple(
            sorted(
                set(read_imported_dlls(helper_path)) | set(read_imported_dlls(package_root / WINDOWS_HELPER_DLL_NAME))
            )
        )
    except PeImportError as exc:
        raise WindowsRuntimePackagingError(f"helper PE 依赖解析失败：{exc}") from exc
    local_dlls = {path.name.lower() for path in package_root.glob("*.dll")}
    missing_local = tuple(dll for dll in imported_dlls if dll.lower() not in local_dlls and not _is_system_dll(dll))
    missing_msvc_runtime = tuple(dll for dll in missing_local if _is_msvc_runtime_dll(dll))
    if missing_msvc_runtime:
        raise WindowsRuntimePackagingError(
            "helper 依赖未随包提供的 VC++ 运行库："
            + ", ".join(missing_msvc_runtime)
            + "。当前正式策略是 helper 必须静态链接或显式携带合法 redistributable DLL。"
        )
    if missing_local:
        raise WindowsRuntimePackagingError("helper 依赖未随包提供的 DLL：" + ", ".join(missing_local))
    return DependencyReport(
        imported_dlls=imported_dlls,
    )


def _write_zip(package_root: Path, zip_path: Path) -> None:
    if zip_path.exists():
        raise WindowsRuntimePackagingError(f"输出 ZIP 已存在：{zip_path}")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = Path(*_RUNTIME_ZIP_PREFIX)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for src_path in sorted(path for path in package_root.rglob("*") if path.is_file()):
            arcname = (prefix / src_path.relative_to(package_root)).as_posix()
            archive.write(src_path, arcname)


def _sync_runtime_metadata_to_helper_dir(helper_dir: Path, package_root: Path) -> None:
    license_src = package_root / WINDOWS_RUNTIME_LICENSE_DIR
    license_dst = helper_dir / WINDOWS_RUNTIME_LICENSE_DIR
    license_dst.mkdir(parents=True, exist_ok=True)
    try:
        remove_superseded_legal_files(license_dst, repo_root=_REPO_ROOT, apache_only=True)
    except RuntimeLicensePackagingError as exc:
        raise WindowsRuntimePackagingError(str(exc)) from exc
    for path in license_src.iterdir():
        if path.is_file():
            shutil.copy2(path, license_dst / path.name)
    shutil.copy2(package_root / WINDOWS_BUILD_PROOF_FILENAME, helper_dir / WINDOWS_BUILD_PROOF_FILENAME)
    shutil.copy2(package_root / WINDOWS_RUNTIME_IDENTITY_FILENAME, helper_dir / WINDOWS_RUNTIME_IDENTITY_FILENAME)
    shutil.copy2(package_root / RUNTIME_RELEASE_FILENAME, helper_dir / RUNTIME_RELEASE_FILENAME)


def _stage_windows_runtime_package(
    *,
    helper_dir: Path,
    cef_root: Path,
    package_root: Path,
    build_proof_path: Path,
    check_dependencies: bool,
) -> _WindowsRuntimeStageResult:
    try:
        proof = load_windows_build_proof(
            build_proof_path,
            helper_path=helper_dir / WINDOWS_HELPER_EXE_NAME,
        )
        validate_windows_build_proof_source(proof, repo_root=_REPO_ROOT)
    except WindowsBuildProofError as exc:
        raise WindowsRuntimePackagingError(str(exc)) from exc
    copied_file_count = _copy_helper_tree(helper_dir, package_root)
    shutil.copy2(build_proof_path, package_root / WINDOWS_BUILD_PROOF_FILENAME)
    try:
        install_windows_runtime_legal_files(
            cef_root=cef_root,
            license_dir=package_root / WINDOWS_RUNTIME_LICENSE_DIR,
        )
    except WindowsRuntimeComponentError as exc:
        raise WindowsRuntimePackagingError(str(exc)) from exc
    _ensure_required_entries(package_root)
    try:
        validate_windows_runtime_components(
            cef_root=cef_root,
            package_root=package_root,
            license_dir=package_root / WINDOWS_RUNTIME_LICENSE_DIR,
        )
    except WindowsRuntimeComponentError as exc:
        raise WindowsRuntimePackagingError(str(exc)) from exc
    try:
        packaged_proof = load_windows_build_proof(
            package_root / WINDOWS_BUILD_PROOF_FILENAME,
            helper_path=package_root / WINDOWS_HELPER_EXE_NAME,
        )
    except WindowsBuildProofError as exc:
        raise WindowsRuntimePackagingError(str(exc)) from exc
    if packaged_proof != proof:
        raise WindowsRuntimePackagingError("Windows 构建证明在打包过程中发生变化。")
    identity_path = _write_identity(
        package_root=package_root,
        nexus_web_ui_version=proof.framework_version,
        built_from_commit=proof.source_identity,
        built_at_utc=proof.built_at_utc,
    )
    loaded_identity = load_windows_runtime_identity(identity_path)
    validate_windows_runtime_package_deep(package_root, loaded_identity)
    dependency_report = check_helper_dependencies(package_root) if check_dependencies else None
    return _WindowsRuntimeStageResult(
        copied_file_count=copied_file_count,
        dependency_report=dependency_report,
    )


def sync_windows_runtime_metadata(
    *,
    helper_dir: Path = _DEFAULT_HELPER_DIR,
    cef_root: Path = _DEFAULT_CEF_ROOT,
    build_proof_path: Path | None = None,
    check_dependencies: bool = True,
) -> WindowsRuntimeMetadataSyncResult:
    """Sync runtime identity and license files into a local Windows helper install."""

    _release_version_text()
    helper_dir = helper_dir.expanduser().resolve()
    cef_root = cef_root.expanduser().resolve()
    proof_path = (
        helper_dir / WINDOWS_BUILD_PROOF_FILENAME
        if build_proof_path is None
        else build_proof_path.expanduser().resolve()
    )
    if not (helper_dir / WINDOWS_HELPER_EXE_NAME).is_file():
        raise WindowsRuntimePackagingError(f"未找到 Windows helper：{helper_dir / WINDOWS_HELPER_EXE_NAME}")
    with tempfile.TemporaryDirectory(prefix=RUNTIME_TEMP_DIR_PREFIX) as temp_dir:
        package_root = Path(temp_dir) / WINDOWS_HELPER_DIR_NAME
        package_root.mkdir(parents=True)
        staged = _stage_windows_runtime_package(
            helper_dir=helper_dir,
            cef_root=cef_root,
            package_root=package_root,
            build_proof_path=proof_path,
            check_dependencies=check_dependencies,
        )
        _sync_runtime_metadata_to_helper_dir(helper_dir, package_root)

    identity_path = helper_dir / WINDOWS_RUNTIME_IDENTITY_FILENAME
    loaded_identity = load_windows_runtime_identity(identity_path)
    validate_windows_runtime_package_deep(helper_dir, loaded_identity)
    return WindowsRuntimeMetadataSyncResult(
        identity_path=identity_path,
        copied_file_count=staged.copied_file_count,
        dependency_report=staged.dependency_report,
    )


def build_windows_runtime_package(
    *,
    helper_dir: Path = _DEFAULT_HELPER_DIR,
    cef_root: Path = _DEFAULT_CEF_ROOT,
    output_dir: Path | None = None,
    output_path: Path | None = None,
    build_proof_path: Path | None = None,
    check_dependencies: bool = True,
    update_helper_dir: bool = True,
) -> WindowsRuntimePackageResult:
    """Build the public Windows Nexus UI Web runtime ZIP."""

    _release_version_text()
    helper_dir = helper_dir.expanduser().resolve()
    cef_root = cef_root.expanduser().resolve()
    proof_path = (
        helper_dir / WINDOWS_BUILD_PROOF_FILENAME
        if build_proof_path is None
        else build_proof_path.expanduser().resolve()
    )
    if output_path is not None and output_dir is not None:
        raise WindowsRuntimePackagingError("--output 和 --output-dir 只能二选一。")
    if not (helper_dir / WINDOWS_HELPER_EXE_NAME).is_file():
        raise WindowsRuntimePackagingError(f"未找到 Windows helper：{helper_dir / WINDOWS_HELPER_EXE_NAME}")
    try:
        proof = load_windows_build_proof(proof_path, helper_path=helper_dir / WINDOWS_HELPER_EXE_NAME)
    except WindowsBuildProofError as exc:
        raise WindowsRuntimePackagingError(str(exc)) from exc
    target_output_dir = _desktop_dir() if output_dir is None else output_dir.expanduser()
    zip_path = (
        output_path.expanduser()
        if output_path is not None
        else target_output_dir
        / _default_zip_name(
            built_at_utc=proof.built_at_utc,
            build_id=proof.build_id,
        )
    )
    if zip_path.exists():
        raise WindowsRuntimePackagingError(f"输出 ZIP 已存在：{zip_path}")
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=RUNTIME_TEMP_DIR_PREFIX) as temp_dir:
        package_root = Path(temp_dir) / WINDOWS_HELPER_DIR_NAME
        package_root.mkdir(parents=True)
        staged = _stage_windows_runtime_package(
            helper_dir=helper_dir,
            cef_root=cef_root,
            package_root=package_root,
            build_proof_path=proof_path,
            check_dependencies=check_dependencies,
        )
        # Create destination-volume ZIP staging only after copying the source.
        with tempfile.TemporaryDirectory(prefix=RUNTIME_TEMP_DIR_PREFIX, dir=zip_path.parent) as zip_dir:
            temp_zip = Path(zip_dir) / zip_path.name
            _write_zip(package_root, temp_zip)
            validate_windows_runtime_zip(
                temp_zip,
                source_identity=load_windows_runtime_identity(package_root / WINDOWS_RUNTIME_IDENTITY_FILENAME),
                cef_root=cef_root,
            )
            zip_sha256 = sha256_file(temp_zip)
            if zip_path.exists():
                raise WindowsRuntimePackagingError(f"输出 ZIP 已存在：{zip_path}")
            if update_helper_dir:
                _sync_runtime_metadata_to_helper_dir(helper_dir, package_root)
            # Windows rename also refuses a destination created after the check.
            try:
                os.rename(temp_zip, zip_path)
            except FileExistsError as exc:
                raise WindowsRuntimePackagingError(f"输出 ZIP 已存在：{zip_path}") from exc

    return WindowsRuntimePackageResult(
        zip_path=zip_path,
        zip_sha256=zip_sha256,
        build_id=proof.build_id,
        identity_path=helper_dir / WINDOWS_RUNTIME_IDENTITY_FILENAME if update_helper_dir else None,
        copied_file_count=staged.copied_file_count,
        dependency_report=staged.dependency_report,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helper-dir", default=str(_DEFAULT_HELPER_DIR), help="Built helper package directory.")
    parser.add_argument("--cef-root", default=str(_DEFAULT_CEF_ROOT), help="Unpacked CEF binary root.")
    parser.add_argument("--output-dir", default=None, help="Directory for the generated ZIP. Defaults to Desktop.")
    parser.add_argument("--output", default=None, help="Exact ZIP path to create.")
    parser.add_argument(
        "--build-proof",
        default=None,
        help=f"Build proof created by the formal Windows build transaction. Defaults to helper-dir/{WINDOWS_BUILD_PROOF_FILENAME}.",
    )
    parser.add_argument(
        "--skip-dependency-check",
        action="store_true",
        help="Skip PE dependency inspection. Use only in unit tests or when another release check covers it.",
    )
    parser.add_argument(
        "--no-update-helper-dir",
        action="store_true",
        help="Do not copy generated licenses and identity card back into the helper directory.",
    )
    parser.add_argument(
        "--metadata-only",
        action="store_true",
        help="Only sync licenses and identity card into the helper directory; do not write a ZIP.",
    )
    args = parser.parse_args(argv)
    try:
        if args.metadata_only:
            if args.output is not None or args.output_dir is not None or args.no_update_helper_dir:
                raise WindowsRuntimePackagingError("--metadata-only 不能同时使用输出 ZIP 或 --no-update-helper-dir。")
            sync_result = sync_windows_runtime_metadata(
                helper_dir=Path(args.helper_dir),
                cef_root=Path(args.cef_root),
                build_proof_path=None if args.build_proof is None else Path(args.build_proof),
                check_dependencies=not args.skip_dependency_check,
            )
            _write_stdout(f"已同步 Windows Nexus UI Web 运行时元数据：{sync_result.identity_path}")
            if sync_result.dependency_report is not None:
                _write_stdout("helper 直接 DLL 依赖已检查。")
            return 0
        result = build_windows_runtime_package(
            helper_dir=Path(args.helper_dir),
            cef_root=Path(args.cef_root),
            output_dir=None if args.output_dir is None else Path(args.output_dir),
            output_path=None if args.output is None else Path(args.output),
            build_proof_path=None if args.build_proof is None else Path(args.build_proof),
            check_dependencies=not args.skip_dependency_check,
            update_helper_dir=not args.no_update_helper_dir,
        )
    except WindowsRuntimePackagingError as exc:
        _write_stderr(str(exc))
        return 1
    except OSError as exc:
        _write_stderr(f"文件系统操作失败：{exc}")
        return 1
    _write_stdout(f"已生成 Windows Nexus UI Web 运行包：{result.zip_path}")
    _write_stdout(f"Windows 运行包 SHA-256：{result.zip_sha256}")
    _write_stdout(f"Windows 构建 ID：{result.build_id}")
    if result.identity_path is None:
        _write_stdout(f"身份卡：已写入 ZIP 内的 {'/'.join(_RUNTIME_ZIP_PREFIX)}/{WINDOWS_RUNTIME_IDENTITY_FILENAME}")
    else:
        _write_stdout(f"身份卡：{result.identity_path}")
    if result.dependency_report is not None:
        _write_stdout("helper 直接 DLL 依赖已检查。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DependencyReport",
    "WindowsRuntimeMetadataSyncResult",
    "WindowsRuntimePackageResult",
    "WindowsRuntimePackagingError",
    "build_windows_runtime_package",
    "check_helper_dependencies",
    "sync_windows_runtime_metadata",
    "validate_windows_runtime_zip",
]
