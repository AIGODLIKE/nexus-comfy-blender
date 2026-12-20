"""Emit native proofs at build time and check their reuse at maintenance boundaries."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from nexus_web.build_scripts._shared.runtime_inputs import input_digest, package_inputs_match
from nexus_web.build_scripts._shared.runtime_licenses import (
    RUNTIME_LICENSE_DIR_NAME,
    RuntimeLicensePackagingError,
    validate_cef_legal_files,
)
from nexus_web.build_scripts.macos.build_inputs import (
    MacOSBuildInputs,
    freeze_macos_build_inputs,
    selected_macos_toolchain,
)
from nexus_web.contracts.json import JSONValue, stable_json_file_text
from nexus_web.native.abi import expected_bridge_filename
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.macos_build_proof import (
    PACKAGE_PROOF_FILENAME,
    MacOSBuildProofError,
    MacOSNativeBuildProof,
    MacOSPackageBuildProof,
    load_native_build_proof,
    load_package_build_proof,
    native_build_id,
    native_proof_payload,
    proof_path,
    validate_macos_build_proofs,
)
from nexus_web.runtime.availability.package.macos_identity import (
    MACOS_CEF_FRAMEWORK_EXECUTABLE,
    MACOS_REQUIRED_EXECUTABLES,
    load_macos_runtime_identity,
    macos_runtime_identity_path,
)


def native_proof_file(output: Path) -> Path:
    return output.with_suffix(".build-proof.json")


def runtime_artifacts(app: Path) -> tuple[Path, ...]:
    return tuple(app.joinpath(*parts) for parts in (*MACOS_REQUIRED_EXECUTABLES, MACOS_CEF_FRAMEWORK_EXECUTABLE))


def write_native_build_proof(
    *, path: Path, inputs: MacOSBuildInputs, target: str, artifacts_root: Path, artifacts: tuple[Path, ...]
) -> MacOSNativeBuildProof:
    compatibility = inputs.compatibility
    payload: dict[str, JSONValue] = {
        "schema_version": 1,
        "platform": "macos",
        "arch": "arm64",
        "target": target,
        "config": inputs.config,
        "build_id": "",
        "source_identity": inputs.source_identity,
        "source_manifest_sha256": inputs.source_manifest_sha256,
        "framework_version": inputs.framework_version,
        "native_inputs_sha256": inputs.native_sha256,
        "external_inputs_sha256": input_digest(inputs.external),
        "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cef_version": compatibility.cef_version,
        "chromium_version": compatibility.chromium_version,
        "web_protocol": compatibility.web_protocol,
        "bridge_abi": compatibility.bridge_abi,
        "artifacts_before_signing": {
            output.relative_to(artifacts_root).as_posix(): sha256_file(output) for output in artifacts
        },
    }
    payload["build_id"] = native_build_id(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stable_json_file_text(payload), encoding="utf-8")
    return load_native_build_proof(path, artifacts_root=artifacts_root)


def validate_native_inputs(proof: MacOSNativeBuildProof, inputs: MacOSBuildInputs) -> None:
    if (proof.native_inputs_sha256, proof.external_inputs_sha256, proof.config) != (
        inputs.native_sha256,
        input_digest(inputs.external),
        inputs.config,
    ):
        raise MacOSBuildProofError("macOS native source, toolchain or SDK inputs changed; rebuild required.")


def candidate_bridge(build_dir: Path, selected: Path | None = None) -> Path:
    from nexus_web.build_scripts.macos import build_native
    from nexus_web.build_scripts.macos.bridge_delivery import load_bridge_delivery

    bridge = selected if selected is not None else build_dir / "bridge" / expected_bridge_filename("macos", "arm64")
    produced = (bridge, native_proof_file(bridge), bridge.with_suffix(".build-inputs.json"))
    inputs = freeze_macos_build_inputs(
        Path(__file__).resolve().parents[3],
        toolchain=selected_macos_toolchain(),
        config="bridge",
        produced_outputs=produced,
    )
    try:
        proof = load_bridge_delivery(bridge)
        validate_native_inputs(proof, inputs)
    except (OSError, MacOSBuildProofError):
        if selected is not None:
            raise MacOSBuildProofError(
                "Selected bridge has no matching original build proof; rebuild the bridge first."
            ) from None
        if build_native.main(["--run", "--output", str(bridge)]) != 0:
            raise MacOSBuildProofError("Candidate bridge build failed.") from None
    return bridge


def write_package_build_proof(*, app: Path, inputs: MacOSBuildInputs, bridge: Path, signer: str) -> None:
    native = load_native_build_proof(proof_path(app), artifacts_root=app)
    validate_native_inputs(native, inputs)
    from nexus_web.build_scripts.macos.bridge_delivery import load_bridge_delivery

    bridge_proof = load_bridge_delivery(bridge)
    bridge_inputs = freeze_macos_build_inputs(
        Path(__file__).resolve().parents[3],
        toolchain=inputs.toolchain,
        config="bridge",
        produced_outputs=(bridge, native_proof_file(bridge), bridge.with_suffix(".build-inputs.json")),
    )
    validate_native_inputs(bridge_proof, bridge_inputs)
    payload: dict[str, JSONValue] = {
        "schema_version": 2,
        "platform": "macos",
        "arch": "arm64",
        "native_build_id": native.build_id,
        "bridge_build_proof": native_proof_payload(bridge_proof),
        "package_inputs_sha256": inputs.package_sha256,
        "external_materials_sha256": input_digest(inputs.external_materials),
        "verification_inputs_sha256": inputs.verification_sha256,
        "signing_identity": signer,
    }
    proof_path(app, PACKAGE_PROOF_FILENAME).write_text(stable_json_file_text(payload), encoding="utf-8")


def validate_macos_proof_source(app: Path, *, repo_root: Path, cef_root: Path | None = None) -> None:
    """Check current native and package inputs without rebasing original build provenance."""
    identity = load_macos_runtime_identity(macos_runtime_identity_path(app))
    proof = validate_macos_build_proofs(app, identity)
    package = load_package_build_proof(app)
    validate_macos_proof_inputs(
        proof,
        package,
        repo_root=repo_root,
        cef_root=cef_root,
        packaged_licenses=app / "Contents/Resources" / RUNTIME_LICENSE_DIR_NAME,
    )


def validate_macos_proof_inputs(
    proof: MacOSNativeBuildProof,
    package: MacOSPackageBuildProof,
    *,
    repo_root: Path,
    cef_root: Path | None = None,
    packaged_licenses: Path | None = None,
) -> None:
    cef_root = repo_root / "CEF/Mac/cef_macos_arm64" if cef_root is None else cef_root
    toolchain = selected_macos_toolchain()
    inputs = freeze_macos_build_inputs(repo_root, toolchain=toolchain, config=proof.config, cef_root=cef_root)
    validate_native_inputs(proof, inputs)
    if not package_inputs_match(package.package_inputs_sha256, inputs.package_sha256) or (
        package.external_materials_sha256 != input_digest(inputs.external_materials)
    ):
        raise MacOSBuildProofError(
            "macOS package materials changed; reassemble and sign a new candidate without rebasing its native proof."
        )
    if packaged_licenses is not None:
        try:
            validate_cef_legal_files(packaged_licenses, cef_root)
        except RuntimeLicensePackagingError as exc:
            raise MacOSBuildProofError(str(exc)) from exc
