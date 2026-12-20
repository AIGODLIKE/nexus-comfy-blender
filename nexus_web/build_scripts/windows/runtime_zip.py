"""Windows runtime archive validation and distributable payload rules."""

from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path
from typing import Final

from nexus_web.build_scripts._shared.repo import REPO_ROOT
from nexus_web.build_scripts._shared.runtime_licenses import (
    PROJECT_NOTICE_FILENAME,
)
from nexus_web.build_scripts.windows.build_proof import validate_windows_build_proof_source
from nexus_web.build_scripts.windows.runtime_components import (
    WINDOWS_RUNTIME_LEGAL_FILENAMES,
    WindowsRuntimeComponentError,
    validate_windows_runtime_legal_sources,
)
from nexus_web.identity.runtime import RUNTIME_TEMP_DIR_PREFIX
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.public_runtime import PublicRuntimePackageLayout
from nexus_web.runtime.availability.package.windows import (
    WINDOWS_HELPER_DIR_NAME,
    WINDOWS_RUNTIME_IDENTITY_FILENAME,
    WINDOWS_RUNTIME_LICENSE_DIR,
    WINDOWS_RUNTIME_REQUIRED_ENTRIES,
    WindowsRuntimeIdentity,
    expected_windows_runtime_identity,
    load_windows_runtime_identity,
)
from nexus_web.runtime.availability.package.windows_build_proof import (
    WINDOWS_BUILD_PROOF_FILENAME,
    WindowsBuildProofError,
    validate_windows_runtime_build_proof,
)
from nexus_web.runtime_downloader.model import JobSource, RuntimeCompatibilityIdentity
from nexus_web.runtime_downloader.package import (
    PackageArtifactInput,
    PackageError,
    PackageHooks,
    prepare_runtime_package,
)


class WindowsRuntimePackagingError(RuntimeError):
    """Raised when the Windows runtime ZIP cannot be produced."""


_RUNTIME_ZIP_PREFIX: Final = (WINDOWS_HELPER_DIR_NAME,)
_WINDOWS_DISTRIBUTION_REQUIRED_ENTRIES: Final[tuple[str, ...]] = (
    *WINDOWS_RUNTIME_REQUIRED_ENTRIES,
    f"{WINDOWS_RUNTIME_LICENSE_DIR}/{PROJECT_NOTICE_FILENAME}",
)
_FORBIDDEN_DIR_NAMES: Final[frozenset[str]] = frozenset(
    {
        "blob_storage",
        "browser_state",
        "cache",
        "code cache",
        "crash_dumps",
        "crashpad",
        "cef_windows_x64",
        "debug",
        "downloads",
        "gpucache",
        "local storage",
        "logs",
        "nexus_web_ui_runtime_build",
        "profile",
        "session storage",
        "test",
        "tests",
    }
)
_FORBIDDEN_FILE_SUFFIXES: Final[tuple[str, ...]] = (
    ".dmp",
    ".exp",
    ".ilk",
    ".lib",
    ".log",
    ".obj",
    ".pdb",
    ".res",
    ".tmp",
)


def _is_forbidden_dir(dirname: str) -> bool:
    return dirname.lower() in _FORBIDDEN_DIR_NAMES


def _is_forbidden_file(filename: str) -> bool:
    lower_name = filename.lower()
    if lower_name == WINDOWS_RUNTIME_IDENTITY_FILENAME.lower():
        return True
    return lower_name.endswith(_FORBIDDEN_FILE_SUFFIXES)


def _has_forbidden_dir(relative_path: Path) -> bool:
    return any(_is_forbidden_dir(part) for part in relative_path.parts[:-1])


def _runtime_zip_members(zip_path: Path) -> tuple[zipfile.ZipInfo, ...]:
    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            return tuple(archive.infolist())
    except (OSError, zipfile.BadZipFile) as exc:
        raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 无法读取：{exc}") from exc


def _validate_runtime_zip_root(names: tuple[str, ...], prefix: str) -> None:
    if not names:
        raise WindowsRuntimePackagingError("Windows 运行包 ZIP 为空。")
    outside = tuple(name for name in names if not name.startswith(prefix))
    if outside:
        raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 根目录错误：{outside[0]}")
    nested = prefix + prefix
    if any(name.startswith(nested) for name in names):
        raise WindowsRuntimePackagingError("Windows 运行包 ZIP 出现套娃目录。")


def _validate_runtime_zip_required_entries(names: tuple[str, ...], prefix: str) -> None:
    required = tuple(
        prefix + Path(relative_path).as_posix() for relative_path in _WINDOWS_DISTRIBUTION_REQUIRED_ENTRIES
    )
    required += (
        prefix + WINDOWS_RUNTIME_IDENTITY_FILENAME,
        prefix + WINDOWS_BUILD_PROOF_FILENAME,
    )
    missing = tuple(
        name for name in required if name not in names and not any(entry.startswith(name + "/") for entry in names)
    )
    if missing:
        raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 缺少必要文件：{missing[0]}")


def _validate_runtime_zip_legal_files(members: tuple[zipfile.ZipInfo, ...], prefix: str) -> None:
    files = {member.filename: member for member in members if not member.is_dir()}
    for filename in WINDOWS_RUNTIME_LEGAL_FILENAMES:
        entry_name = f"{prefix}{WINDOWS_RUNTIME_LICENSE_DIR}/{filename}"
        entry = files.get(entry_name)
        if entry is None:
            raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 缺少法律文件：{entry_name}")
        if entry.file_size == 0:
            raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 法律文件为空：{entry_name}")


def _validate_runtime_zip_forbidden_payloads(names: tuple[str, ...], prefix: str) -> None:
    forbidden = tuple(
        name
        for name in names
        if Path(name).name != WINDOWS_RUNTIME_IDENTITY_FILENAME and _is_forbidden_file(Path(name).name)
    )
    if forbidden:
        raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 包含开发产物：{forbidden[0]}")
    forbidden_runtime_data = tuple(name for name in names if _has_forbidden_dir(Path(name.removeprefix(prefix))))
    if forbidden_runtime_data:
        raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 包含运行时数据目录：{forbidden_runtime_data[0]}")


def validate_windows_runtime_zip(
    zip_path: Path,
    *,
    source_identity: WindowsRuntimeIdentity | None = None,
    cef_root: Path | None = None,
) -> None:
    """Extract and deeply validate the ZIP using the runtime install pipeline."""

    prefix = Path(*_RUNTIME_ZIP_PREFIX).as_posix() + "/"
    members = _runtime_zip_members(zip_path)
    names = tuple(member.filename for member in members if not member.is_dir())
    _validate_runtime_zip_root(names, prefix)
    _validate_runtime_zip_required_entries(names, prefix)
    _validate_runtime_zip_legal_files(members, prefix)
    _validate_runtime_zip_forbidden_payloads(names, prefix)
    expected = expected_windows_runtime_identity()
    identity = RuntimeCompatibilityIdentity(
        platform="windows",
        arch="x64",
        cef_version=expected.cef_version,
        chromium_version=expected.chromium_version,
        web_protocol=expected.web_protocol,
        bridge_abi=expected.bridge_abi,
    )
    with tempfile.TemporaryDirectory(prefix=RUNTIME_TEMP_DIR_PREFIX) as temp_dir:
        root = Path(temp_dir)
        layout = PublicRuntimePackageLayout(
            platform_name="windows",
            arch="x64",
            platform_slug="windows-x64",
            channel="v1",
            root=root,
            versions_dir=root / "versions",
            staging_dir=root / "staging",
            current_pointer_path=root / "current.json",
            lock_path=root / "install.lock",
            package_leaf_name=WINDOWS_HELPER_DIR_NAME,
        )
        try:
            prepared = prepare_runtime_package(
                zip_path=zip_path,
                source=JobSource.LOCAL,
                layout=layout,
                job_id="0123456789abcdef",
                identity=identity,
                artifact=PackageArtifactInput(),
                hooks=PackageHooks(check_control=lambda _stage: None, report_stage=lambda _stage: None),
            )
        except PackageError as exc:
            raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 解压验证失败：{exc}") from exc
        extracted_root = prepared.staging_path / WINDOWS_HELPER_DIR_NAME
        extracted_identity = load_windows_runtime_identity(extracted_root / WINDOWS_RUNTIME_IDENTITY_FILENAME)
        try:
            validate_windows_build_proof_source(
                validate_windows_runtime_build_proof(extracted_root), repo_root=REPO_ROOT
            )
        except WindowsBuildProofError as exc:
            raise WindowsRuntimePackagingError(str(exc)) from exc
        try:
            validate_windows_runtime_legal_sources(
                extracted_root / WINDOWS_RUNTIME_LICENSE_DIR, repo_root=REPO_ROOT, cef_root=cef_root
            )
        except WindowsRuntimeComponentError as exc:
            raise WindowsRuntimePackagingError(f"Windows 运行包 ZIP 与所选来源不一致：{exc}") from exc
        if source_identity is not None and extracted_identity != source_identity:
            raise WindowsRuntimePackagingError("Windows 运行包 ZIP 身份在打包过程中发生变化。")
        if prepared.zip_sha256 != sha256_file(zip_path):
            raise WindowsRuntimePackagingError("Windows 运行包 ZIP 在验证过程中发生变化。")
