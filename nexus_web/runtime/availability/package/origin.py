"""Optional provenance record for one installed public runtime package."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, cast

from ....contracts.json import expect_int, expect_optional_int, expect_optional_str, expect_str
from .macos import load_macos_runtime_identity, macos_runtime_identity_path
from .public_runtime import (
    PublicRuntimePackageLayout,
    atomic_write_json,
    validate_runtime_install_tree_path,
    validate_runtime_package_id,
)
from .windows import load_windows_runtime_identity, runtime_identity_path

ORIGIN_FILENAME: Final = "origin.json"
ORIGIN_SCHEMA_VERSION: Final = 2
_SHA256_RE: Final = re.compile(r"[0-9a-f]{64}")
_ORIGIN_V1_KEYS: Final = frozenset(
    {
        "schema_version",
        "package_id",
        "platform",
        "arch",
        "cef_version",
        "chromium_version",
        "web_protocol",
        "bridge_abi",
        "source",
        "artifact_id",
        "artifact_url",
        "manifest_source_key",
        "zip_sha256",
        "installed_at_unix_ms",
    }
)
_ORIGIN_KEYS: Final = _ORIGIN_V1_KEYS | {"runtime_revision"}


class RuntimeOriginError(ValueError):
    """One optional runtime origin record is malformed or unsafe."""


class RuntimeOriginSource(StrEnum):
    """How an installed runtime tree reached the public store."""

    ONLINE_ZIP = "online_zip"
    LOCAL_ZIP = "local_zip"
    DEVELOPMENT = "development"


@dataclass(frozen=True, slots=True)
class RuntimePackageOrigin:
    """Strict comparison identity for one installed runtime artifact."""

    package_id: str
    platform: str
    arch: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int
    source: RuntimeOriginSource
    artifact_id: str | None
    artifact_url: str | None
    manifest_source_key: str | None
    zip_sha256: str | None
    runtime_revision: int | None
    installed_at_unix_ms: int


@dataclass(frozen=True, slots=True)
class RuntimeOriginIdentity:
    """Runtime compatibility facts copied from the verified package identity."""

    platform: str
    arch: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int


@dataclass(frozen=True, slots=True)
class RuntimeOriginArtifact:
    """ZIP and manifest facts available for an online or local artifact."""

    artifact_id: str | None
    artifact_url: str | None
    manifest_source_key: str | None
    zip_sha256: str
    runtime_revision: int | None


def origin_path(layout: PublicRuntimePackageLayout, package_id: str) -> Path:
    """Return the origin record path beside the package root and ready sentinel."""

    path = layout.version_dir(validate_runtime_package_id(package_id)) / ORIGIN_FILENAME
    validate_runtime_install_tree_path(path, root=layout.root)
    return path


def write_runtime_origin(layout: PublicRuntimePackageLayout, origin: RuntimePackageOrigin) -> None:
    """Atomically write origin.json before ready/current are published."""

    _validate_origin(origin)
    path = origin_path(layout, origin.package_id)
    if path.parent.is_symlink() or not path.parent.is_dir():
        raise RuntimeOriginError("origin.json version directory is missing or unsafe")
    atomic_write_json(
        path,
        {
            "schema_version": ORIGIN_SCHEMA_VERSION,
            "package_id": origin.package_id,
            "platform": origin.platform,
            "arch": origin.arch,
            "cef_version": origin.cef_version,
            "chromium_version": origin.chromium_version,
            "web_protocol": origin.web_protocol,
            "bridge_abi": origin.bridge_abi,
            "source": origin.source.value,
            "artifact_id": origin.artifact_id,
            "artifact_url": origin.artifact_url,
            "manifest_source_key": origin.manifest_source_key,
            "zip_sha256": origin.zip_sha256,
            "runtime_revision": origin.runtime_revision,
            "installed_at_unix_ms": origin.installed_at_unix_ms,
        },
    )


def read_runtime_origin(layout: PublicRuntimePackageLayout, package_id: str) -> RuntimePackageOrigin:
    """Read one strict origin record; callers may treat absence/failure as unknown."""

    path = origin_path(layout, package_id)
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_strict_pairs)
    except RuntimeOriginError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise RuntimeOriginError(f"origin.json cannot be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise RuntimeOriginError("origin.json must be an object")
    payload = cast(dict[str, object], raw)
    schema_version = expect_int(payload, "schema_version", error=_field_error)
    expected_keys = _ORIGIN_V1_KEYS if schema_version == 1 else _ORIGIN_KEYS
    if schema_version not in {1, ORIGIN_SCHEMA_VERSION} or frozenset(payload) != expected_keys:
        raise RuntimeOriginError("origin.json fields are invalid")
    try:
        source = RuntimeOriginSource(expect_str(payload, "source", error=_field_error))
    except ValueError as exc:
        raise RuntimeOriginError("origin.json source is invalid") from exc
    origin = RuntimePackageOrigin(
        package_id=validate_runtime_package_id(expect_str(payload, "package_id", error=_field_error)),
        platform=expect_str(payload, "platform", error=_field_error),
        arch=expect_str(payload, "arch", error=_field_error),
        cef_version=expect_str(payload, "cef_version", error=_field_error),
        chromium_version=expect_str(payload, "chromium_version", error=_field_error),
        web_protocol=expect_int(payload, "web_protocol", error=_field_error),
        bridge_abi=expect_int(payload, "bridge_abi", error=_field_error),
        source=source,
        artifact_id=expect_optional_str(payload, "artifact_id", error=_field_error),
        artifact_url=expect_optional_str(payload, "artifact_url", error=_field_error),
        manifest_source_key=expect_optional_str(payload, "manifest_source_key", error=_field_error),
        zip_sha256=_optional_sha(expect_optional_str(payload, "zip_sha256", error=_field_error)),
        runtime_revision=(
            0
            if schema_version == 1 and source is RuntimeOriginSource.ONLINE_ZIP
            else (None if schema_version == 1 else expect_optional_int(payload, "runtime_revision", error=_field_error))
        ),
        installed_at_unix_ms=expect_int(payload, "installed_at_unix_ms", error=_field_error),
    )
    _validate_origin(origin)
    if origin.package_id != package_id:
        raise RuntimeOriginError("origin.json package_id does not match its directory")
    return origin


def new_runtime_origin(
    *,
    package_id: str,
    identity: RuntimeOriginIdentity,
    source: RuntimeOriginSource,
    artifact: RuntimeOriginArtifact | None = None,
    installed_at_unix_ms: int | None = None,
) -> RuntimePackageOrigin:
    """Build and validate one origin record from already verified package facts."""

    origin = RuntimePackageOrigin(
        package_id=package_id,
        platform=identity.platform,
        arch=identity.arch,
        cef_version=identity.cef_version,
        chromium_version=identity.chromium_version,
        web_protocol=identity.web_protocol,
        bridge_abi=identity.bridge_abi,
        source=source,
        artifact_id=None if artifact is None else artifact.artifact_id,
        artifact_url=None if artifact is None else artifact.artifact_url,
        manifest_source_key=None if artifact is None else artifact.manifest_source_key,
        zip_sha256=None if artifact is None else artifact.zip_sha256.lower(),
        runtime_revision=None if artifact is None else artifact.runtime_revision,
        installed_at_unix_ms=int(time.time() * 1000) if installed_at_unix_ms is None else installed_at_unix_ms,
    )
    _validate_origin(origin)
    return origin


def write_development_runtime_origin(
    layout: PublicRuntimePackageLayout,
    *,
    package_id: str,
) -> None:
    """Record a repository-built directory install without inventing ZIP facts."""

    package_root = layout.package_root(package_id)
    write_runtime_origin(
        layout,
        new_runtime_origin(
            package_id=package_id,
            identity=_origin_identity_for_package(layout, package_root),
            source=RuntimeOriginSource.DEVELOPMENT,
        ),
    )


def _validate_origin(origin: RuntimePackageOrigin) -> None:
    validate_runtime_package_id(origin.package_id)
    _validate_origin_identity(origin)
    _validate_origin_artifact(origin)
    _validate_origin_source(origin)


def _validate_origin_identity(origin: RuntimePackageOrigin) -> None:
    for label, value in (
        ("platform", origin.platform),
        ("arch", origin.arch),
        ("cef_version", origin.cef_version),
        ("chromium_version", origin.chromium_version),
    ):
        if not value or "\0" in value:
            raise RuntimeOriginError(f"origin.json {label} is invalid")
    if isinstance(origin.web_protocol, bool) or origin.web_protocol < 1:
        raise RuntimeOriginError("origin.json web_protocol is invalid")
    if isinstance(origin.bridge_abi, bool) or origin.bridge_abi < 1:
        raise RuntimeOriginError("origin.json bridge_abi is invalid")
    if isinstance(origin.installed_at_unix_ms, bool) or origin.installed_at_unix_ms < 0:
        raise RuntimeOriginError("origin.json installed_at_unix_ms is invalid")


def _validate_origin_artifact(origin: RuntimePackageOrigin) -> None:
    for label, value in (
        ("artifact_id", origin.artifact_id),
        ("artifact_url", origin.artifact_url),
        ("manifest_source_key", origin.manifest_source_key),
    ):
        if value is not None and (not value or "\0" in value):
            raise RuntimeOriginError(f"origin.json {label} is invalid")
    if origin.zip_sha256 is not None and _SHA256_RE.fullmatch(origin.zip_sha256) is None:
        raise RuntimeOriginError("origin.json zip_sha256 is invalid")
    if origin.runtime_revision is not None:
        if isinstance(origin.runtime_revision, bool) or origin.runtime_revision < 0:
            raise RuntimeOriginError("origin.json runtime_revision is invalid")


def _validate_origin_source(origin: RuntimePackageOrigin) -> None:
    online_facts = (
        origin.artifact_id,
        origin.artifact_url,
        origin.manifest_source_key,
        origin.zip_sha256,
        origin.runtime_revision,
    )
    if origin.source is RuntimeOriginSource.ONLINE_ZIP:
        if None in online_facts:
            raise RuntimeOriginError("online origin requires artifact, manifest, and SHA facts")
    elif origin.source is RuntimeOriginSource.LOCAL_ZIP:
        if origin.zip_sha256 is None:
            raise RuntimeOriginError("local ZIP origin requires a SHA-256")
        if any(
            value is not None
            for value in (
                origin.artifact_id,
                origin.artifact_url,
                origin.manifest_source_key,
                origin.runtime_revision,
            )
        ):
            raise RuntimeOriginError("local ZIP origin cannot claim online artifact facts")
    elif any(value is not None for value in online_facts):
        raise RuntimeOriginError("development origin cannot claim ZIP artifact facts")


def _origin_identity_for_package(
    layout: PublicRuntimePackageLayout,
    package_root: Path,
) -> RuntimeOriginIdentity:
    if layout.platform_name == "macos":
        macos_identity = load_macos_runtime_identity(macos_runtime_identity_path(package_root))
        return RuntimeOriginIdentity(
            platform=macos_identity.platform,
            arch=macos_identity.arch,
            cef_version=macos_identity.cef_version,
            chromium_version=macos_identity.chromium_version,
            web_protocol=macos_identity.web_protocol,
            bridge_abi=macos_identity.bridge_abi,
        )
    windows_identity = load_windows_runtime_identity(runtime_identity_path(package_root))
    return RuntimeOriginIdentity(
        platform=windows_identity.platform,
        arch=windows_identity.arch,
        cef_version=windows_identity.cef_version,
        chromium_version=windows_identity.chromium_version,
        web_protocol=windows_identity.web_protocol,
        bridge_abi=windows_identity.bridge_abi,
    )


def _strict_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise RuntimeOriginError(f"origin.json contains duplicate field: {key}")
        payload[key] = value
    return payload


def _optional_sha(value: str | None) -> str | None:
    return None if value is None else value.lower()


def _field_error(field: str) -> RuntimeOriginError:
    return RuntimeOriginError(f"origin.json field is invalid: {field}")


__all__ = [
    "ORIGIN_FILENAME",
    "RuntimeOriginArtifact",
    "RuntimeOriginError",
    "RuntimeOriginIdentity",
    "RuntimeOriginSource",
    "RuntimePackageOrigin",
    "new_runtime_origin",
    "origin_path",
    "read_runtime_origin",
    "write_runtime_origin",
    "write_development_runtime_origin",
]
