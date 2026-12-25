"""Public Web Runtime package discovery and readiness checks."""

from __future__ import annotations

import os
from pathlib import Path

from ....contracts.availability import WebRuntimePackageStatus
from ....identity.paths import ensure_runtime_data_root
from ....identity.runtime import PRODUCT_NAME
from ....native.platforms import NativeBridgePlatform
from .fsprobe import ensure_file_readable
from .macos import verify_macos_helper
from .metadata import CURRENT_WEB_PROTOCOL
from .origin import RuntimeOriginError, read_runtime_origin
from .public_runtime import (
    PublicRuntimePackageLayout,
    RuntimePackagePointerResolution,
    resolve_current_runtime_package,
    runtime_package_layout_for_platform,
)
from .result import RuntimePackageCheck, RuntimePackageIdentity, RuntimePackagePaths, missing_package, package_info
from .windows import (
    WINDOWS_HELPER_DIR_NAME,
    WINDOWS_HELPER_EXE_NAME,
    WindowsRuntimeIdentity,
    WindowsRuntimeIdentityError,
    load_windows_runtime_identity,
    runtime_identity_path,
    validate_windows_runtime_package,
)
from .windows_build_proof import (
    WINDOWS_BUILD_PROOF_FILENAME,
    WindowsBuildProof,
    WindowsBuildProofError,
    load_windows_build_proof,
)

# Map identity-card rejection codes to package statuses. Mirrors the macOS
# verify path: parse/structure failures read as CORRUPT, version drift as
# UPGRADE_REQUIRED, and wrong kind/platform as INCOMPATIBLE.
_WINDOWS_IDENTITY_STATUS_BY_CODE: dict[str, WebRuntimePackageStatus] = {
    "missing": WebRuntimePackageStatus.CORRUPT,
    "invalid": WebRuntimePackageStatus.CORRUPT,
    "corrupt": WebRuntimePackageStatus.CORRUPT,
    "upgrade_required": WebRuntimePackageStatus.UPGRADE_REQUIRED,
    "incompatible": WebRuntimePackageStatus.INCOMPATIBLE,
    "platform_mismatch": WebRuntimePackageStatus.INCOMPATIBLE,
}


def _windows_data_root(
    *,
    provider: str,
    paths: RuntimePackagePaths,
    layout: NativeBridgePlatform,
) -> tuple[Path | None, RuntimePackageCheck | None]:
    try:
        return ensure_runtime_data_root(), None
    except OSError as exc:
        message = f"{PRODUCT_NAME} 运行数据目录不可写：{exc}"
        return None, RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.RUNTIME_DATA_PATH_ERROR,
                provider=provider,
                message=message,
                paths=paths,
                identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
            ),
            blocker_message=message,
        )


def _verify_windows_helper(
    provider: str,
    candidate_path: Path,
    layout: NativeBridgePlatform,
    *,
    origin_summary: str,
    check_data_root: bool = True,
) -> RuntimePackageCheck:
    package_root = candidate_path.parent if candidate_path.name == WINDOWS_HELPER_EXE_NAME else candidate_path
    helper_executable = package_root / WINDOWS_HELPER_EXE_NAME
    package_paths = RuntimePackagePaths(
        package=package_root,
        helper=helper_executable,
        executable=helper_executable,
    )
    if os.path.normcase(package_root.name) != os.path.normcase(WINDOWS_HELPER_DIR_NAME):
        return missing_package(provider, f"未找到 {PRODUCT_NAME} 运行组件目录：{package_root}")
    if not package_root.is_dir():
        return missing_package(provider, f"未找到 {PRODUCT_NAME} 运行组件目录：{package_root}")

    data_root: Path | None = None
    if check_data_root:
        data_root, data_failure = _windows_data_root(provider=provider, paths=package_paths, layout=layout)
        if data_failure is not None:
            return data_failure

    try:
        ensure_file_readable(helper_executable)
    except OSError as exc:
        message = f"{PRODUCT_NAME} runtime 可执行文件无法读取：{exc}"
        return RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.CORRUPT,
                provider=provider,
                message=message,
                paths=package_paths,
                identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
            ),
            blocker_message=message,
        )

    verified = _load_windows_build_identity(
        package_root,
        provider=provider,
        paths=package_paths,
        layout=layout,
    )
    if isinstance(verified, RuntimePackageCheck):
        return verified
    identity, proof = verified

    source_summary = _short_source_identity(proof.source_identity)
    build_summary = (
        f"{PRODUCT_NAME} Windows runtime 已就绪：v{identity.nexus_web_ui_version} · "
        f"构建 {proof.build_id} · 源码 {source_summary} · {proof.built_at_utc}"
    )
    if origin_summary:
        build_summary = f"{build_summary} · {origin_summary}"

    return RuntimePackageCheck(
        info=package_info(
            status=WebRuntimePackageStatus.AVAILABLE,
            provider=provider,
            message=build_summary,
            paths=RuntimePackagePaths(
                package=package_root,
                helper=helper_executable,
                executable=helper_executable,
                data_root=data_root,
            ),
            identity=RuntimePackageIdentity(
                platform=layout.platform_name,
                arch=layout.arch,
                runtime_version=identity.nexus_web_ui_version,
                web_protocol=CURRENT_WEB_PROTOCOL,
                bridge_abi=layout.bridge_abi,
                build_kind="runtime",
            ),
        ),
        blocker_message="",
    )


def _load_windows_build_identity(
    package_root: Path,
    *,
    provider: str,
    paths: RuntimePackagePaths,
    layout: NativeBridgePlatform,
) -> tuple[WindowsRuntimeIdentity, WindowsBuildProof] | RuntimePackageCheck:
    """Read lightweight runtime/build identities without hashing payloads."""

    try:
        identity = load_windows_runtime_identity(runtime_identity_path(package_root))
        validate_windows_runtime_package(package_root, identity, verify_hashes=False)
    except WindowsRuntimeIdentityError as exc:
        status = _WINDOWS_IDENTITY_STATUS_BY_CODE.get(exc.code, WebRuntimePackageStatus.CORRUPT)
        message = f"{PRODUCT_NAME} Windows runtime 身份卡校验失败：{exc}"
        return RuntimePackageCheck(
            info=package_info(
                status=status,
                provider=provider,
                message=message,
                paths=paths,
                identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
            ),
            blocker_message=message,
        )
    try:
        proof = load_windows_build_proof(package_root / WINDOWS_BUILD_PROOF_FILENAME)
    except WindowsBuildProofError as exc:
        message = f"{PRODUCT_NAME} Windows runtime 构建证明校验失败：{exc}"
        return RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.CORRUPT,
                provider=provider,
                message=message,
                paths=paths,
                identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
            ),
            blocker_message=message,
        )
    if (
        proof.source_identity != identity.built_from_commit
        or proof.built_at_utc != identity.built_at_utc
        or proof.framework_version != identity.nexus_web_ui_version
        or proof.cef_input_identity.rpartition("+sha256:")[0] != identity.cef_version
    ):
        message = f"{PRODUCT_NAME} Windows runtime 构建证明与身份卡不一致。"
        return RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.CORRUPT,
                provider=provider,
                message=message,
                paths=paths,
                identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
            ),
            blocker_message=message,
        )
    return identity, proof


def check_runtime_package(
    web_root: Path,
    layout: NativeBridgePlatform,
    *,
    check_data_root: bool = True,
) -> RuntimePackageCheck:
    """Resolve and validate the public helper/runtime package for this platform."""

    del web_root
    public_layout = runtime_package_layout_for_platform(layout)
    if public_layout is None:
        message = f"暂未实现 {layout.platform_name}/{layout.arch} 的公共 {PRODUCT_NAME} runtime 包支持。"
        return RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.PLATFORM_MISMATCH,
                provider="public",
                message=message,
                identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
            ),
            blocker_message=message,
        )

    resolution = resolve_current_runtime_package(public_layout)
    if resolution.status != WebRuntimePackageStatus.AVAILABLE:
        return _public_pointer_failure(resolution, layout)
    if resolution.package_root is None:
        message = f"公共 {PRODUCT_NAME} 运行包安装状态损坏，current.json 未解析出运行包目录。"
        return RuntimePackageCheck(
            info=package_info(
                status=WebRuntimePackageStatus.CORRUPT,
                provider="public",
                message=message,
                identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
            ),
            blocker_message=message,
        )
    if layout.platform_name == "macos":
        return verify_macos_helper("public", resolution.package_root, layout, check_data_root=check_data_root)
    if layout.platform_name == "windows":
        return _verify_windows_helper(
            "public",
            resolution.package_root,
            layout,
            origin_summary=_windows_origin_summary(public_layout, resolution.package_id) if check_data_root else "",
            check_data_root=check_data_root,
        )

    message = f"暂未实现 {layout.platform_name}/{layout.arch} 的公共 {PRODUCT_NAME} runtime 包校验。"
    return RuntimePackageCheck(
        info=package_info(
            status=WebRuntimePackageStatus.PLATFORM_MISMATCH,
            provider="public",
            message=message,
            paths=RuntimePackagePaths(package=resolution.package_root),
            identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
        ),
        blocker_message=message,
    )


def _windows_origin_summary(public_layout: PublicRuntimePackageLayout, package_id: str | None) -> str:
    if package_id is None:
        return ""
    try:
        origin = read_runtime_origin(public_layout, package_id)
    except (OSError, ValueError, RuntimeOriginError):
        return f"活动包 {package_id} · 来源未知"
    parts = [f"活动包 {package_id}", f"来源 {origin.source.value}"]
    if origin.artifact_id is not None:
        parts.append(f"产物 {origin.artifact_id}")
    if origin.zip_sha256 is not None:
        parts.append(f"ZIP {origin.zip_sha256[:12]}")
    return " · ".join(parts)


def _short_source_identity(value: str) -> str:
    commit, marker, content = value.partition("+sha256:")
    if marker:
        return f"{commit[:12]}+{content[:12]}"
    return value[:24]


def _public_pointer_failure(
    resolution: RuntimePackagePointerResolution,
    layout: NativeBridgePlatform,
) -> RuntimePackageCheck:
    if resolution.status == WebRuntimePackageStatus.MISSING:
        message = f"未找到公共 {PRODUCT_NAME} 运行组件，请通过下载卡片下载安装，或选择匹配的本地 ZIP 离线安装。"
    else:
        message = resolution.message
    return RuntimePackageCheck(
        info=package_info(
            status=resolution.status,
            provider=resolution.provider,
            message=message,
            paths=RuntimePackagePaths(package=resolution.package_root),
            identity=RuntimePackageIdentity(platform=layout.platform_name, arch=layout.arch),
        ),
        blocker_message=message,
    )


__all__ = [
    "RuntimePackageCheck",
    "check_runtime_package",
]
