"""Strict identity proof for one Windows Helper build."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast

from .file_operations import sha256_file
from .windows import WINDOWS_HELPER_DLL_NAME, WINDOWS_HELPER_EXE_NAME

WINDOWS_BUILD_PROOF_FILENAME: Final = "nexus_web_ui_runtime_build_proof.json"
WINDOWS_BUILD_PROOF_SCHEMA_VERSION: Final = 3
ConfigName = Literal["Debug", "Release"]
_PROOF_KEYS: Final = frozenset(
    {
        "schema_version",
        "platform",
        "arch",
        "config",
        "build_id",
        "source_identity",
        "source_manifest_sha256",
        "native_inputs_sha256",
        "framework_version",
        "external_inputs_sha256",
        "cef_input_identity",
        "helper_sha256",
        "helper_library_sha256",
        "built_at_utc",
    }
)


class WindowsBuildProofError(ValueError):
    """The build proof is missing, malformed, or detached from its Helper."""


@dataclass(frozen=True, slots=True)
class WindowsBuildProof:
    schema_version: int
    platform: str
    arch: str
    config: str
    build_id: str
    source_identity: str
    source_manifest_sha256: str
    native_inputs_sha256: str
    framework_version: str
    external_inputs_sha256: str
    cef_input_identity: str
    helper_sha256: str
    helper_library_sha256: str
    built_at_utc: str


def load_windows_build_proof(path: Path, *, helper_path: Path | None = None) -> WindowsBuildProof:
    """Load a strict proof and optionally verify the Helper hash it names."""

    payload = _read_json_object(path)
    if frozenset(payload) != _PROOF_KEYS:
        raise WindowsBuildProofError("Windows build proof fields are invalid.")
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int or schema_version != WINDOWS_BUILD_PROOF_SCHEMA_VERSION:
        raise WindowsBuildProofError("Windows build proof schema_version is not supported.")
    proof = WindowsBuildProof(
        schema_version=cast(int, schema_version),
        platform=_required_string(payload, "platform"),
        arch=_required_string(payload, "arch"),
        config=_required_string(payload, "config"),
        build_id=_required_string(payload, "build_id"),
        source_identity=_required_string(payload, "source_identity"),
        source_manifest_sha256=_required_sha256(payload, "source_manifest_sha256"),
        native_inputs_sha256=_required_sha256(payload, "native_inputs_sha256"),
        framework_version=_required_string(payload, "framework_version"),
        external_inputs_sha256=_required_sha256(payload, "external_inputs_sha256"),
        cef_input_identity=_required_string(payload, "cef_input_identity"),
        helper_sha256=_required_sha256(payload, "helper_sha256"),
        helper_library_sha256=_required_sha256(payload, "helper_library_sha256"),
        built_at_utc=_required_string(payload, "built_at_utc"),
    )
    if proof.platform != "windows" or proof.arch != "x64" or proof.config not in {"Debug", "Release"}:
        raise WindowsBuildProofError("Windows build proof target is invalid.")
    expected_build_id = windows_build_id(
        source_identity=proof.source_identity,
        source_manifest_sha256=proof.source_manifest_sha256,
        native_inputs_sha256=proof.native_inputs_sha256,
        framework_version=proof.framework_version,
        external_inputs_sha256=proof.external_inputs_sha256,
        helper_sha256=proof.helper_sha256,
        helper_library_sha256=proof.helper_library_sha256,
        config=cast(ConfigName, proof.config),
        built_at_utc=proof.built_at_utc,
    )
    if proof.build_id != expected_build_id:
        raise WindowsBuildProofError("Windows build proof build_id does not match its inputs.")
    if helper_path is not None:
        if not helper_path.is_file() or sha256_file(helper_path) != proof.helper_sha256:
            raise WindowsBuildProofError("Windows build proof does not match the Helper executable.")
        library_path = helper_path.parent / WINDOWS_HELPER_DLL_NAME
        if not library_path.is_file() or sha256_file(library_path) != proof.helper_library_sha256:
            raise WindowsBuildProofError("Windows build proof does not match the Helper library.")
    return proof


def validate_windows_runtime_build_proof(package_root: Path) -> WindowsBuildProof:
    """Deep-verify the proof installed beside one Windows Helper."""

    return load_windows_build_proof(
        package_root / WINDOWS_BUILD_PROOF_FILENAME,
        helper_path=package_root / WINDOWS_HELPER_EXE_NAME,
    )


def validate_windows_runtime_build_proof_identity(
    package_root: Path,
    *,
    source_identity: str,
    built_at_utc: str,
    framework_version: str,
    cef_version: str | None = None,
) -> WindowsBuildProof:
    """Deep-verify a proof and its runtime identity-card fields."""

    proof = validate_windows_runtime_build_proof(package_root)
    if (
        proof.source_identity != source_identity
        or proof.built_at_utc != built_at_utc
        or proof.framework_version != framework_version
        or (cef_version is not None and proof.cef_input_identity.rpartition("+sha256:")[0] != cef_version)
    ):
        raise WindowsBuildProofError("Windows build proof does not match the runtime identity card.")
    return proof


def windows_build_id(
    *,
    source_identity: str,
    source_manifest_sha256: str,
    native_inputs_sha256: str,
    framework_version: str,
    external_inputs_sha256: str,
    helper_sha256: str,
    helper_library_sha256: str,
    config: ConfigName,
    built_at_utc: str,
) -> str:
    """Return the immutable short identity for one frozen build tuple."""

    digest = hashlib.sha256()
    for value in (
        source_identity,
        source_manifest_sha256,
        native_inputs_sha256,
        framework_version,
        external_inputs_sha256,
        helper_sha256,
        helper_library_sha256,
        config,
        built_at_utc,
    ):
        digest.update(value.encode("utf-8"))
        digest.update(b"\0")
    return f"windows-x64-{digest.hexdigest()[:24]}"


def _read_json_object(path: Path) -> dict[str, object]:
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_strict_pairs)
    except (OSError, json.JSONDecodeError) as exc:
        raise WindowsBuildProofError(f"Cannot read Windows build proof: {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise WindowsBuildProofError("Windows build proof must be a JSON object.")
    return cast(dict[str, object], raw)


def _strict_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise WindowsBuildProofError(f"Windows build proof contains duplicate field: {key}")
        payload[key] = value
    return payload


def _required_string(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value or "\0" in value:
        raise WindowsBuildProofError(f"Windows build proof field {key!r} is invalid.")
    return value


def _required_sha256(payload: dict[str, object], key: str) -> str:
    value = _required_string(payload, key)
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise WindowsBuildProofError(f"Windows build proof field {key!r} is not lowercase SHA-256.")
    return value


__all__ = [
    "WINDOWS_BUILD_PROOF_FILENAME",
    "WindowsBuildProof",
    "WindowsBuildProofError",
    "load_windows_build_proof",
    "validate_windows_runtime_build_proof",
    "validate_windows_runtime_build_proof_identity",
    "windows_build_id",
]
