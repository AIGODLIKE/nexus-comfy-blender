"""Windows Nexus UI Web runtime identity-card parsing and validation."""

from __future__ import annotations

import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, cast

from ....contracts.json import (
    JSONValue,
    expect_int,
    expect_str,
    is_object_mapping,
)
from ....identity.runtime import (
    WINDOWS_RUNTIME_DIR_NAME,
    WINDOWS_RUNTIME_EXE_NAME,
)
from ....identity.runtime import (
    WINDOWS_RUNTIME_IDENTITY_FILENAME as WEB_RUNTIME_IDENTITY_FILENAME,
)
from ....identity.runtime import (
    WINDOWS_RUNTIME_KIND as WEB_RUNTIME_KIND,
)
from ....native.abi import supported_bridge_abi
from .file_operations import sha256_file as _sha256_file
from .metadata import CURRENT_WEB_PROTOCOL, normalized_package_member, parse_package_metadata, validate_runtime_release

# INTENTIONAL_PLATFORM_BOUNDARY: Keep identity parsing beside each platform's
# fields and error type so Windows and macOS package contracts can evolve independently.
WINDOWS_RUNTIME_KIND: Final = WEB_RUNTIME_KIND
WINDOWS_RUNTIME_SCHEMA_VERSION: Final = 1
WINDOWS_RUNTIME_PLATFORM: Final = "windows"
WINDOWS_RUNTIME_ARCH: Final = "x64"
WINDOWS_HELPER_DIR_NAME: Final = WINDOWS_RUNTIME_DIR_NAME
WINDOWS_HELPER_EXE_NAME: Final = WINDOWS_RUNTIME_EXE_NAME
WINDOWS_HELPER_DLL_NAME: Final = "NexusWebUIRuntime.dll"
WINDOWS_RUNTIME_IDENTITY_FILENAME: Final = WEB_RUNTIME_IDENTITY_FILENAME
WINDOWS_RUNTIME_LICENSE_DIR: Final = "licenses"
WINDOWS_RUNTIME_LICENSE_FILE: Final = "LICENSE.txt"
WINDOWS_RUNTIME_CREDITS_FILE: Final = "CREDITS.html"
WINDOWS_RUNTIME_NOTICE_FILE: Final = "WINDOWS_THIRD_PARTY_NOTICES.txt"
WINDOWS_RUNTIME_COMPONENTS_FILE: Final = "WINDOWS_RUNTIME_COMPONENTS.json"
WINDOWS_RUNTIME_DXC_LICENSE_FILE: Final = "DIRECTX_SHADER_COMPILER_LICENSE.txt"
WINDOWS_RUNTIME_DXC_NOTICES_FILE: Final = "DIRECTX_SHADER_COMPILER_THIRD_PARTY_NOTICES.txt"

WINDOWS_RUNTIME_START_ENTRIES: Final[tuple[str, ...]] = (
    WINDOWS_HELPER_EXE_NAME,
    WINDOWS_HELPER_DLL_NAME,
    "libcef.dll",
)
WINDOWS_RUNTIME_REQUIRED_ENTRIES: Final[tuple[str, ...]] = (
    *WINDOWS_RUNTIME_START_ENTRIES,
    "icudtl.dat",
    "resources.pak",
    "v8_context_snapshot.bin",
    "locales",
    "chrome_100_percent.pak",
    "chrome_200_percent.pak",
    "chrome_elf.dll",
    "d3dcompiler_47.dll",
    "dxcompiler.dll",
    "dxil.dll",
    "vk_swiftshader.dll",
    "vk_swiftshader_icd.json",
    "vulkan-1.dll",
    f"{WINDOWS_RUNTIME_LICENSE_DIR}/{WINDOWS_RUNTIME_LICENSE_FILE}",
    f"{WINDOWS_RUNTIME_LICENSE_DIR}/{WINDOWS_RUNTIME_CREDITS_FILE}",
    f"{WINDOWS_RUNTIME_LICENSE_DIR}/{WINDOWS_RUNTIME_NOTICE_FILE}",
    f"{WINDOWS_RUNTIME_LICENSE_DIR}/{WINDOWS_RUNTIME_COMPONENTS_FILE}",
    f"{WINDOWS_RUNTIME_LICENSE_DIR}/{WINDOWS_RUNTIME_DXC_LICENSE_FILE}",
    f"{WINDOWS_RUNTIME_LICENSE_DIR}/{WINDOWS_RUNTIME_DXC_NOTICES_FILE}",
)
_CEF_150_REQUIRED_ENTRIES: Final = (*WINDOWS_RUNTIME_REQUIRED_ENTRIES, "libEGL.dll", "libGLESv2.dll")
# These binaries are covered by explicit digest checks and identity validation.
# Runtime discovery disables payload hashing; maintenance uses deep validation.
WINDOWS_RUNTIME_HASH_CHECK_ENTRIES: Final = WINDOWS_RUNTIME_START_ENTRIES


def current_windows_bridge_abi() -> int:
    """Return the current Windows native bridge ABI expected by Web."""

    return supported_bridge_abi(WINDOWS_RUNTIME_PLATFORM, WINDOWS_RUNTIME_ARCH)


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
        "cef_version",
        "chromium_version",
        "web_protocol",
        "bridge_abi",
        "helper_executable",
        "required_entries",
        "file_sha256",
        "built_from_commit",
        "built_at_utc",
    }
)


class WindowsRuntimeIdentityError(ValueError):
    """Raised when a Windows runtime identity card is missing or invalid."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class WindowsRuntimeIdentityExpectation:
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int


@dataclass(frozen=True, slots=True)
class WindowsRuntimeIdentity:
    schema_version: int
    status: str
    kind: str
    platform: str
    arch: str
    nexus_web_ui_version: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int
    helper_executable: str
    required_entries: tuple[str, ...]
    file_sha256: tuple[tuple[str, str], ...]
    built_from_commit: str
    built_at_utc: str


def expected_windows_runtime_identity() -> WindowsRuntimeIdentityExpectation:
    """Return the current identity-card expectations from source metadata."""

    from ....cef.version_config import WINDOWS_CEF_PLATFORM_KEY, load_cef_build_config

    cef_config = load_cef_build_config(WINDOWS_CEF_PLATFORM_KEY)
    return WindowsRuntimeIdentityExpectation(
        cef_version=cef_config.cef_version,
        chromium_version=cef_config.chromium_version,
        web_protocol=CURRENT_WEB_PROTOCOL,
        bridge_abi=current_windows_bridge_abi(),
    )


def runtime_identity_path(package_root: Path) -> Path:
    """Return the identity-card path below a Windows helper package root."""

    return package_root / WINDOWS_RUNTIME_IDENTITY_FILENAME


def create_windows_runtime_identity_payload(
    *,
    nexus_web_ui_version: str,
    file_sha256: Mapping[str, str],
    built_from_commit: str,
    built_at_utc: str,
    expectation: WindowsRuntimeIdentityExpectation | None = None,
) -> dict[str, JSONValue]:
    """Create the JSON payload written by the Windows runtime package script."""

    expected = expected_windows_runtime_identity() if expectation is None else expectation
    return {
        "arch": WINDOWS_RUNTIME_ARCH,
        "bridge_abi": expected.bridge_abi,
        "built_at_utc": built_at_utc,
        "built_from_commit": built_from_commit,
        "cef_version": expected.cef_version,
        "chromium_version": expected.chromium_version,
        "file_sha256": dict(sorted(file_sha256.items())),
        "helper_executable": WINDOWS_HELPER_EXE_NAME,
        "kind": WINDOWS_RUNTIME_KIND,
        "nexus_web_ui_version": nexus_web_ui_version,
        "platform": WINDOWS_RUNTIME_PLATFORM,
        "required_entries": list(
            _CEF_150_REQUIRED_ENTRIES if expected.cef_version.startswith("150.") else WINDOWS_RUNTIME_REQUIRED_ENTRIES
        ),
        "schema_version": WINDOWS_RUNTIME_SCHEMA_VERSION,
        "status": _READY_STATUS,
        "web_protocol": expected.web_protocol,
    }


def _expect_str(payload: Mapping[str, object], key: str) -> str:
    return expect_str(
        payload,
        key,
        error=lambda field: WindowsRuntimeIdentityError(
            "invalid", f"Windows runtime identity field {field!r} must be a non-empty string"
        ),
    )


def _expect_int(payload: Mapping[str, object], key: str) -> int:
    return expect_int(
        payload,
        key,
        error=lambda field: WindowsRuntimeIdentityError(
            "invalid", f"Windows runtime identity field {field!r} must be an integer"
        ),
    )


def _normalize_identity_relative_path(raw_path: str, key: str) -> str:
    normalized = normalized_package_member(raw_path)
    if normalized is None:
        raise WindowsRuntimeIdentityError("invalid", f"Windows runtime identity field {key!r} contains an invalid path")
    return normalized


def _expect_string_list(payload: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise WindowsRuntimeIdentityError("invalid", f"Windows runtime identity field {key!r} must be a string list")
    entries: list[str] = []
    seen: set[str] = set()
    for item in cast(list[object], value):
        if not isinstance(item, str) or not item:
            raise WindowsRuntimeIdentityError(
                "invalid", f"Windows runtime identity field {key!r} contains an invalid path"
            )
        normalized = _normalize_identity_relative_path(item, key)
        if normalized in seen:
            raise WindowsRuntimeIdentityError("invalid", f"Windows runtime identity field {key!r} contains duplicates")
        seen.add(normalized)
        entries.append(normalized)
    return tuple(entries)


def _expect_sha_mapping(payload: Mapping[str, object], key: str) -> tuple[tuple[str, str], ...]:
    value = payload.get(key)
    if not is_object_mapping(value):
        raise WindowsRuntimeIdentityError("invalid", f"Windows runtime identity field {key!r} must be an object")
    hashes: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_name, raw_sha in value.items():
        if not isinstance(raw_name, str) or not raw_name:
            raise WindowsRuntimeIdentityError(
                "invalid", f"Windows runtime identity field {key!r} contains an invalid path"
            )
        # SHA-256 hex digest is always exactly 64 lowercase hex characters;
        # reject anything that doesn't match to avoid accepting truncated hashes.
        if not isinstance(raw_sha, str) or len(raw_sha) != 64 or any(char not in _HEX_DIGITS for char in raw_sha):
            raise WindowsRuntimeIdentityError(
                "invalid", f"Windows runtime identity field {key!r} contains an invalid sha256"
            )
        normalized = _normalize_identity_relative_path(raw_name, key)
        if normalized in seen:
            raise WindowsRuntimeIdentityError("invalid", f"Windows runtime identity field {key!r} contains duplicates")
        seen.add(normalized)
        hashes.append((normalized, raw_sha.lower()))
    return tuple(sorted(hashes))


def _require_identity_match(matches: bool, code: str, message: str) -> None:
    if not matches:
        raise WindowsRuntimeIdentityError(code, message)


def _validate_identity_coverage(identity: WindowsRuntimeIdentity) -> None:
    minimum = WINDOWS_RUNTIME_START_ENTRIES
    if identity.cef_version.startswith("150."):
        minimum = _CEF_150_REQUIRED_ENTRIES
    elif identity.cef_version.startswith("154."):
        minimum = WINDOWS_RUNTIME_REQUIRED_ENTRIES
    missing_entries = tuple(required for required in minimum if required not in identity.required_entries)
    if missing_entries:
        raise WindowsRuntimeIdentityError(
            "corrupt", f"Windows runtime identity is missing required entry {missing_entries[0]!r}."
        )
    hashes = dict(identity.file_sha256)
    missing_hashes = tuple(required for required in WINDOWS_RUNTIME_HASH_CHECK_ENTRIES if required not in hashes)
    if missing_hashes:
        raise WindowsRuntimeIdentityError(
            "corrupt", f"Windows runtime identity is missing sha256 for {missing_hashes[0]!r}."
        )


def _validate_identity_semantics(
    identity: WindowsRuntimeIdentity,
    expectation: WindowsRuntimeIdentityExpectation,
) -> None:
    _require_identity_match(
        identity.schema_version == WINDOWS_RUNTIME_SCHEMA_VERSION,
        "upgrade_required",
        "Windows runtime identity schema_version is not supported.",
    )
    _require_identity_match(
        identity.status == _READY_STATUS,
        "upgrade_required",
        "Windows runtime identity status is not ready.",
    )
    _require_identity_match(
        identity.kind == WINDOWS_RUNTIME_KIND,
        "incompatible",
        "Windows runtime identity kind is not a Nexus UI Web runtime package.",
    )
    _require_identity_match(
        identity.platform == WINDOWS_RUNTIME_PLATFORM and identity.arch == WINDOWS_RUNTIME_ARCH,
        "platform_mismatch",
        "Windows runtime identity platform or arch does not match this host.",
    )
    for matches, message in (
        (
            identity.cef_version == expectation.cef_version,
            "Windows runtime identity CEF version does not match Nexus UI Web.",
        ),
        (
            identity.chromium_version == expectation.chromium_version,
            "Windows runtime identity Chromium version does not match Nexus UI Web.",
        ),
        (
            identity.web_protocol == expectation.web_protocol,
            "Windows runtime identity Web protocol does not match Nexus UI Web.",
        ),
        (
            identity.bridge_abi == expectation.bridge_abi,
            "Windows runtime identity bridge ABI does not match Nexus UI Web.",
        ),
    ):
        _require_identity_match(matches, "upgrade_required", message)
    _require_identity_match(
        identity.helper_executable == WINDOWS_HELPER_EXE_NAME,
        "incompatible",
        "Windows runtime identity helper executable is unexpected.",
    )
    _validate_identity_coverage(identity)


def parse_windows_runtime_identity_payload(
    payload: Mapping[str, object],
    expectation: WindowsRuntimeIdentityExpectation | Literal["installed"] | None = None,
) -> WindowsRuntimeIdentity:
    """Parse and validate an identity-card mapping."""

    unknown_keys = tuple(key for key in payload if key not in _IDENTITY_KEYS)
    if unknown_keys:
        raise WindowsRuntimeIdentityError(
            "invalid", f"Windows runtime identity contains unknown fields: {unknown_keys!r}"
        )
    identity = WindowsRuntimeIdentity(
        schema_version=_expect_int(payload, "schema_version"),
        status=_expect_str(payload, "status"),
        kind=_expect_str(payload, "kind"),
        platform=_expect_str(payload, "platform"),
        arch=_expect_str(payload, "arch"),
        nexus_web_ui_version=_expect_str(payload, "nexus_web_ui_version"),
        cef_version=_expect_str(payload, "cef_version"),
        chromium_version=_expect_str(payload, "chromium_version"),
        web_protocol=_expect_int(payload, "web_protocol"),
        bridge_abi=_expect_int(payload, "bridge_abi"),
        helper_executable=_expect_str(payload, "helper_executable"),
        required_entries=_expect_string_list(payload, "required_entries"),
        file_sha256=_expect_sha_mapping(payload, "file_sha256"),
        built_from_commit=_expect_str(payload, "built_from_commit"),
        built_at_utc=_expect_str(payload, "built_at_utc"),
    )
    if expectation is None or expectation == "installed":
        # Repair can inspect another host's installation without authorizing it to run.
        _, separator, chromium = identity.cef_version.rpartition("+chromium-")
        if separator and chromium != identity.chromium_version:
            raise WindowsRuntimeIdentityError("invalid", "CEF and Chromium facts disagree in the identity card.")
        expectation = WindowsRuntimeIdentityExpectation(
            identity.cef_version,
            identity.chromium_version,
            identity.web_protocol if expectation == "installed" else CURRENT_WEB_PROTOCOL,
            identity.bridge_abi if expectation == "installed" else current_windows_bridge_abi(),
        )
    _validate_identity_semantics(identity, expectation)
    return identity


def load_windows_runtime_identity(
    path: Path, *, expectation: WindowsRuntimeIdentityExpectation | Literal["installed"] | None = None
) -> WindowsRuntimeIdentity:
    """Load and validate the Windows Nexus UI Web runtime identity card."""

    if not path.is_file():
        raise WindowsRuntimeIdentityError("missing", f"Windows runtime identity card is missing: {path}")
    try:
        payload = parse_package_metadata(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise WindowsRuntimeIdentityError(
            "invalid", f"Windows runtime identity card cannot be read: {path}: {exc}"
        ) from exc
    return parse_windows_runtime_identity_payload(payload, expectation)


def validate_windows_runtime_package(
    package_root: Path,
    identity: WindowsRuntimeIdentity,
    *,
    verify_hashes: bool = False,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Check required files, with optional key-file hash verification."""

    for relative_path in identity.required_entries:
        if check_control is not None:
            check_control()
        required = package_root / Path(relative_path)
        if not required.exists():
            raise WindowsRuntimeIdentityError(
                "corrupt", f"Windows runtime package is missing required entry: {required}"
            )
    try:
        validate_runtime_release(package_root, "windows", dict(identity.file_sha256), deep=verify_hashes)
    except (OSError, ValueError) as exc:
        raise WindowsRuntimeIdentityError("corrupt", str(exc)) from exc
    if not verify_hashes:
        return
    hashes = dict(identity.file_sha256)
    for relative_path in WINDOWS_RUNTIME_HASH_CHECK_ENTRIES:
        expected_hash = hashes[relative_path]
        actual_hash = _sha256_file(package_root / Path(relative_path), check_control=check_control)
        if actual_hash != expected_hash:
            raise WindowsRuntimeIdentityError("corrupt", f"Windows runtime package hash mismatch: {relative_path}")


def _is_link_or_reparse_point(path: Path) -> bool:
    info = path.stat(follow_symlinks=False)
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse_point)


def validate_windows_runtime_package_deep(
    package_root: Path,
    identity: WindowsRuntimeIdentity,
    *,
    check_control: Callable[[], None] | None = None,
) -> None:
    """Verify the exact package file set and every identity-card digest.

    This is intentionally reserved for build, install and publication paths.
    Runtime discovery checks lightweight identities and required entries without
    hashing native or CEF payloads.
    """

    validate_windows_runtime_package(
        package_root,
        identity,
        verify_hashes=False,
        check_control=check_control,
    )
    actual_files: set[str] = set()
    try:
        if _is_link_or_reparse_point(package_root):
            raise WindowsRuntimeIdentityError("corrupt", "Windows runtime package root is a link or reparse point")
        for path in package_root.rglob("*"):
            if check_control is not None:
                check_control()
            if _is_link_or_reparse_point(path):
                relative = path.relative_to(package_root).as_posix()
                raise WindowsRuntimeIdentityError(
                    "corrupt", f"Windows runtime package contains a link or reparse point: {relative}"
                )
            if not path.is_file():
                continue
            relative = path.relative_to(package_root).as_posix()
            if relative != WINDOWS_RUNTIME_IDENTITY_FILENAME:
                actual_files.add(relative)
    except OSError as exc:
        raise WindowsRuntimeIdentityError(
            "corrupt", f"Windows runtime package cannot be enumerated: {package_root}"
        ) from exc

    hashes = dict(identity.file_sha256)
    expected_files = set(hashes)
    missing = sorted(expected_files - actual_files)
    if missing:
        raise WindowsRuntimeIdentityError("corrupt", f"Windows runtime package is missing hashed file: {missing[0]}")
    unexpected = sorted(actual_files - expected_files)
    if unexpected:
        raise WindowsRuntimeIdentityError("corrupt", f"Windows runtime package contains unhashed file: {unexpected[0]}")
    for relative_path in sorted(expected_files):
        if _sha256_file(package_root / Path(relative_path), check_control=check_control) != hashes[relative_path]:
            raise WindowsRuntimeIdentityError("corrupt", f"Windows runtime package hash mismatch: {relative_path}")


if TYPE_CHECKING:
    from ....cef.version_config import WINDOWS_CHROMIUM_VERSION as WINDOWS_CHROMIUM_VERSION


def __getattr__(name: str) -> str:
    if name == "WINDOWS_CHROMIUM_VERSION":
        return expected_windows_runtime_identity().chromium_version
    raise AttributeError(name)


__all__ = [
    "WINDOWS_CHROMIUM_VERSION",
    "WINDOWS_HELPER_DIR_NAME",
    "WINDOWS_HELPER_EXE_NAME",
    "WINDOWS_RUNTIME_ARCH",
    "WINDOWS_RUNTIME_CREDITS_FILE",
    "WINDOWS_RUNTIME_COMPONENTS_FILE",
    "WINDOWS_RUNTIME_DXC_LICENSE_FILE",
    "WINDOWS_RUNTIME_DXC_NOTICES_FILE",
    "WINDOWS_RUNTIME_HASH_CHECK_ENTRIES",
    "WINDOWS_RUNTIME_IDENTITY_FILENAME",
    "WINDOWS_RUNTIME_KIND",
    "WINDOWS_RUNTIME_LICENSE_DIR",
    "WINDOWS_RUNTIME_LICENSE_FILE",
    "WINDOWS_RUNTIME_NOTICE_FILE",
    "WINDOWS_RUNTIME_PLATFORM",
    "WINDOWS_RUNTIME_REQUIRED_ENTRIES",
    "WINDOWS_RUNTIME_SCHEMA_VERSION",
    "WindowsRuntimeIdentity",
    "WindowsRuntimeIdentityError",
    "WindowsRuntimeIdentityExpectation",
    "create_windows_runtime_identity_payload",
    "current_windows_bridge_abi",
    "expected_windows_runtime_identity",
    "load_windows_runtime_identity",
    "parse_windows_runtime_identity_payload",
    "runtime_identity_path",
    "validate_windows_runtime_package",
    "validate_windows_runtime_package_deep",
]
