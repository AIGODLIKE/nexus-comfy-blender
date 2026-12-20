"""Freeze and seal the Windows bridge's portable original build proof."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from nexus_web.build_scripts._shared.runtime_inputs import (
    assert_windows_native_generated_sources_current,
    freeze_runtime_inputs,
    input_digest,
)
from nexus_web.build_scripts.windows.build_identity import (
    _external_input_identity,
    _windows_compiler_input_identities,
    freeze_windows_source_identity,
)
from nexus_web.contracts.json import JSONValue, is_object_mapping, stable_json_file_text
from nexus_web.native.abi import load_bridge_manifest
from nexus_web.runtime.availability.package.file_operations import sha256_file


def freeze_bridge_inputs(repo: Path, output: Path, vulkan: Path) -> dict[str, JSONValue]:
    assert_windows_native_generated_sources_current(repo)
    if any(os.environ.get(key) for key in ("CL", "_CL_", "LINK", "_LINK_", "CFLAGS", "CXXFLAGS", "LDFLAGS")):
        raise ValueError("Unrecorded Windows bridge compiler overrides are not supported.")
    vs = os.environ.get("VSINSTALLDIR")
    if not vs:
        raise ValueError("The Windows bridge requires the selected Visual Studio developer environment.")
    produced = tuple(
        output / name for name in ("nexus_web_bridge_windows_x64.dll", "bridge.json", "bridge.build-proof.json")
    )
    source = freeze_windows_source_identity(repo, target="bridge", produced_outputs=produced)
    external = (
        *_windows_compiler_input_identities(Path(vs), cmake_build=False),
        _external_input_identity(
            name="vulkan",
            root=vulkan,
            version=vulkan.name,
            selected_paths=(vulkan / "Include/vulkan", vulkan / "Include/vk_video", vulkan / "Lib/vulkan-1.lib"),
        ),
    )
    return {
        "schema_version": 1,
        "platform": "windows",
        "arch": "x64",
        "target": "bridge",
        "config": "Release",
        "source_identity": source.label,
        "source_manifest_sha256": source.content_sha256,
        "framework_version": source.framework_version,
        "native_inputs_sha256": source.native_inputs_sha256,
        "external_inputs": {item.name: item.content_sha256 for item in external},
    }


def _validate_provenance(payload: dict[str, JSONValue]) -> None:
    fields = {
        "schema_version",
        "platform",
        "arch",
        "target",
        "config",
        "source_identity",
        "source_manifest_sha256",
        "framework_version",
        "native_inputs_sha256",
        "external_inputs",
        "artifacts",
        "bridge_abi",
        "build_id",
    }
    if set(payload) != fields or type(payload["schema_version"]) is not int or payload["config"] != "Release":
        raise ValueError("Incomplete Windows bridge provenance.")
    for key in ("source_manifest_sha256", "native_inputs_sha256"):
        digest = payload[key]
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("Invalid Windows bridge source digest.")
    source, version = payload["source_identity"], payload["framework_version"]
    if (
        not isinstance(source, str)
        or re.fullmatch(r"(?:archive|[0-9a-f]{40})\+sha256:" + str(payload["source_manifest_sha256"]), source) is None
        or not isinstance(version, str)
        or re.fullmatch(r"\d+\.\d+\.\d+", version) is None
    ):
        raise ValueError("Invalid Windows bridge source provenance.")
    _validate_toolchain_provenance(payload["external_inputs"])


def _validate_toolchain_provenance(external: JSONValue) -> None:
    if not is_object_mapping(external) or set(external) != {"msvc", "windows-sdk", "vulkan"}:
        raise ValueError("Incomplete Windows bridge toolchain provenance.")
    if any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None for value in external.values()):
        raise ValueError("Invalid Windows bridge toolchain digest.")


def validate_bridge_delivery(bridge: Path, *, repo_root: Path, check_inputs: bool = True) -> None:
    raw: object = json.loads((bridge.parent / "bridge.build-proof.json").read_text(encoding="utf-8"))
    if not is_object_mapping(raw) or raw.get("schema_version") != 1:
        raise ValueError("Invalid Windows bridge proof.")
    payload = cast(dict[str, JSONValue], raw)
    _validate_provenance(payload)
    original = {key: value for key, value in payload.items() if key != "build_id"}
    expected_id = "windows-x64-" + hashlib.sha256(stable_json_file_text(original).encode()).hexdigest()[:24]
    manifest = load_bridge_manifest(bridge.parent / "bridge.json")
    if (
        payload.get("build_id") != expected_id
        or (payload.get("platform"), payload.get("arch"), payload.get("target")) != ("windows", "x64", "bridge")
        or payload.get("artifacts") != {bridge.name: sha256_file(bridge)}
        or manifest.sha256 != sha256_file(bridge)
        or manifest.bridge_abi != payload.get("bridge_abi")
        or (manifest.platform, manifest.arch, manifest.bridge_filename) != ("windows", "x64", bridge.name)
    ):
        raise ValueError("Windows bridge proof, manifest and artifact differ.")
    if check_inputs:
        assert_windows_native_generated_sources_current(repo_root)
        current = freeze_runtime_inputs(repo_root, "windows", target="bridge")
        if payload.get("native_inputs_sha256") != input_digest(current.native):
            raise ValueError("Windows bridge source inputs changed; rebuild required.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "seal"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--vulkan", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    inputs = freeze_bridge_inputs(root, args.output, args.vulkan)
    if args.action == "freeze":
        args.record.write_text(stable_json_file_text(inputs), encoding="utf-8", newline="\n")
        return 0
    original = json.loads(args.record.read_text(encoding="utf-8"))
    if original != inputs:
        raise ValueError("Windows bridge inputs changed during compilation; rebuild required.")
    manifest = load_bridge_manifest(args.output / "bridge.json")
    binary = args.output / manifest.bridge_filename
    if manifest.sha256 != sha256_file(binary):
        raise ValueError("Windows bridge artifact differs from its manifest.")
    inputs["artifacts"] = {binary.name: manifest.sha256}
    inputs["bridge_abi"] = manifest.bridge_abi
    inputs["build_id"] = "windows-x64-" + hashlib.sha256(stable_json_file_text(inputs).encode()).hexdigest()[:24]
    (args.output / "bridge.build-proof.json").write_text(stable_json_file_text(inputs), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
