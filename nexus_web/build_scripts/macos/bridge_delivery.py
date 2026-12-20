"""Portable bridge provenance, independent of a runtime package's historical bridge."""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

from nexus_web.build_scripts.macos.build_inputs import freeze_macos_build_inputs, selected_macos_toolchain
from nexus_web.contracts.json import JSONValue, is_object_mapping, stable_json_file_text
from nexus_web.native.abi import BRIDGE_MANIFEST_FILENAME, load_bridge_manifest
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.macos_build_proof import (
    MacOSBuildProofError,
    MacOSNativeBuildProof,
    native_proof_payload,
    parse_native_build_proof,
    read_proof_object,
    verify_signed_code,
)

BRIDGE_PROOF_FILENAME = "bridge.build-proof.json"


def write_bridge_delivery(bridge: Path, original: MacOSNativeBuildProof, signer: str) -> None:
    if original.target != "bridge" or set(dict(original.artifacts_before_signing)) != {bridge.name}:
        raise MacOSBuildProofError("Original proof does not describe this bridge.")
    payload: dict[str, JSONValue] = {
        "schema_version": 1,
        "platform": "macos",
        "arch": "arm64",
        "bridge_filename": bridge.name,
        "sha256": sha256_file(bridge),
        "signing_identity": signer,
        "original_build_proof": native_proof_payload(original),
    }
    (bridge.parent / BRIDGE_PROOF_FILENAME).write_text(stable_json_file_text(payload), encoding="utf-8")


def load_bridge_delivery(bridge: Path, *, verify_signature: bool = True) -> MacOSNativeBuildProof:
    payload = read_proof_object(bridge.parent / BRIDGE_PROOF_FILENAME)
    keys = {
        "schema_version",
        "platform",
        "arch",
        "bridge_filename",
        "sha256",
        "signing_identity",
        "original_build_proof",
    }
    if (
        set(payload) != keys
        or type(payload["schema_version"]) is not int
        or payload["schema_version"] != 1
        or (payload["platform"], payload["arch"], payload["bridge_filename"]) != ("macos", "arm64", bridge.name)
        or payload["sha256"] != sha256_file(bridge)
        or not isinstance(payload["signing_identity"], str)
        or re.fullmatch(r"(?:[0-9A-F]{40})?", payload["signing_identity"]) is None
    ):
        raise MacOSBuildProofError("Bridge delivery proof does not match the actual Mac library.")
    raw = payload["original_build_proof"]
    if not is_object_mapping(raw):
        raise MacOSBuildProofError("Bridge delivery has no original build proof.")
    proof = parse_native_build_proof(cast(dict[str, JSONValue], raw))
    if proof.target != "bridge" or set(dict(proof.artifacts_before_signing)) != {bridge.name}:
        raise MacOSBuildProofError("Bridge delivery refers to a different native target.")
    if not payload["signing_identity"] and dict(proof.artifacts_before_signing)[bridge.name] != payload["sha256"]:
        raise MacOSBuildProofError("Unsigned bridge delivery changed the original artifact.")
    signer = payload["signing_identity"]
    if signer and verify_signature:
        verify_signed_code(bridge, signer)
    return proof


def validate_bridge_delivery(
    bridge: Path, *, repo_root: Path, check_inputs: bool = True, verify_signature: bool = True
) -> MacOSNativeBuildProof:
    from nexus_web.build_scripts.macos.build_proof import validate_native_inputs

    proof = load_bridge_delivery(bridge, verify_signature=verify_signature)
    manifest = load_bridge_manifest(bridge.parent / BRIDGE_MANIFEST_FILENAME)
    if (manifest.platform, manifest.arch, manifest.bridge_filename, manifest.bridge_abi, manifest.sha256) != (
        "macos",
        "arm64",
        bridge.name,
        proof.bridge_abi,
        sha256_file(bridge),
    ):
        raise MacOSBuildProofError("Bridge manifest differs from its delivered file and original proof.")
    if check_inputs:
        validate_native_inputs(
            proof, freeze_macos_build_inputs(repo_root, toolchain=selected_macos_toolchain(), config="bridge")
        )
    return proof
