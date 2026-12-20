"""Public user-level runtime package pointer model."""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from ....contracts.availability import WebRuntimePackageStatus
from ....contracts.json import (
    JSONScalarObject,
    JSONValue,
    expect_int,
    expect_optional_int,
    expect_str,
    is_object_mapping,
)
from ....identity.paths import user_web_runtime_root
from ....identity.runtime import MACOS_RUNTIME_APP_NAME, PACKAGE_ID_PREFIX, PRODUCT_NAME, WINDOWS_RUNTIME_DIR_NAME
from ....native.platforms import NativeBridgePlatform
from .file_operations import filesystem_path, write_bytes_atomic

PUBLIC_RUNTIME_PACKAGE_SCHEMA_VERSION: Final = 1
PUBLIC_RUNTIME_PACKAGE_CHANNEL: Final = "v1"
PUBLIC_RUNTIME_PACKAGE_PROVIDER: Final = "public"
CURRENT_POINTER_FILENAME: Final = "current.json"
READY_SENTINEL_FILENAME: Final = "ready.json"
INSTALL_LOCK_FILENAME: Final = "install.lock"
INSTALL_PENDING_FILENAME: Final = "install_pending.json"
IGNORABLE_VERSION_METADATA_FILES: Final = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
_MAX_DIRECTORY_ID_LENGTH: Final = 128
_SAFE_DIRECTORY_ID_RE: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?")
_UNSAFE_TOKEN_RE: Final = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_REPARSE_POINT_ATTRIBUTE: Final = 0x400


class RuntimePackagePointerError(ValueError):
    """Raised when a public runtime package pointer cannot be trusted."""


@dataclass(frozen=True, slots=True)
class PublicRuntimePackageLayout:
    """Filesystem layout for one supported public runtime package channel."""

    platform_name: str
    arch: str
    platform_slug: str
    channel: str
    root: Path
    versions_dir: Path
    staging_dir: Path
    current_pointer_path: Path
    lock_path: Path
    package_leaf_name: str

    def version_dir(self, package_id: str) -> Path:
        """Return the immutable version directory for one package id."""

        return self.versions_dir / validate_runtime_package_id(package_id)

    def package_root(self, package_id: str) -> Path:
        """Return the runtime package root inside one version directory."""

        return self.version_dir(package_id) / self.package_leaf_name

    def ready_path(self, package_id: str) -> Path:
        """Return the ready sentinel path for one version directory."""

        return self.version_dir(package_id) / READY_SENTINEL_FILENAME

    def staging_path(self, install_id: str) -> Path:
        """Return the staging path for one in-progress install."""

        return self.staging_dir / validate_runtime_install_id(install_id)

    @property
    def install_pending_path(self) -> Path:
        """Return the install-transaction recovery marker path."""

        return self.root / INSTALL_PENDING_FILENAME


@dataclass(frozen=True, slots=True)
class RuntimePackagePointer:
    """Trusted current-pointer payload."""

    schema_version: int
    package_id: str
    written_at_unix_ms: int | None


@dataclass(frozen=True, slots=True)
class RuntimePackagePointerResolution:
    """Public runtime pointer resolution result."""

    status: WebRuntimePackageStatus
    provider: str
    message: str
    layout: PublicRuntimePackageLayout
    package_id: str | None = None
    version_dir: Path | None = None
    package_root: Path | None = None
    ready_path: Path | None = None


def runtime_package_layout_for_platform(layout: NativeBridgePlatform) -> PublicRuntimePackageLayout | None:
    """Return the public runtime package layout for a supported platform."""

    platform_slug = _platform_slug(layout)
    if platform_slug is None:
        return None
    root = (
        filesystem_path(user_web_runtime_root())
        / "runtime"
        / "packages"
        / platform_slug
        / PUBLIC_RUNTIME_PACKAGE_CHANNEL
    )
    return PublicRuntimePackageLayout(
        platform_name=layout.platform_name,
        arch=layout.arch,
        platform_slug=platform_slug,
        channel=PUBLIC_RUNTIME_PACKAGE_CHANNEL,
        root=root,
        versions_dir=root / "versions",
        staging_dir=root / "staging",
        current_pointer_path=root / CURRENT_POINTER_FILENAME,
        lock_path=root / INSTALL_LOCK_FILENAME,
        package_leaf_name=_package_leaf_name(layout),
    )


def generate_runtime_package_id(
    layout: PublicRuntimePackageLayout,
    *,
    runtime_version: str,
    now: datetime | None = None,
    entropy: str | None = None,
) -> str:
    """Return a unique safe package id for one runtime install."""

    timestamp = _utc_timestamp(now)
    random_token = entropy if entropy is not None else secrets.token_hex(4)
    package_id = "-".join(
        (
            PACKAGE_ID_PREFIX.rstrip("-"),
            layout.platform_name,
            layout.arch,
            _safe_token(runtime_version, label="runtime_version"),
            timestamp,
            _safe_token(random_token, label="entropy"),
        )
    )
    return validate_runtime_package_id(package_id)


def generate_runtime_install_id(
    layout: PublicRuntimePackageLayout,
    *,
    now: datetime | None = None,
    entropy: str | None = None,
) -> str:
    """Return a unique safe staging install id."""

    timestamp = _utc_timestamp(now)
    random_token = entropy if entropy is not None else secrets.token_hex(4)
    install_id = "-".join(
        (
            "install",
            layout.platform_name,
            layout.arch,
            timestamp,
            _safe_token(random_token, label="entropy"),
        )
    )
    return validate_runtime_install_id(install_id)


def validate_runtime_package_id(package_id: str) -> str:
    """Validate a runtime package directory id."""

    return _validate_runtime_directory_id(package_id, label="package_id")


def validate_runtime_install_id(install_id: str) -> str:
    """Validate a staging install directory id."""

    return _validate_runtime_directory_id(install_id, label="install_id")


def current_pointer_payload(package_id: str, *, written_at_unix_ms: int | None = None) -> JSONScalarObject:
    """Return the minimal current-pointer JSON payload."""

    return {
        "package_id": validate_runtime_package_id(package_id),
        "schema_version": PUBLIC_RUNTIME_PACKAGE_SCHEMA_VERSION,
        "written_at_unix_ms": _written_at_unix_ms(written_at_unix_ms),
    }


def ready_sentinel_payload(package_id: str, *, written_at_unix_ms: int | None = None) -> JSONScalarObject:
    """Return the ready sentinel JSON payload."""

    return {
        "package_id": validate_runtime_package_id(package_id),
        "schema_version": PUBLIC_RUNTIME_PACKAGE_SCHEMA_VERSION,
        "written_at_unix_ms": _written_at_unix_ms(written_at_unix_ms),
    }


def atomic_write_json(path: Path, payload: Mapping[str, JSONValue]) -> None:
    """Atomically write a small JSON object with file and directory fsync."""

    write_bytes_atomic(path, _validated_json_text(payload).encode("utf-8"), durable=True)


def read_current_pointer(layout: PublicRuntimePackageLayout) -> RuntimePackagePointer:
    """Read and validate the current pointer payload."""

    return read_runtime_pointer_file(layout.current_pointer_path)


def read_runtime_pointer_file(path: Path) -> RuntimePackagePointer:
    """Read a live or saved runtime pointer using the same format checks."""

    if not path.is_file():
        path.lstat()  # Preserve FileNotFoundError only for an absent entry.
        raise RuntimePackagePointerError("current.json 不是普通文件。")
    return parse_runtime_pointer_bytes(path.read_bytes())


def parse_runtime_pointer_bytes(data: bytes) -> RuntimePackagePointer:
    """Parse a live pointer or the exact bytes journaled before repair."""
    payload = _pointer_json_object(data)
    schema_version = expect_int(payload, "schema_version", error=_pointer_field_error)
    if schema_version != PUBLIC_RUNTIME_PACKAGE_SCHEMA_VERSION:
        raise RuntimePackagePointerError("current.json schema_version 不受支持。")
    package_id = expect_str(payload, "package_id", error=_pointer_field_error)
    try:
        validate_runtime_package_id(package_id)
    except ValueError as exc:
        raise RuntimePackagePointerError(str(exc)) from exc
    written_at = expect_optional_int(payload, "written_at_unix_ms", error=_pointer_field_error)
    return RuntimePackagePointer(
        schema_version=schema_version,
        package_id=package_id,
        written_at_unix_ms=written_at,
    )


def write_ready_sentinel(
    layout: PublicRuntimePackageLayout,
    package_id: str,
    *,
    written_at_unix_ms: int | None = None,
) -> None:
    """Atomically write the ready sentinel after the runtime package root exists."""

    validate_runtime_install_tree_path(layout.version_dir(package_id), root=layout.root)
    package_root = layout.package_root(package_id)
    if not package_root.is_dir():
        raise FileNotFoundError(f"{PRODUCT_NAME} 公共运行包目录不存在：{package_root}")
    atomic_write_json(
        layout.ready_path(package_id), ready_sentinel_payload(package_id, written_at_unix_ms=written_at_unix_ms)
    )


def write_current_pointer(
    layout: PublicRuntimePackageLayout,
    package_id: str,
    *,
    written_at_unix_ms: int | None = None,
) -> None:
    """Atomically point the public runtime channel at a ready version."""

    validate_runtime_install_tree_path(layout.version_dir(package_id), root=layout.root)
    package_root = layout.package_root(package_id)
    if not package_root.is_dir():
        raise FileNotFoundError(f"{PRODUCT_NAME} 公共运行包目录不存在：{package_root}")
    ready_path = layout.ready_path(package_id)
    if not ready_path.is_file():
        raise FileNotFoundError(f"{PRODUCT_NAME} 公共运行包缺少 ready 哨兵：{ready_path}")
    atomic_write_json(
        layout.current_pointer_path,
        current_pointer_payload(package_id, written_at_unix_ms=written_at_unix_ms),
    )


def resolve_current_runtime_package(layout: PublicRuntimePackageLayout) -> RuntimePackagePointerResolution:
    """Resolve current.json without falling back to legacy candidates.

    The probe stays hash-free: besides the pointer, target tree and ready
    sentinel, it also rejects an unfinished install transaction marker and any
    versions directory that is not exactly the current package.
    """

    try:
        layout.install_pending_path.lstat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        return _corrupt_pointer_resolution(layout, f"公共运行包安装事务标记无法检查：{exc}")
    else:
        return _corrupt_pointer_resolution(layout, "公共运行包安装尚未收尾，等待安装事务恢复。")
    try:
        pointer = read_current_pointer(layout)
    except FileNotFoundError:
        return _pointer_resolution(layout, WebRuntimePackageStatus.MISSING, "未找到公共运行包指针。")
    except (RuntimePackagePointerError, OSError) as exc:
        return _corrupt_pointer_resolution(layout, f"公共运行包安装状态损坏，current.json 无法读取：{exc}")

    version_dir = layout.version_dir(pointer.package_id)
    package_root = layout.package_root(pointer.package_id)
    ready_path = layout.ready_path(pointer.package_id)
    try:
        validate_runtime_install_tree_path(version_dir, root=layout.root)
    except ValueError as exc:
        return _corrupt_pointer_resolution(
            layout, f"公共运行包安装状态损坏，运行包路径不安全：{exc}", pointer.package_id
        )
    if not version_dir.is_dir():
        return _corrupt_pointer_resolution(
            layout, f"公共运行包安装状态损坏，current.json 指向的目录不存在：{version_dir}", pointer.package_id
        )
    if not package_root.is_dir():
        return _corrupt_pointer_resolution(
            layout, f"公共运行包安装状态损坏，运行包根目录不存在：{package_root}", pointer.package_id
        )
    if not ready_path.is_file():
        return _corrupt_pointer_resolution(
            layout, f"公共运行包安装状态损坏，缺少 ready 哨兵：{ready_path}", pointer.package_id
        )
    single_version_error = _single_runtime_version_error(layout, pointer.package_id)
    if single_version_error is not None:
        return _corrupt_pointer_resolution(layout, single_version_error, pointer.package_id)
    return RuntimePackagePointerResolution(
        status=WebRuntimePackageStatus.AVAILABLE,
        provider=PUBLIC_RUNTIME_PACKAGE_PROVIDER,
        message=f"{PRODUCT_NAME} 公共运行包指针已准备就绪。",
        layout=layout,
        package_id=pointer.package_id,
        version_dir=version_dir,
        package_root=package_root,
        ready_path=ready_path,
    )


def _single_runtime_version_error(layout: PublicRuntimePackageLayout, active_package_id: str) -> str | None:
    """Return why the versions directory is not exactly the current package."""

    if layout.versions_dir.is_symlink() or not layout.versions_dir.is_dir():
        return f"公共运行包安装状态损坏，versions 目录缺失或不安全：{layout.versions_dir}"
    for entry in sorted(layout.versions_dir.iterdir(), key=lambda path: path.name):
        if entry.name == active_package_id:
            continue
        if entry.name in IGNORABLE_VERSION_METADATA_FILES and not entry.is_symlink() and entry.is_file():
            continue
        return f"公共运行包安装状态损坏，versions 存在非当前版本或未知条目：{entry.name}"
    return None


def validate_runtime_install_tree_path(path: Path, *, root: Path) -> Path:
    """Reject install paths outside the public root or through unsafe links."""

    root = filesystem_path(root)
    path = filesystem_path(path)
    try:
        resolved_root = root.resolve(strict=False)
        resolved_path = path.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"{PRODUCT_NAME} 公共运行包路径无法解析：{path}") from exc
    if not resolved_path.is_relative_to(resolved_root):
        raise ValueError(f"{PRODUCT_NAME} 公共运行包路径逃逸：{path}")
    for existing_path in _existing_descendants(path, root=root):
        if existing_path.is_symlink() or _is_windows_reparse_point(existing_path):
            raise ValueError(f"{PRODUCT_NAME} 公共运行包路径包含不安全链接：{existing_path}")
    return path


def _platform_slug(layout: NativeBridgePlatform) -> str | None:
    if layout.platform_name == "macos" and layout.arch == "arm64":
        return "macos-arm64"
    if layout.platform_name == "windows" and layout.arch == "x64":
        return "windows-x64"
    return None


def _package_leaf_name(layout: NativeBridgePlatform) -> str:
    if layout.platform_name == "macos":
        return MACOS_RUNTIME_APP_NAME
    if layout.platform_name == "windows":
        return WINDOWS_RUNTIME_DIR_NAME
    raise ValueError(f"暂未实现 {layout.platform_name}/{layout.arch} 的公共运行包目录。")


def _safe_token(value: str, *, label: str) -> str:
    token = _UNSAFE_TOKEN_RE.sub("-", value.strip()).strip("._-")
    if not token:
        raise ValueError(f"{label} 不能生成安全目录名。")
    return token[:32]


def _utc_timestamp(now: datetime | None) -> str:
    timestamp_source = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return timestamp_source.strftime("%Y%m%dT%H%M%SZ")


def _written_at_unix_ms(value: int | None) -> int:
    if value is not None:
        return value
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _validate_runtime_directory_id(value: str, *, label: str) -> str:
    if len(value) > _MAX_DIRECTORY_ID_LENGTH or not _SAFE_DIRECTORY_ID_RE.fullmatch(value):
        raise ValueError(f"{PRODUCT_NAME} {label} 不是安全目录 ID：{value!r}")
    return value


def _validated_json_text(payload: Mapping[str, JSONValue]) -> str:
    text = json.dumps(dict(payload), ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    parsed: object = json.loads(text)
    if not is_object_mapping(parsed):
        raise ValueError("JSON payload must be an object.")
    return text


def _pointer_json_object(data: bytes) -> dict[str, object]:
    try:
        parsed: object = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise RuntimePackagePointerError(f"current.json 内容无效：{exc}") from exc
    if not is_object_mapping(parsed):
        raise RuntimePackagePointerError("current.json 必须是对象。")
    payload: dict[str, object] = {}
    for key, value in parsed.items():
        if not isinstance(key, str):
            raise RuntimePackagePointerError("current.json 字段名必须是字符串。")
        payload[key] = value
    return payload


def _pointer_field_error(field_name: str) -> RuntimePackagePointerError:
    return RuntimePackagePointerError(f"current.json 字段无效：{field_name}")


def _pointer_resolution(
    layout: PublicRuntimePackageLayout,
    status: WebRuntimePackageStatus,
    message: str,
    package_id: str | None = None,
) -> RuntimePackagePointerResolution:
    version_dir = layout.version_dir(package_id) if package_id is not None else None
    package_root = layout.package_root(package_id) if package_id is not None else None
    ready_path = layout.ready_path(package_id) if package_id is not None else None
    return RuntimePackagePointerResolution(
        status=status,
        provider=PUBLIC_RUNTIME_PACKAGE_PROVIDER,
        message=message,
        layout=layout,
        package_id=package_id,
        version_dir=version_dir,
        package_root=package_root,
        ready_path=ready_path,
    )


def _corrupt_pointer_resolution(
    layout: PublicRuntimePackageLayout,
    message: str,
    package_id: str | None = None,
) -> RuntimePackagePointerResolution:
    return _pointer_resolution(layout, WebRuntimePackageStatus.CORRUPT, message, package_id)


def _existing_descendants(path: Path, *, root: Path) -> tuple[Path, ...]:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return ()
    descendants: list[Path] = []
    current = root
    for part in relative.parts:
        current = current / part
        if current.exists() or current.is_symlink():
            descendants.append(current)
    return tuple(descendants)


def _is_windows_reparse_point(path: Path) -> bool:
    if os.name != "nt":
        return False
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    if not isinstance(attributes, int):
        return False
    return bool(attributes & _WINDOWS_REPARSE_POINT_ATTRIBUTE)


__all__ = [
    "CURRENT_POINTER_FILENAME",
    "IGNORABLE_VERSION_METADATA_FILES",
    "INSTALL_LOCK_FILENAME",
    "INSTALL_PENDING_FILENAME",
    "PUBLIC_RUNTIME_PACKAGE_CHANNEL",
    "PUBLIC_RUNTIME_PACKAGE_PROVIDER",
    "PUBLIC_RUNTIME_PACKAGE_SCHEMA_VERSION",
    "PublicRuntimePackageLayout",
    "READY_SENTINEL_FILENAME",
    "RuntimePackagePointer",
    "RuntimePackagePointerError",
    "RuntimePackagePointerResolution",
    "atomic_write_json",
    "current_pointer_payload",
    "generate_runtime_install_id",
    "generate_runtime_package_id",
    "read_current_pointer",
    "ready_sentinel_payload",
    "resolve_current_runtime_package",
    "runtime_package_layout_for_platform",
    "validate_runtime_install_id",
    "validate_runtime_install_tree_path",
    "validate_runtime_package_id",
    "write_current_pointer",
    "write_ready_sentinel",
]
