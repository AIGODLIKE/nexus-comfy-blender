"""Portable macOS build provenance sealed by the application's code signature."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from ....contracts.json import JSONValue, is_object_mapping, stable_json_file_text
from ....native.abi import expected_bridge_filename
from .file_operations import sha256_file

if TYPE_CHECKING:
    from .macos_identity import MacOSRuntimeIdentity

NATIVE_PROOF_FILENAME = "nexus_web_ui_native_build_proof.json"
PACKAGE_PROOF_FILENAME = "nexus_macos_build_inputs.json"
_NATIVE_KEYS = frozenset(
    {
        "schema_version",
        "platform",
        "arch",
        "target",
        "config",
        "build_id",
        "source_identity",
        "source_manifest_sha256",
        "framework_version",
        "native_inputs_sha256",
        "external_inputs_sha256",
        "built_at_utc",
        "cef_version",
        "chromium_version",
        "web_protocol",
        "bridge_abi",
        "artifacts_before_signing",
    }
)
_PACKAGE_KEYS = frozenset(
    {
        "schema_version",
        "platform",
        "arch",
        "native_build_id",
        "bridge_build_proof",
        "package_inputs_sha256",
        "external_materials_sha256",
        "verification_inputs_sha256",
        "signing_identity",
    }
)


class MacOSBuildProofError(ValueError):
    """A proof is missing, malformed or inconsistent with its runtime."""


@dataclass(frozen=True, slots=True)
class MacOSNativeBuildProof:
    target: str
    config: str
    build_id: str
    source_identity: str
    source_manifest_sha256: str
    framework_version: str
    native_inputs_sha256: str
    external_inputs_sha256: str
    built_at_utc: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int
    artifacts_before_signing: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class MacOSPackageBuildProof:
    native_build_id: str
    bridge: MacOSNativeBuildProof
    package_inputs_sha256: str
    external_materials_sha256: str
    verification_inputs_sha256: str
    signing_identity: str


def proof_path(app: Path, name: str = NATIVE_PROOF_FILENAME) -> Path:
    return app / "Contents" / "Resources" / name


def native_proof_payload(proof: MacOSNativeBuildProof) -> dict[str, JSONValue]:
    return {
        "schema_version": 1,
        "platform": "macos",
        "arch": "arm64",
        "target": proof.target,
        "config": proof.config,
        "build_id": proof.build_id,
        "source_identity": proof.source_identity,
        "source_manifest_sha256": proof.source_manifest_sha256,
        "framework_version": proof.framework_version,
        "native_inputs_sha256": proof.native_inputs_sha256,
        "external_inputs_sha256": proof.external_inputs_sha256,
        "built_at_utc": proof.built_at_utc,
        "cef_version": proof.cef_version,
        "chromium_version": proof.chromium_version,
        "web_protocol": proof.web_protocol,
        "bridge_abi": proof.bridge_abi,
        "artifacts_before_signing": dict(proof.artifacts_before_signing),
    }


def native_build_id(payload: dict[str, JSONValue]) -> str:
    content = {key: value for key, value in payload.items() if key != "build_id"}
    return "macos-arm64-" + hashlib.sha256(stable_json_file_text(content).encode()).hexdigest()[:24]


def _text(payload: dict[str, JSONValue], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value or "\0" in value:
        raise MacOSBuildProofError(f"macOS build proof field {key!r} is invalid.")
    return value


def _sha(payload: dict[str, JSONValue], key: str) -> str:
    value = _text(payload, key)
    if re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise MacOSBuildProofError(f"macOS build proof field {key!r} is not SHA-256.")
    return value


def _positive_int(payload: dict[str, JSONValue], key: str) -> int:
    value = payload.get(key)
    if type(value) is not int or value < 1:
        raise MacOSBuildProofError(f"macOS build proof field {key!r} must be a positive integer.")
    return value


def _pairs(pairs: list[tuple[str, JSONValue]]) -> dict[str, JSONValue]:
    result: dict[str, JSONValue] = {}
    for key, value in pairs:
        if key in result:
            raise MacOSBuildProofError(f"macOS build proof contains duplicate field: {key}")
        result[key] = value
    return result


def parse_proof_object(text: str) -> dict[str, JSONValue]:
    try:
        raw: object = json.loads(text, object_pairs_hook=_pairs)
    except json.JSONDecodeError as exc:
        raise MacOSBuildProofError("Cannot parse macOS build proof.") from exc
    if not is_object_mapping(raw):
        raise MacOSBuildProofError("macOS build proof must be an object.")
    return cast(dict[str, JSONValue], raw)


def read_proof_object(path: Path) -> dict[str, JSONValue]:
    try:
        return parse_proof_object(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise MacOSBuildProofError(f"Cannot read macOS build proof: {path}") from exc


def _original_artifacts(raw_artifacts: JSONValue) -> dict[str, JSONValue]:
    if not is_object_mapping(raw_artifacts) or not raw_artifacts:
        raise MacOSBuildProofError("macOS native build proof has no original artifacts.")
    artifacts = cast(dict[str, JSONValue], raw_artifacts)
    for name in artifacts:
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or ":" in name
            or path.as_posix() != name
            or name == "."
        ):
            raise MacOSBuildProofError("macOS native build proof artifact path is invalid.")
        _sha(artifacts, name)
    return artifacts


def parse_native_build_proof(payload: dict[str, JSONValue]) -> MacOSNativeBuildProof:
    if (
        frozenset(payload) != _NATIVE_KEYS
        or type(payload.get("schema_version")) is not int
        or payload["schema_version"] != 1
    ):
        raise MacOSBuildProofError("macOS native build proof fields or schema are invalid; rebuild required.")
    if payload["platform"] != "macos" or payload["arch"] != "arm64":
        raise MacOSBuildProofError("macOS native build proof target is invalid.")
    target, config = _text(payload, "target"), _text(payload, "config")
    if (
        (target == "runtime" and config not in {"Debug", "Release"})
        or (target != "runtime" and target != config)
        or target not in {"runtime", "bridge", "broker"}
    ):
        raise MacOSBuildProofError("macOS native build proof configuration is invalid.")
    source = _text(payload, "source_identity")
    manifest = _sha(payload, "source_manifest_sha256")
    if re.fullmatch(r"(?:[0-9a-f]{40}|archive)\+sha256:" + manifest, source) is None:
        raise MacOSBuildProofError("macOS native build proof source identity is invalid.")
    artifacts = _original_artifacts(payload["artifacts_before_signing"])
    if _text(payload, "build_id") != native_build_id(payload):
        raise MacOSBuildProofError("macOS native build proof build_id does not match its inputs.")
    return MacOSNativeBuildProof(
        target,
        config,
        _text(payload, "build_id"),
        source,
        manifest,
        _text(payload, "framework_version"),
        _sha(payload, "native_inputs_sha256"),
        _sha(payload, "external_inputs_sha256"),
        _text(payload, "built_at_utc"),
        _text(payload, "cef_version"),
        _text(payload, "chromium_version"),
        _positive_int(payload, "web_protocol"),
        _positive_int(payload, "bridge_abi"),
        tuple((name, _sha(artifacts, name)) for name in sorted(artifacts)),
    )


def load_native_build_proof(path: Path, *, artifacts_root: Path | None = None) -> MacOSNativeBuildProof:
    proof = parse_native_build_proof(read_proof_object(path))
    if artifacts_root is not None:
        for name, digest in proof.artifacts_before_signing:
            path = artifacts_root / name
            if not path.is_file() or sha256_file(path) != digest:
                raise MacOSBuildProofError(f"macOS original build artifact changed: {name}")
    return proof


def load_package_build_proof(app: Path) -> MacOSPackageBuildProof:
    return parse_package_build_proof(read_proof_object(proof_path(app, PACKAGE_PROOF_FILENAME)))


def parse_package_build_proof(payload: dict[str, JSONValue]) -> MacOSPackageBuildProof:
    if (
        frozenset(payload) != _PACKAGE_KEYS
        or type(payload.get("schema_version")) is not int
        or payload["schema_version"] != 2
    ):
        raise MacOSBuildProofError("macOS package build proof fields or schema are invalid.")
    bridge = payload["bridge_build_proof"]
    if payload["platform"] != "macos" or payload["arch"] != "arm64" or not is_object_mapping(bridge):
        raise MacOSBuildProofError("macOS package build proof target or bridge proof is invalid.")
    signer = _text(payload, "signing_identity")
    if re.fullmatch(r"[0-9A-Fa-f]{40}", signer) is None:
        raise MacOSBuildProofError("macOS package build proof signing identity is invalid.")
    return MacOSPackageBuildProof(
        _text(payload, "native_build_id"),
        parse_native_build_proof(cast(dict[str, JSONValue], bridge)),
        _sha(payload, "package_inputs_sha256"),
        _sha(payload, "external_materials_sha256"),
        _sha(payload, "verification_inputs_sha256"),
        signer.upper(),
    )


def validate_macos_build_proofs(app: Path, identity: MacOSRuntimeIdentity) -> MacOSNativeBuildProof:
    from .macos_identity import MACOS_CEF_FRAMEWORK_EXECUTABLE, MACOS_REQUIRED_EXECUTABLES

    native = load_native_build_proof(proof_path(app))
    package = load_package_build_proof(app)
    expected = (identity.built_from_commit, identity.built_at_utc, identity.nexus_web_ui_version, identity.build_kind)
    actual = (native.source_identity, native.built_at_utc, native.framework_version, native.config.lower())
    required = {"/".join(parts) for parts in (*MACOS_REQUIRED_EXECUTABLES, MACOS_CEF_FRAMEWORK_EXECUTABLE)}
    if native.target != "runtime" or actual != expected or set(dict(native.artifacts_before_signing)) != required:
        raise MacOSBuildProofError(
            "macOS native build proof does not match the original runtime identity or artifacts."
        )
    if package.native_build_id != native.build_id or package.bridge.target != "bridge":
        raise MacOSBuildProofError("macOS package build proof does not match its native build.")
    if set(dict(package.bridge.artifacts_before_signing)) != {expected_bridge_filename("macos", "arm64")}:
        raise MacOSBuildProofError("macOS package bridge proof names unexpected artifacts.")
    if (native.cef_version, native.chromium_version, native.web_protocol, native.bridge_abi) != (
        identity.cef_version,
        identity.chromium_version,
        identity.web_protocol,
        identity.bridge_abi,
    ):
        raise MacOSBuildProofError("macOS build proof compatibility does not match the runtime identity.")
    # The independent bridge does not link CEF or implement the helper protocol.
    # Its historical build metadata stays immutable across compatible reuse.
    if package.bridge.bridge_abi != identity.bridge_abi:
        raise MacOSBuildProofError("macOS bridge build proof ABI does not match the runtime identity.")
    return native


def verify_macos_build_signature(app: Path) -> None:
    """Verify the sealed application and the public certificate recorded in its proof."""
    verify_signed_code(app)


def verify_signed_code(app: Path, expected: str | None = None) -> None:
    """Check an existing code signature against its recorded public certificate."""
    try:
        subprocess.run(
            ("/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)),
            check=True,
            capture_output=True,
            text=True,
        )
        if expected is None:
            expected = load_package_build_proof(app).signing_identity
        with tempfile.TemporaryDirectory(prefix="nexus-code-certificate-") as temporary:
            prefix = Path(temporary) / "certificate"
            subprocess.run(
                ("/usr/bin/codesign", "-d", f"--extract-certificates={prefix}", str(app)),
                check=True,
                capture_output=True,
                text=True,
            )
            actual = hashlib.sha1(Path(str(prefix) + "0").read_bytes()).hexdigest().upper()
        if actual != expected:
            raise MacOSBuildProofError("macOS signature certificate does not match the package build proof.")
    except (OSError, subprocess.SubprocessError) as exc:
        raise MacOSBuildProofError(f"macOS codesign verification failed: {exc}") from exc
