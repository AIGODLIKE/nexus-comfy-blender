"""Create the proof emitted by one formal Windows Helper build."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from typing import Literal, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_ensure_repo_root_on_path()

from nexus_web.build_scripts._shared.runtime_inputs import (  # noqa: E402
    assert_windows_native_generated_sources_current,
    input_digest,
    input_files,
    repository_paths,
)
from nexus_web.build_scripts.windows.build_identity import (  # noqa: E402
    WindowsExternalInputIdentity,
    WindowsSourceIdentity,
    windows_external_inputs_manifest_sha256,
    windows_source_identity_manifest_sha256,
)
from nexus_web.contracts.json import JSONScalarObject, stable_json_file_text  # noqa: E402
from nexus_web.runtime.availability.package.file_operations import sha256_file  # noqa: E402
from nexus_web.runtime.availability.package.windows import WINDOWS_HELPER_DLL_NAME  # noqa: E402
from nexus_web.runtime.availability.package.windows_build_proof import (  # noqa: E402
    WINDOWS_BUILD_PROOF_SCHEMA_VERSION,
    WindowsBuildProof,
    WindowsBuildProofError,
    load_windows_build_proof,
    validate_windows_runtime_build_proof,
    windows_build_id,
)

ConfigName = Literal["Debug", "Release"]


def create_windows_build_proof(
    *,
    helper_path: Path,
    source_identity_path: Path,
    external_inputs_path: Path,
    config: ConfigName,
    output_path: Path,
    built_at_utc: str | None = None,
) -> WindowsBuildProof:
    """Bind the just-built Helper to frozen source and third-party manifests."""

    if not helper_path.is_file():
        raise WindowsBuildProofError(f"Windows Helper build output is missing: {helper_path}")
    source_payload = _read_json_object(source_identity_path, label="source identity")
    external_payload = _read_json_object(external_inputs_path, label="external inputs")
    if type(source_payload.get("schema_version")) is not int or source_payload["schema_version"] != 2:
        raise WindowsBuildProofError("Windows source manifest schema_version is not supported; rebuild required.")
    source_identity = _required_string(source_payload, "identity", label="source identity")
    native_inputs_sha256 = _required_sha256(source_payload, "native_inputs_sha256", label="source identity")
    framework_version = _required_string(source_payload, "framework_version", label="source identity")
    cef_input_identity = _cef_input_identity(external_payload)
    helper_sha256 = sha256_file(helper_path)
    helper_library_sha256 = sha256_file(helper_path.parent / WINDOWS_HELPER_DLL_NAME)
    source_manifest_sha256 = sha256_file(source_identity_path)
    external_inputs_sha256 = sha256_file(external_inputs_path)
    timestamp = _utc_timestamp() if built_at_utc is None else built_at_utc
    payload: JSONScalarObject = {
        "arch": "x64",
        "build_id": windows_build_id(
            source_identity=source_identity,
            source_manifest_sha256=source_manifest_sha256,
            native_inputs_sha256=native_inputs_sha256,
            framework_version=framework_version,
            external_inputs_sha256=external_inputs_sha256,
            helper_sha256=helper_sha256,
            helper_library_sha256=helper_library_sha256,
            config=config,
            built_at_utc=timestamp,
        ),
        "built_at_utc": timestamp,
        "cef_input_identity": cef_input_identity,
        "config": config,
        "external_inputs_sha256": external_inputs_sha256,
        "helper_sha256": helper_sha256,
        "helper_library_sha256": helper_library_sha256,
        "platform": "windows",
        "schema_version": WINDOWS_BUILD_PROOF_SCHEMA_VERSION,
        "source_identity": source_identity,
        "source_manifest_sha256": source_manifest_sha256,
        "native_inputs_sha256": native_inputs_sha256,
        "framework_version": framework_version,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(stable_json_file_text(payload), encoding="utf-8")
    return load_windows_build_proof(output_path, helper_path=helper_path)


def validate_windows_build_proof_for_publication(
    package_root: Path,
    *,
    source_identity: WindowsSourceIdentity,
    external_inputs: tuple[WindowsExternalInputIdentity, ...],
    built_at_utc: str,
) -> WindowsBuildProof:
    """Verify that a staged proof belongs to the frozen publication inputs."""

    proof = validate_windows_runtime_build_proof(package_root)
    if proof.source_identity != source_identity.label:
        raise WindowsBuildProofError("Windows build proof does not carry the frozen source identity.")
    if proof.source_manifest_sha256 != windows_source_identity_manifest_sha256(source_identity):
        raise WindowsBuildProofError("Windows build proof does not match the frozen source manifest.")
    if proof.framework_version != source_identity.framework_version:
        raise WindowsBuildProofError("Windows build proof does not match the original framework release.")
    validate_windows_build_proof_inputs(proof, source_identity=source_identity, external_inputs=external_inputs)
    if proof.built_at_utc != built_at_utc:
        raise WindowsBuildProofError("Windows build proof and runtime identity have different build times.")
    return proof


def validate_windows_build_proof_inputs(
    proof: WindowsBuildProof,
    *,
    source_identity: WindowsSourceIdentity,
    external_inputs: tuple[WindowsExternalInputIdentity, ...],
) -> None:
    """Check reuse without rewriting the build's original revision or release."""
    if proof.native_inputs_sha256 != source_identity.native_inputs_sha256:
        raise WindowsBuildProofError("Windows native source inputs changed; rebuild required.")
    if proof.external_inputs_sha256 != windows_external_inputs_manifest_sha256(external_inputs):
        raise WindowsBuildProofError("Windows native external inputs changed; rebuild required.")


def validate_windows_build_proof_source(proof: WindowsBuildProof, *, repo_root: Path) -> None:
    """Check native source reuse at maintainer packaging boundaries, never at startup."""
    try:
        assert_windows_native_generated_sources_current(repo_root)
        current = input_digest(input_files(repo_root, "windows", "native", repository_paths(repo_root)))
    except (OSError, ValueError) as exc:
        raise WindowsBuildProofError(f"Cannot verify Windows native source inputs: {exc}") from exc
    if proof.native_inputs_sha256 != current:
        raise WindowsBuildProofError("Windows native source inputs changed; rebuild required.")


def _cef_input_identity(payload: dict[str, object]) -> str:
    inputs = payload.get("inputs")
    if not isinstance(inputs, list):
        raise WindowsBuildProofError("Windows external input manifest has no inputs list.")
    for raw_input in cast(list[object], inputs):
        if not isinstance(raw_input, dict):
            continue
        item = cast(dict[str, object], raw_input)
        if item.get("name") != "cef":
            continue
        version = _required_string(item, "version", label="CEF input")
        content_sha256 = _required_sha256(item, "content_sha256", label="CEF input")
        return f"{version}+sha256:{content_sha256}"
    raise WindowsBuildProofError("Windows external input manifest has no CEF identity.")


def _read_json_object(path: Path, *, label: str) -> dict[str, object]:
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WindowsBuildProofError(f"Cannot read {label}: {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise WindowsBuildProofError(f"{label} must be a JSON object.")
    return cast(dict[str, object], raw)


def _required_string(payload: dict[str, object], key: str, *, label: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value or "\0" in value:
        raise WindowsBuildProofError(f"{label} field {key!r} is invalid.")
    return value


def _required_sha256(payload: dict[str, object], key: str, *, label: str) -> str:
    value = _required_string(payload, key, label=label)
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise WindowsBuildProofError(f"{label} field {key!r} is not lowercase SHA-256.")
    return value


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helper", required=True)
    parser.add_argument("--source-identity", required=True)
    parser.add_argument("--external-inputs", required=True)
    parser.add_argument("--config", required=True, choices=("Debug", "Release"))
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        proof = create_windows_build_proof(
            helper_path=Path(args.helper),
            source_identity_path=Path(args.source_identity),
            external_inputs_path=Path(args.external_inputs),
            config=cast(ConfigName, args.config),
            output_path=Path(args.output),
        )
    except WindowsBuildProofError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    sys.stdout.write(f"Windows build proof: {args.output}\n")
    sys.stdout.write(f"Build ID: {proof.build_id}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "create_windows_build_proof",
    "validate_windows_build_proof_for_publication",
    "validate_windows_build_proof_inputs",
    "validate_windows_build_proof_source",
]
