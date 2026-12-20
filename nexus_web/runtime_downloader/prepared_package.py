"""Persistence and contextual revalidation for prepared runtime packages."""

from __future__ import annotations

import errno
import json
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, cast

from ..identity.runtime import (
    MACOS_RUNTIME_APP_NAME,
    PACKAGE_ID_PREFIX,
    WINDOWS_RUNTIME_DIR_NAME,
)
from ..runtime.availability.package.file_operations import filesystem_path
from ..runtime.availability.package.install import (
    generate_runtime_package_id,
    native_layout_for_public_runtime,
    validate_staged_public_runtime_package,
)
from ..runtime.availability.package.macos_identity import (
    MacOSRuntimeIdentityError,
    load_macos_runtime_identity,
    macos_runtime_identity_path,
)
from ..runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    validate_runtime_install_tree_path,
    validate_runtime_package_id,
)
from ..runtime.availability.package.windows import (
    WindowsRuntimeIdentityError,
    load_windows_runtime_identity,
    runtime_identity_path,
)
from .model import ErrorCode, JobSource, RuntimeCompatibilityIdentity, WorkStage, write_json_text_atomic
from .transfer import TransferError, strict_pairs
from .update_model import (
    HostRequirement,
    accepts_artifact,
    compatibility_identity,
    identity_payload,
    parse_identity,
    validate_identity,
)

_PREPARED_SCHEMA_VERSION: Final = 3
_PREPARED_V2_KEYS: Final = frozenset(
    {
        "schema_version",
        "package_id",
        "staging_path",
        "identity",
        "source_version",
        "nexus_web_ui_version",
        "unpacked_size_bytes",
        "zip_sha256",
        "source",
        "artifact_id",
        "artifact_url",
        "manifest_source_key",
    }
)
_PREPARED_KEYS: Final = _PREPARED_V2_KEYS | {"runtime_revision"}


class PackageError(RuntimeError):
    """A classified package preparation failure carrying a user-actionable code."""

    def __init__(self, code: ErrorCode, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason


@dataclass(frozen=True, slots=True)
class PackageHooks:
    """Control and stage-reporting ports supplied by the worker."""

    check_control: Callable[[WorkStage], None]
    report_stage: Callable[[WorkStage], None]


@dataclass(frozen=True, slots=True)
class ZipPackageInspection:
    """Fully planned ZIP content, validated before any member is created."""

    members: tuple[zipfile.ZipInfo, ...]
    symlinks: tuple[tuple[zipfile.ZipInfo, str], ...]
    declared_unpacked_bytes: int
    identity: RuntimeCompatibilityIdentity
    nexus_web_ui_version: str
    source_version: str


@dataclass(frozen=True, slots=True)
class PreparedRuntimePackage:
    """Verified prepared staging tree plus its stable publication identity."""

    package_id: str
    staging_path: Path
    identity: RuntimeCompatibilityIdentity
    source_version: str
    nexus_web_ui_version: str
    unpacked_size_bytes: int
    zip_sha256: str
    source: JobSource
    artifact_id: str | None
    artifact_url: str | None
    manifest_source_key: str | None
    runtime_revision: int | None


@dataclass(frozen=True, slots=True)
class ExtractedArtifactFacts:
    """Source and ZIP facts attached to a freshly extracted package."""

    zip_sha256: str
    source: JobSource
    artifact_id: str | None
    artifact_url: str | None
    manifest_source_key: str | None
    runtime_revision: int | None


def write_prepared_package(path: Path, prepared: PreparedRuntimePackage) -> None:
    """Atomically persist prepared.json with full durability."""

    _validate_prepared_fields(prepared)
    payload: dict[str, object] = {
        "schema_version": _PREPARED_SCHEMA_VERSION,
        "package_id": prepared.package_id,
        "staging_path": str(prepared.staging_path),
        "identity": identity_payload(prepared.identity),
        "source_version": prepared.source_version,
        "nexus_web_ui_version": prepared.nexus_web_ui_version,
        "unpacked_size_bytes": prepared.unpacked_size_bytes,
        "zip_sha256": prepared.zip_sha256,
        "source": prepared.source.value,
        "artifact_id": prepared.artifact_id,
        "artifact_url": prepared.artifact_url,
        "manifest_source_key": prepared.manifest_source_key,
        "runtime_revision": prepared.runtime_revision,
    }
    try:
        write_json_text_atomic(
            path,
            json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            durable=True,
        )
    except OSError as exc:
        raise filesystem_package_error(exc, operation="persist prepared.json") from exc


def read_prepared_package(path: Path) -> PreparedRuntimePackage:
    """Read and strictly validate prepared.json."""

    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=strict_pairs)
    except (OSError, json.JSONDecodeError) as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json cannot be read: {exc}") from exc
    except TransferError as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json has duplicate keys: {exc}") from exc
    if not isinstance(raw, dict):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json must be an object")
    payload: dict[str, object] = cast("dict[str, object]", raw)
    schema_version = _validate_prepared_payload_shape(payload)
    zip_sha256_raw = payload.get("zip_sha256")
    zip_sha256 = zip_sha256_raw.lower() if isinstance(zip_sha256_raw, str) else ""
    try:
        source = JobSource(_expect_str(payload, "source"))
    except ValueError as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json source is invalid") from exc
    prepared = PreparedRuntimePackage(
        package_id=_validated_package_id(_expect_str(payload, "package_id")),
        staging_path=Path(_expect_str(payload, "staging_path")),
        identity=parse_identity(payload.get("identity"), error=_prepared_field_error),
        source_version=_expect_str(payload, "source_version"),
        nexus_web_ui_version=_expect_str(payload, "nexus_web_ui_version"),
        unpacked_size_bytes=_expect_int(payload, "unpacked_size_bytes"),
        zip_sha256=zip_sha256,
        source=source,
        artifact_id=_expect_optional_str(payload, "artifact_id"),
        artifact_url=_expect_optional_str(payload, "artifact_url"),
        manifest_source_key=_expect_optional_str(payload, "manifest_source_key"),
        runtime_revision=_prepared_runtime_revision(payload, schema_version=schema_version, source=source),
    )
    _validate_prepared_fields(prepared)
    return replace(prepared, staging_path=filesystem_path(prepared.staging_path))


def validate_prepared_runtime_package(
    prepared: PreparedRuntimePackage,
    *,
    source: JobSource,
    layout: PublicRuntimePackageLayout,
    job_id: str,
    identity: HostRequirement,
    hooks: PackageHooks,
) -> PreparedRuntimePackage:
    """Revalidate one persisted prepared tree before a resumed install."""

    _validate_prepared_context(prepared, source=source, layout=layout, job_id=job_id, identity=identity)
    tree_identity, nexus_web_ui_version, source_version = _revalidate_prepared_tree(prepared, layout, hooks)
    if tree_identity != prepared.identity:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared runtime identity no longer matches prepared.json")
    if nexus_web_ui_version != prepared.nexus_web_ui_version or source_version != prepared.source_version:
        raise PackageError(
            ErrorCode.INVALID_PACKAGE, "prepared runtime source identity no longer matches prepared.json"
        )
    return prepared


def validate_extracted_runtime_package(
    *,
    staging_path: Path,
    layout: PublicRuntimePackageLayout,
    inspection: ZipPackageInspection,
    artifact: ExtractedArtifactFacts,
    hooks: PackageHooks,
) -> PreparedRuntimePackage:
    """Deep-validate a newly extracted tree and build its prepared record."""

    try:
        package_root = staging_path / top_root_for_platform(layout.platform_name)
        _assert_prepared_tree_valid(package_root, layout, hooks)
        package_id = generate_runtime_package_id(layout, runtime_version=inspection.source_version)
    except ValueError as exc:
        raise PackageError(
            ErrorCode.INVALID_PACKAGE, f"runtime source version cannot form a package id: {exc}"
        ) from exc
    except OSError as exc:
        raise filesystem_package_error(exc, operation="validate the extracted runtime package") from exc
    prepared = PreparedRuntimePackage(
        package_id=package_id,
        staging_path=staging_path,
        identity=inspection.identity,
        source_version=inspection.source_version,
        nexus_web_ui_version=inspection.nexus_web_ui_version,
        unpacked_size_bytes=inspection.declared_unpacked_bytes,
        zip_sha256=artifact.zip_sha256,
        source=artifact.source,
        artifact_id=artifact.artifact_id,
        artifact_url=artifact.artifact_url,
        manifest_source_key=artifact.manifest_source_key,
        runtime_revision=artifact.runtime_revision,
    )
    _validate_prepared_fields(prepared)
    return prepared


def _validate_prepared_payload_shape(payload: Mapping[str, object]) -> int:
    raw_schema_version = payload.get("schema_version")
    if not isinstance(raw_schema_version, int) or isinstance(raw_schema_version, bool):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json schema_version is not supported")
    schema_version = raw_schema_version
    expected_keys = _PREPARED_V2_KEYS if schema_version == 2 else _PREPARED_KEYS
    unknown = tuple(key for key in payload if key not in expected_keys)
    if unknown:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json carries unknown fields: {unknown!r}")
    if schema_version not in {2, _PREPARED_SCHEMA_VERSION} or frozenset(payload) != expected_keys:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json schema_version is not supported")
    zip_sha256 = payload.get("zip_sha256")
    if not isinstance(zip_sha256, str):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json zip_sha256 must be a string")
    return schema_version


def _validate_prepared_context(
    prepared: PreparedRuntimePackage,
    *,
    source: JobSource,
    layout: PublicRuntimePackageLayout,
    job_id: str,
    identity: HostRequirement,
) -> None:
    _validate_prepared_fields(prepared)
    if filesystem_path(prepared.staging_path) != filesystem_path(layout.staging_path(job_id)):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json staging_path does not belong to this job")
    expected_prefix = f"{PACKAGE_ID_PREFIX}{layout.platform_name}-{layout.arch}-"
    if not prepared.package_id.startswith(expected_prefix):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json package_id does not match this platform")
    if not accepts_artifact(identity, prepared.identity):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json identity does not match this job")
    if prepared.source is not source:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json source does not match this job source")


def _revalidate_prepared_tree(
    prepared: PreparedRuntimePackage,
    layout: PublicRuntimePackageLayout,
    hooks: PackageHooks,
) -> tuple[RuntimeCompatibilityIdentity, str, str]:
    try:
        validate_runtime_install_tree_path(prepared.staging_path, root=layout.root)
        if prepared.staging_path.is_symlink() or not prepared.staging_path.is_dir():
            raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared runtime staging directory is missing or unsafe")
        hooks.report_stage(WorkStage.VERIFY)
        package_root = prepared.staging_path / top_root_for_platform(layout.platform_name)
        _assert_prepared_tree_valid(package_root, layout, hooks)
        return _load_tree_identity(package_root, layout.platform_name)
    except PackageError:
        raise
    except ValueError as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared runtime path is unsafe: {exc}") from exc
    except OSError as exc:
        raise filesystem_package_error(exc, operation="revalidate the prepared runtime package") from exc


def _assert_prepared_tree_valid(
    package_root: Path,
    layout: PublicRuntimePackageLayout,
    hooks: PackageHooks,
) -> None:
    native_layout = native_layout_for_public_runtime(layout.platform_name, layout.arch)
    if not validate_staged_public_runtime_package(
        native_layout=native_layout,
        package_root=package_root,
        check_control=lambda: hooks.check_control(WorkStage.VERIFY),
    ):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared runtime tree failed platform validation")


def require_original_repair_identity(
    layout: PublicRuntimePackageLayout, package_id: str, requirement: HostRequirement | None
) -> None:
    if isinstance(requirement, RuntimeCompatibilityIdentity):
        installed, _, _ = _load_tree_identity(layout.package_root(package_id), layout.platform_name)
        if installed != requirement:
            raise PackageError(
                ErrorCode.INCOMPATIBLE,
                "The installed shared runtime does not match the exact build required by the original plug-in.",
                reason="legacy_runtime_mismatch",
            )


def _load_tree_identity(
    package_root: Path,
    platform_name: str,
) -> tuple[RuntimeCompatibilityIdentity, str, str]:
    try:
        if platform_name == "macos":
            macos_identity = load_macos_runtime_identity(macos_runtime_identity_path(package_root))
            return (
                compatibility_identity(macos_identity),
                macos_identity.nexus_web_ui_version,
                macos_identity.runtime_version,
            )
        windows_identity = load_windows_runtime_identity(runtime_identity_path(package_root))
        return (
            compatibility_identity(windows_identity),
            windows_identity.nexus_web_ui_version,
            windows_identity.nexus_web_ui_version,
        )
    except (MacOSRuntimeIdentityError, WindowsRuntimeIdentityError) as exc:
        raise PackageError(
            ErrorCode.INVALID_PACKAGE, f"prepared runtime identity cannot be revalidated: {exc}"
        ) from exc


def _validate_prepared_fields(prepared: PreparedRuntimePackage) -> None:
    if not prepared.staging_path.is_absolute():
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json staging_path must be absolute")
    _validated_package_id(prepared.package_id)
    _validate_prepared_identity_fields(prepared)
    _validate_prepared_source_fields(prepared)


def _validate_prepared_identity_fields(prepared: PreparedRuntimePackage) -> None:
    validate_identity(prepared.identity, error=_prepared_field_error)
    if isinstance(prepared.unpacked_size_bytes, bool) or prepared.unpacked_size_bytes < 1:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json unpacked_size_bytes must be positive")
    if not all(
        (
            prepared.identity.platform,
            prepared.identity.arch,
            prepared.identity.cef_version,
            prepared.identity.chromium_version,
            prepared.source_version,
            prepared.nexus_web_ui_version,
        )
    ):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json identity fields must be non-empty")
    if len(prepared.zip_sha256) != 64 or any(char not in "0123456789abcdef" for char in prepared.zip_sha256):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json zip_sha256 must be 64 hex characters")


def _validate_prepared_source_fields(prepared: PreparedRuntimePackage) -> None:
    if prepared.source is JobSource.ONLINE:
        _validate_online_prepared_source(prepared)
        return
    if any(
        value is not None
        for value in (
            prepared.artifact_id,
            prepared.artifact_url,
            prepared.manifest_source_key,
            prepared.runtime_revision,
        )
    ):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json local source cannot carry online facts")


def _validate_online_prepared_source(prepared: PreparedRuntimePackage) -> None:
    online_text = (prepared.artifact_id, prepared.artifact_url, prepared.manifest_source_key)
    if any(value is None for value in online_text) or prepared.runtime_revision is None:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json online source facts are incomplete")
    if any(not value or "\0" in value for value in online_text if value is not None):
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json online source facts are invalid")
    if isinstance(prepared.runtime_revision, bool) or prepared.runtime_revision < 0:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json runtime_revision is invalid")


def _prepared_runtime_revision(
    payload: Mapping[str, object],
    *,
    schema_version: int,
    source: JobSource,
) -> int | None:
    if schema_version == 2:
        return 0 if source is JobSource.ONLINE else None
    value = payload.get("runtime_revision")
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise PackageError(ErrorCode.INVALID_PACKAGE, "prepared.json runtime_revision is invalid")
    return value


def _validated_package_id(package_id: str) -> str:
    try:
        return validate_runtime_package_id(package_id)
    except ValueError as exc:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json package_id is unsafe: {exc}") from exc


def top_root_for_platform(platform_name: str) -> str:
    """Return the single legal ZIP/runtime root for one platform."""

    if platform_name == "macos":
        return MACOS_RUNTIME_APP_NAME
    return WINDOWS_RUNTIME_DIR_NAME


def filesystem_package_error(exc: OSError, *, operation: str) -> PackageError:
    """Classify filesystem failures without leaking raw exceptions from the worker."""

    code = ErrorCode.SPACE if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) else ErrorCode.INSTALL
    return PackageError(code, f"cannot {operation}: {exc}")


def _expect_str(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json field {key!r} must be a non-empty string")
    return value


def _expect_int(payload: Mapping[str, object], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json field {key!r} must be an integer")
    return value


def _expect_optional_str(payload: Mapping[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json field {key!r} must be null or non-empty text")
    return value


def _prepared_field_error(field: str) -> PackageError:
    return PackageError(ErrorCode.INVALID_PACKAGE, f"prepared.json field is invalid: {field}")


__all__ = [
    "ExtractedArtifactFacts",
    "PackageError",
    "PackageHooks",
    "PreparedRuntimePackage",
    "ZipPackageInspection",
    "filesystem_package_error",
    "read_prepared_package",
    "top_root_for_platform",
    "validate_extracted_runtime_package",
    "validate_prepared_runtime_package",
    "write_prepared_package",
]
