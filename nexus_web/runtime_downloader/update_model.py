"""Immutable compatibility identity and target contract for runtime updates."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol, TypedDict, cast

from ..contracts.json import JSONScalar, expect_int, expect_str, is_object_mapping
from ..runtime.availability.package.metadata import release_version_key

_IDENTITY_KEYS: Final = frozenset({"platform", "arch", "cef_version", "chromium_version", "web_protocol", "bridge_abi"})
_TARGET_KEYS: Final = frozenset(
    {
        "artifact_id",
        "platform",
        "arch",
        "cef_version",
        "chromium_version",
        "web_protocol",
        "bridge_abi",
        "runtime_revision",
        "nexus_web_ui_version",
        "url",
        "size_bytes",
        "unpacked_size_bytes",
        "sha256",
    }
)
_ErrorFactory = Callable[[str], Exception]


class JobPurpose(StrEnum):
    """Why one immutable package task is allowed to replace the runtime."""

    REPAIR = "repair"
    COMPATIBLE_UPDATE = "compatible_update"


@dataclass(frozen=True, slots=True)
class RuntimeCompatibilityIdentity:
    """Exact build series recorded in artifacts and legacy downloader requests."""

    platform: str
    arch: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int


@dataclass(frozen=True, slots=True)
class RuntimeRequirement:
    """Host interface needed to run a component, independent of its SDK build."""

    platform: str
    arch: str
    web_protocol: int
    bridge_abi: int


HostRequirement = RuntimeRequirement | RuntimeCompatibilityIdentity


def runtime_requirement(source: HostRequirement | _CompatibilityIdentitySource) -> RuntimeRequirement:
    return RuntimeRequirement(source.platform, source.arch, source.web_protocol, source.bridge_abi)


def accepts_artifact(host: HostRequirement, artifact: RuntimeCompatibilityIdentity) -> bool:
    # A persisted six-field request was authorized by a legacy consumer.
    if isinstance(host, RuntimeCompatibilityIdentity):
        return host == artifact
    return host == runtime_requirement(artifact)


def requirement_payload(host: HostRequirement) -> dict[str, JSONScalar]:
    payload: dict[str, JSONScalar] = {
        "platform": host.platform,
        "arch": host.arch,
        "web_protocol": host.web_protocol,
        "bridge_abi": host.bridge_abi,
    }
    if isinstance(host, RuntimeCompatibilityIdentity):
        payload.update(cef_version=host.cef_version, chromium_version=host.chromium_version)
    return payload


def parse_requirement(raw: object, *, error: _ErrorFactory) -> HostRequirement:
    if is_object_mapping(raw) and set(raw) == {"platform", "arch", "web_protocol", "bridge_abi"}:
        fields = cast(dict[str, object], raw)
        host = RuntimeRequirement(
            expect_str(fields, "platform", error=error),
            expect_str(fields, "arch", error=error),
            expect_int(fields, "web_protocol", error=error),
            expect_int(fields, "bridge_abi", error=error),
        )
        validate_identity(host, error=error)
        return host
    return parse_identity(raw, error=error)


class _IdentityPayload(TypedDict):
    platform: str
    arch: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int


class _CompatibilityIdentitySource(Protocol):
    @property
    def platform(self) -> str: ...

    @property
    def arch(self) -> str: ...

    @property
    def cef_version(self) -> str: ...

    @property
    def chromium_version(self) -> str: ...

    @property
    def web_protocol(self) -> int: ...

    @property
    def bridge_abi(self) -> int: ...


@dataclass(frozen=True, slots=True)
class RuntimeArtifactTarget:
    """Complete server target accepted by the user for a compatible update."""

    artifact_id: str
    platform: str
    arch: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int
    runtime_revision: int
    nexus_web_ui_version: str
    url: str
    size_bytes: int
    unpacked_size_bytes: int
    sha256: str
    runtime_release_version: str | None = None


def identity_payload(identity: RuntimeCompatibilityIdentity) -> _IdentityPayload:
    return {
        "platform": identity.platform,
        "arch": identity.arch,
        "cef_version": identity.cef_version,
        "chromium_version": identity.chromium_version,
        "web_protocol": identity.web_protocol,
        "bridge_abi": identity.bridge_abi,
    }


def compatibility_identity(source: _CompatibilityIdentitySource) -> RuntimeCompatibilityIdentity:
    """Project one parsed runtime object onto its compatibility identity."""

    return RuntimeCompatibilityIdentity(
        platform=source.platform,
        arch=source.arch,
        cef_version=source.cef_version,
        chromium_version=source.chromium_version,
        web_protocol=source.web_protocol,
        bridge_abi=source.bridge_abi,
    )


def parse_identity(raw: object, *, error: _ErrorFactory) -> RuntimeCompatibilityIdentity:
    if not isinstance(raw, dict):
        raise error("identity")
    payload = cast(dict[str, object], raw)
    unknown = tuple(key for key in payload if key not in _IDENTITY_KEYS)
    if unknown:
        raise error(f"identity unknown fields: {unknown!r}")
    if frozenset(payload) != _IDENTITY_KEYS:
        raise error("identity")
    return parse_identity_fields(payload, error=error)


def parse_identity_fields(
    payload: Mapping[str, object],
    *,
    error: _ErrorFactory,
) -> RuntimeCompatibilityIdentity:
    """Read compatibility fields from a larger flat JSON object."""

    identity = RuntimeCompatibilityIdentity(
        platform=expect_str(payload, "platform", error=error),
        arch=expect_str(payload, "arch", error=error),
        cef_version=expect_str(payload, "cef_version", error=error),
        chromium_version=expect_str(payload, "chromium_version", error=error),
        web_protocol=expect_int(payload, "web_protocol", error=error),
        bridge_abi=expect_int(payload, "bridge_abi", error=error),
    )
    validate_identity(identity, error=error)
    return identity


def target_payload(target: RuntimeArtifactTarget) -> dict[str, JSONScalar]:
    return {
        "artifact_id": target.artifact_id,
        "platform": target.platform,
        "arch": target.arch,
        "cef_version": target.cef_version,
        "chromium_version": target.chromium_version,
        "web_protocol": target.web_protocol,
        "bridge_abi": target.bridge_abi,
        "runtime_revision": target.runtime_revision,
        "nexus_web_ui_version": target.nexus_web_ui_version,
        "url": target.url,
        "size_bytes": target.size_bytes,
        "unpacked_size_bytes": target.unpacked_size_bytes,
        "sha256": target.sha256,
        "runtime_release_version": target.runtime_release_version,
    }


def parse_target(raw: object, *, error: _ErrorFactory) -> RuntimeArtifactTarget | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise error("target")
    payload = cast(dict[str, object], raw)
    if frozenset(payload) not in (_TARGET_KEYS, _TARGET_KEYS | {"runtime_release_version"}):
        raise error("target")
    target = RuntimeArtifactTarget(
        artifact_id=expect_str(payload, "artifact_id", error=error),
        platform=expect_str(payload, "platform", error=error),
        arch=expect_str(payload, "arch", error=error),
        cef_version=expect_str(payload, "cef_version", error=error),
        chromium_version=expect_str(payload, "chromium_version", error=error),
        web_protocol=expect_int(payload, "web_protocol", error=error),
        bridge_abi=expect_int(payload, "bridge_abi", error=error),
        runtime_revision=expect_int(payload, "runtime_revision", error=error),
        nexus_web_ui_version=expect_str(payload, "nexus_web_ui_version", error=error),
        url=expect_str(payload, "url", error=error),
        size_bytes=expect_int(payload, "size_bytes", error=error),
        unpacked_size_bytes=expect_int(payload, "unpacked_size_bytes", error=error),
        sha256=expect_str(payload, "sha256", error=error).lower(),
        runtime_release_version=parse_release_version(payload.get("runtime_release_version"), error=error),
    )
    validate_target(target, error=error)
    return target


def validate_update_request(
    *,
    purpose: JobPurpose,
    source_is_online: bool,
    target: RuntimeArtifactTarget | None,
    identity: HostRequirement,
    error: _ErrorFactory,
) -> None:
    validate_identity(identity, error=error)
    if purpose is JobPurpose.COMPATIBLE_UPDATE:
        if not source_is_online or target is None:
            raise error("compatible_update target")
        validate_target(target, error=error)
        if not accepts_artifact(identity, compatibility_identity(target)):
            raise error("compatible_update identity")
    elif target is not None:
        raise error("repair target")


def validate_target(target: RuntimeArtifactTarget, *, error: _ErrorFactory) -> None:
    parse_release_version(target.runtime_release_version, error=error)
    text = (
        target.artifact_id,
        target.platform,
        target.arch,
        target.cef_version,
        target.chromium_version,
        target.nexus_web_ui_version,
        target.url,
    )
    positive_numbers = (
        target.web_protocol,
        target.bridge_abi,
        target.size_bytes,
        target.unpacked_size_bytes,
    )
    if (
        not all(text)
        or any("\0" in value for value in text)
        or any(_invalid_positive_int(value) for value in positive_numbers)
        or isinstance(target.runtime_revision, bool)
        or target.runtime_revision < 0
        or len(target.sha256) != 64
        or any(char not in "0123456789abcdef" for char in target.sha256)
    ):
        raise error("target")


def parse_release_version(value: object, *, error: _ErrorFactory) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise error("runtime_release_version")
    try:
        release_version_key(value)
    except ValueError as exc:
        raise error("runtime_release_version") from exc
    return value


def validate_identity(identity: HostRequirement, *, error: _ErrorFactory) -> None:
    text = [identity.platform, identity.arch]
    if isinstance(identity, RuntimeCompatibilityIdentity):
        text.extend((identity.cef_version, identity.chromium_version))
    if (
        not all(text)
        or any("\0" in value for value in text)
        or _invalid_positive_int(identity.web_protocol)
        or _invalid_positive_int(identity.bridge_abi)
    ):
        raise error("identity")


def _invalid_positive_int(value: int) -> bool:
    return isinstance(value, bool) or value < 1


__all__ = [
    "JobPurpose",
    "RuntimeArtifactTarget",
    "RuntimeCompatibilityIdentity",
    "compatibility_identity",
    "identity_payload",
    "parse_identity",
    "parse_identity_fields",
    "parse_target",
    "target_payload",
    "validate_target",
    "validate_identity",
    "validate_update_request",
]
