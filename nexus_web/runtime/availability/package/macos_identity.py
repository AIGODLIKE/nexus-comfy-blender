"""macOS Nexus UI Web runtime identity-card parsing and validation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast

from ....contracts.json import JSONValue, expect_int, expect_str, is_object_mapping
from ....identity.runtime import (
    MACOS_FRAME_BROKER_EXECUTABLE_NAME,
    MACOS_HELPER_ALERTS_APP_NAME,
    MACOS_HELPER_APP_NAME,
    MACOS_HELPER_GPU_APP_NAME,
    MACOS_HELPER_PLUGIN_APP_NAME,
    MACOS_HELPER_RENDERER_APP_NAME,
    MACOS_RUNTIME_EXECUTABLE_NAME,
)
from ....identity.runtime import (
    MACOS_RUNTIME_IDENTITY_FILENAME as WEB_RUNTIME_IDENTITY_FILENAME,
)
from ....identity.runtime import (
    MACOS_RUNTIME_KIND as WEB_RUNTIME_KIND,
)
from ....native.abi import supported_bridge_abi
from .file_operations import sha256_file as _sha256_file
from .macos_build_proof import (
    NATIVE_PROOF_FILENAME,
    PACKAGE_PROOF_FILENAME,
    MacOSBuildProofError,
    validate_macos_build_proofs,
)
from .metadata import CURRENT_WEB_PROTOCOL, normalized_package_member, parse_package_metadata, validate_runtime_release

# INTENTIONAL_PLATFORM_BOUNDARY: Keep identity parsing beside each platform's
# fields and error type so macOS and Windows package contracts can evolve independently.
MACOS_RUNTIME_KIND: Final = WEB_RUNTIME_KIND
MACOS_RUNTIME_SCHEMA_VERSION: Final = 1
MACOS_RUNTIME_PLATFORM: Final = "macos"
MACOS_RUNTIME_ARCH: Final = "arm64"
MACOS_RUNTIME_EXECUTABLE: Final = ("Contents", "MacOS", MACOS_RUNTIME_EXECUTABLE_NAME)
MACOS_FRAME_BROKER_EXECUTABLE: Final = ("Contents", "MacOS", MACOS_FRAME_BROKER_EXECUTABLE_NAME)
MACOS_INFO_PLIST: Final = ("Contents", "Info.plist")
MACOS_RUNTIME_IDENTITY_RELATIVE_PATH: Final = ("Contents", "Resources", WEB_RUNTIME_IDENTITY_FILENAME)
MACOS_RUNTIME_IDENTITY_FILENAME: Final = WEB_RUNTIME_IDENTITY_FILENAME
MACOS_CEF_FRAMEWORK: Final = ("Contents", "Frameworks", "Chromium Embedded Framework.framework")
MACOS_CEF_FRAMEWORK_EXECUTABLE: Final = (*MACOS_CEF_FRAMEWORK, "Chromium Embedded Framework")
MACOS_CEF_RESOURCES: Final = (*MACOS_CEF_FRAMEWORK, "Resources")
MACOS_NESTED_HELPER_EXECUTABLES: Final[tuple[tuple[str, ...], ...]] = (
    ("Contents", "Frameworks", MACOS_HELPER_APP_NAME, "Contents", "MacOS", MACOS_HELPER_APP_NAME.removesuffix(".app")),
    (
        "Contents",
        "Frameworks",
        MACOS_HELPER_ALERTS_APP_NAME,
        "Contents",
        "MacOS",
        MACOS_HELPER_ALERTS_APP_NAME.removesuffix(".app"),
    ),
    (
        "Contents",
        "Frameworks",
        MACOS_HELPER_PLUGIN_APP_NAME,
        "Contents",
        "MacOS",
        MACOS_HELPER_PLUGIN_APP_NAME.removesuffix(".app"),
    ),
    (
        "Contents",
        "Frameworks",
        MACOS_HELPER_RENDERER_APP_NAME,
        "Contents",
        "MacOS",
        MACOS_HELPER_RENDERER_APP_NAME.removesuffix(".app"),
    ),
    (
        "Contents",
        "Frameworks",
        MACOS_HELPER_GPU_APP_NAME,
        "Contents",
        "MacOS",
        MACOS_HELPER_GPU_APP_NAME.removesuffix(".app"),
    ),
)
MACOS_REQUIRED_EXECUTABLES: Final[tuple[tuple[str, ...], ...]] = (
    MACOS_RUNTIME_EXECUTABLE,
    MACOS_FRAME_BROKER_EXECUTABLE,
    *MACOS_NESTED_HELPER_EXECUTABLES,
)
MACOS_RUNTIME_START_ENTRIES: Final[tuple[str, ...]] = (
    "Contents/Resources/" + NATIVE_PROOF_FILENAME,
    "Contents/Resources/" + PACKAGE_PROOF_FILENAME,
    "/".join(MACOS_INFO_PLIST),
    "/".join(MACOS_RUNTIME_EXECUTABLE),
    "/".join(MACOS_FRAME_BROKER_EXECUTABLE),
    *("/".join(parts) for parts in MACOS_NESTED_HELPER_EXECUTABLES),
    "/".join(MACOS_CEF_FRAMEWORK_EXECUTABLE),
)
MACOS_RUNTIME_REQUIRED_ENTRIES: Final[tuple[str, ...]] = (
    *MACOS_RUNTIME_START_ENTRIES,
    "/".join((*MACOS_CEF_RESOURCES, "icudtl.dat")),
    "/".join((*MACOS_CEF_RESOURCES, "resources.pak")),
    "/".join((*MACOS_CEF_RESOURCES, "v8_context_snapshot.arm64.bin")),
    "/".join((*MACOS_CEF_RESOURCES, "chrome_100_percent.pak")),
    "/".join((*MACOS_CEF_RESOURCES, "chrome_200_percent.pak")),
)
MACOS_RUNTIME_HASH_CHECK_ENTRIES: Final[tuple[str, ...]] = (
    "/".join(MACOS_INFO_PLIST),
    "/".join((*MACOS_CEF_RESOURCES, "icudtl.dat")),
    "/".join((*MACOS_CEF_RESOURCES, "resources.pak")),
    "/".join((*MACOS_CEF_RESOURCES, "v8_context_snapshot.arm64.bin")),
    "/".join((*MACOS_CEF_RESOURCES, "chrome_100_percent.pak")),
    "/".join((*MACOS_CEF_RESOURCES, "chrome_200_percent.pak")),
)


class MacOSRuntimeIdentityError(ValueError):
    """Raised when a macOS runtime identity card is missing or invalid."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class MacOSRuntimeIdentityExpectation:
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int


@dataclass(frozen=True, slots=True)
class MacOSRuntimeIdentity:
    schema_version: int
    status: str
    kind: str
    platform: str
    arch: str
    nexus_web_ui_version: str
    runtime_version: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int
    build_kind: str
    helper_executable: str
    required_entries: tuple[str, ...]
    file_sha256: tuple[tuple[str, str], ...]
    built_from_commit: str
    built_at_utc: str


_READY_STATUS = "ready"
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_IDENTITY_KEYS = frozenset(
    {
        "schema_version",
        "status",
        "kind",
        "platform",
        "arch",
        "nexus_web_ui_version",
        "runtime_version",
        "cef_version",
        "chromium_version",
        "web_protocol",
        "bridge_abi",
        "build_kind",
        "helper_executable",
        "required_entries",
        "file_sha256",
        "built_from_commit",
        "built_at_utc",
    }
)


def current_macos_bridge_abi() -> int:
    """Return the current macOS native bridge ABI expected by Web."""

    return supported_bridge_abi(MACOS_RUNTIME_PLATFORM, MACOS_RUNTIME_ARCH)


def expected_macos_runtime_identity() -> MacOSRuntimeIdentityExpectation:
    """Return the current macOS identity-card expectations from source metadata."""

    from ....cef.version_config import MACOS_CEF_PLATFORM_KEY, load_cef_build_config

    cef_config = load_cef_build_config(MACOS_CEF_PLATFORM_KEY)
    return MacOSRuntimeIdentityExpectation(
        cef_version=cef_config.cef_version,
        chromium_version=cef_config.chromium_version,
        web_protocol=CURRENT_WEB_PROTOCOL,
        bridge_abi=current_macos_bridge_abi(),
    )


def macos_runtime_identity_path(app: Path) -> Path:
    """Return the identity-card path below a macOS runtime app."""

    return app.joinpath(*MACOS_RUNTIME_IDENTITY_RELATIVE_PATH)


def create_macos_runtime_identity_payload(
    *,
    nexus_web_ui_version: str,
    runtime_version: str,
    build_kind: str,
    file_sha256: Mapping[str, str],
    built_from_commit: str,
    built_at_utc: str,
    expectation: MacOSRuntimeIdentityExpectation | None = None,
) -> dict[str, JSONValue]:
    """Create the JSON payload written into a macOS runtime app."""

    expected = expected_macos_runtime_identity() if expectation is None else expectation
    return {
        "arch": MACOS_RUNTIME_ARCH,
        "bridge_abi": expected.bridge_abi,
        "build_kind": build_kind,
        "built_at_utc": built_at_utc,
        "built_from_commit": built_from_commit,
        "cef_version": expected.cef_version,
        "chromium_version": expected.chromium_version,
        "file_sha256": dict(sorted(file_sha256.items())),
        "helper_executable": MACOS_RUNTIME_EXECUTABLE_NAME,
        "kind": MACOS_RUNTIME_KIND,
        "nexus_web_ui_version": nexus_web_ui_version,
        "platform": MACOS_RUNTIME_PLATFORM,
        "required_entries": list(MACOS_RUNTIME_REQUIRED_ENTRIES),
        "runtime_version": runtime_version,
        "schema_version": MACOS_RUNTIME_SCHEMA_VERSION,
        "status": _READY_STATUS,
        "web_protocol": expected.web_protocol,
    }


def _expect_identity_str(payload: Mapping[str, object], key: str) -> str:
    return expect_str(
        payload,
        key,
        error=lambda field: MacOSRuntimeIdentityError(
            "invalid", f"macOS runtime identity field {field!r} must be a non-empty string"
        ),
    )


def _expect_identity_int(payload: Mapping[str, object], key: str) -> int:
    return expect_int(
        payload,
        key,
        error=lambda field: MacOSRuntimeIdentityError(
            "invalid", f"macOS runtime identity field {field!r} must be an integer"
        ),
    )


def _normalize_identity_relative_path(raw_path: str, key: str) -> str:
    normalized = normalized_package_member(raw_path)
    if normalized is None:
        raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity field {key!r} contains an invalid path")
    return normalized


def _expect_string_list(payload: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity field {key!r} must be a string list")
    entries: list[str] = []
    seen: set[str] = set()
    for item in cast(list[object], value):
        if not isinstance(item, str) or not item:
            raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity field {key!r} contains an invalid path")
        normalized = _normalize_identity_relative_path(item, key)
        if normalized in seen:
            raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity field {key!r} contains duplicates")
        seen.add(normalized)
        entries.append(normalized)
    return tuple(entries)


def _expect_sha_mapping(payload: Mapping[str, object], key: str) -> tuple[tuple[str, str], ...]:
    value = payload.get(key)
    if not is_object_mapping(value):
        raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity field {key!r} must be an object")
    hashes: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_name, raw_sha in value.items():
        if not isinstance(raw_name, str) or not raw_name:
            raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity field {key!r} contains an invalid path")
        if not isinstance(raw_sha, str) or len(raw_sha) != 64 or any(char not in _HEX_DIGITS for char in raw_sha):
            raise MacOSRuntimeIdentityError(
                "invalid", f"macOS runtime identity field {key!r} contains an invalid sha256"
            )
        normalized = _normalize_identity_relative_path(raw_name, key)
        if normalized in seen:
            raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity field {key!r} contains duplicates")
        seen.add(normalized)
        hashes.append((normalized, raw_sha.lower()))
    return tuple(sorted(hashes))


def _validate_identity_semantics(
    identity: MacOSRuntimeIdentity,
    expectation: MacOSRuntimeIdentityExpectation,
) -> None:
    semantic_checks: tuple[tuple[object, object, str, str], ...] = (
        (identity.schema_version, MACOS_RUNTIME_SCHEMA_VERSION, "upgrade_required", "schema_version is not supported."),
        (identity.status, _READY_STATUS, "upgrade_required", "status is not ready."),
        (identity.kind, MACOS_RUNTIME_KIND, "incompatible", "kind is not a Nexus UI Web runtime package."),
        (identity.platform, MACOS_RUNTIME_PLATFORM, "platform_mismatch", "platform does not match this host."),
        (identity.arch, MACOS_RUNTIME_ARCH, "platform_mismatch", "arch does not match this host."),
        (identity.cef_version, expectation.cef_version, "upgrade_required", "CEF version does not match Nexus UI Web."),
        (
            identity.chromium_version,
            expectation.chromium_version,
            "upgrade_required",
            "Chromium version does not match Nexus UI Web.",
        ),
        (
            identity.web_protocol,
            expectation.web_protocol,
            "upgrade_required",
            "Web protocol does not match Nexus UI Web.",
        ),
        (identity.bridge_abi, expectation.bridge_abi, "upgrade_required", "bridge ABI does not match Nexus UI Web."),
        (
            identity.helper_executable,
            MACOS_RUNTIME_EXECUTABLE_NAME,
            "incompatible",
            "helper executable is unexpected.",
        ),
    )
    for actual, expected, code, message in semantic_checks:
        if actual != expected:
            raise MacOSRuntimeIdentityError(code, f"macOS runtime identity {message}")
    known_layout = identity.cef_version.startswith(("150.", "154."))
    minimum = MACOS_RUNTIME_REQUIRED_ENTRIES if known_layout else MACOS_RUNTIME_START_ENTRIES
    minimum_hashes = MACOS_RUNTIME_HASH_CHECK_ENTRIES if known_layout else ("/".join(MACOS_INFO_PLIST),)
    missing_entries = tuple(required for required in minimum if required not in identity.required_entries)
    if missing_entries:
        raise MacOSRuntimeIdentityError(
            "corrupt", f"macOS runtime identity is missing required entry {missing_entries[0]!r}."
        )
    hashes = dict(identity.file_sha256)
    missing_hashes = tuple(required for required in minimum_hashes if required not in hashes)
    if missing_hashes:
        raise MacOSRuntimeIdentityError(
            "corrupt", f"macOS runtime identity is missing sha256 for {missing_hashes[0]!r}."
        )


def parse_macos_runtime_identity_payload(
    payload: Mapping[str, object],
    expectation: MacOSRuntimeIdentityExpectation | Literal["installed"] | None = None,
) -> MacOSRuntimeIdentity:
    """Parse and validate a macOS runtime identity-card mapping."""

    unknown_keys = tuple(key for key in payload if key not in _IDENTITY_KEYS)
    if unknown_keys:
        raise MacOSRuntimeIdentityError("invalid", f"macOS runtime identity contains unknown fields: {unknown_keys!r}")
    identity = MacOSRuntimeIdentity(
        schema_version=_expect_identity_int(payload, "schema_version"),
        status=_expect_identity_str(payload, "status"),
        kind=_expect_identity_str(payload, "kind"),
        platform=_expect_identity_str(payload, "platform"),
        arch=_expect_identity_str(payload, "arch"),
        nexus_web_ui_version=_expect_identity_str(payload, "nexus_web_ui_version"),
        runtime_version=_expect_identity_str(payload, "runtime_version"),
        cef_version=_expect_identity_str(payload, "cef_version"),
        chromium_version=_expect_identity_str(payload, "chromium_version"),
        web_protocol=_expect_identity_int(payload, "web_protocol"),
        bridge_abi=_expect_identity_int(payload, "bridge_abi"),
        build_kind=_expect_identity_str(payload, "build_kind"),
        helper_executable=_expect_identity_str(payload, "helper_executable"),
        required_entries=_expect_string_list(payload, "required_entries"),
        file_sha256=_expect_sha_mapping(payload, "file_sha256"),
        built_from_commit=_expect_identity_str(payload, "built_from_commit"),
        built_at_utc=_expect_identity_str(payload, "built_at_utc"),
    )
    if expectation is None or expectation == "installed":
        # Repair can inspect another host's installation without authorizing it to run.
        _, separator, chromium = identity.cef_version.rpartition("+chromium-")
        if separator and chromium != identity.chromium_version:
            raise MacOSRuntimeIdentityError("invalid", "CEF and Chromium facts disagree in the identity card.")
        expectation = MacOSRuntimeIdentityExpectation(
            identity.cef_version,
            identity.chromium_version,
            identity.web_protocol if expectation == "installed" else CURRENT_WEB_PROTOCOL,
            identity.bridge_abi if expectation == "installed" else current_macos_bridge_abi(),
        )
    _validate_identity_semantics(identity, expectation)
    return identity


def load_macos_runtime_identity(
    path: Path, *, expectation: MacOSRuntimeIdentityExpectation | Literal["installed"] | None = None
) -> MacOSRuntimeIdentity:
    """Load and validate the macOS Nexus UI Web runtime identity card."""

    if not path.is_file():
        raise MacOSRuntimeIdentityError("missing", f"macOS runtime identity card is missing: {path}")
    try:
        payload = parse_package_metadata(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise MacOSRuntimeIdentityError(
            "invalid", f"macOS runtime identity card cannot be read: {path}: {exc}"
        ) from exc
    return parse_macos_runtime_identity_payload(payload, expectation)


def validate_macos_runtime_package(
    package_root: Path,
    identity: MacOSRuntimeIdentity,
    *,
    verify_hashes: bool = False,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Check required macOS runtime entries, with optional key-resource hash verification."""

    for relative_path in identity.required_entries:
        if check_control is not None:
            check_control()
        required = package_root / Path(relative_path)
        if not required.exists():
            raise MacOSRuntimeIdentityError("corrupt", f"macOS runtime package is missing required entry: {required}")
    try:
        validate_runtime_release(package_root, "macos", dict(identity.file_sha256), deep=verify_hashes)
    except (OSError, ValueError) as exc:
        raise MacOSRuntimeIdentityError("corrupt", str(exc)) from exc
    if not verify_hashes:
        return
    try:
        validate_macos_build_proofs(package_root, identity)
    except MacOSBuildProofError as exc:
        raise MacOSRuntimeIdentityError("corrupt", str(exc)) from exc
    for relative_path, expected_hash in identity.file_sha256:
        actual_hash = _sha256_file(package_root / Path(relative_path), check_control=check_control)
        if actual_hash != expected_hash:
            raise MacOSRuntimeIdentityError("corrupt", f"macOS runtime package hash mismatch: {relative_path}")


__all__ = [
    "MACOS_CEF_FRAMEWORK",
    "MACOS_CEF_FRAMEWORK_EXECUTABLE",
    "MACOS_FRAME_BROKER_EXECUTABLE",
    "MACOS_INFO_PLIST",
    "MACOS_NESTED_HELPER_EXECUTABLES",
    "MACOS_REQUIRED_EXECUTABLES",
    "MACOS_RUNTIME_ARCH",
    "MACOS_RUNTIME_EXECUTABLE",
    "MACOS_RUNTIME_HASH_CHECK_ENTRIES",
    "MACOS_RUNTIME_IDENTITY_FILENAME",
    "MACOS_RUNTIME_IDENTITY_RELATIVE_PATH",
    "MACOS_RUNTIME_KIND",
    "MACOS_RUNTIME_PLATFORM",
    "MACOS_RUNTIME_REQUIRED_ENTRIES",
    "MACOS_RUNTIME_SCHEMA_VERSION",
    "MacOSRuntimeIdentity",
    "MacOSRuntimeIdentityError",
    "MacOSRuntimeIdentityExpectation",
    "create_macos_runtime_identity_payload",
    "current_macos_bridge_abi",
    "expected_macos_runtime_identity",
    "load_macos_runtime_identity",
    "macos_runtime_identity_path",
    "parse_macos_runtime_identity_payload",
    "validate_macos_runtime_package",
]
