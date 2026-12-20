"""Assemble a signed runtime candidate without touching the active installation."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from nexus_web.build_scripts.macos.build_inputs import (
    BUILD_RECORD_NAME,
    MacOSBuildInputs,
    assert_macos_build_inputs_unchanged,
)
from nexus_web.build_scripts.macos.build_proof import write_package_build_proof
from nexus_web.build_scripts.macos.signing import require_signing_identity
from nexus_web.runtime.availability.package.macos import (
    load_macos_runtime_identity,
    macos_runtime_identity_path,
    validate_macos_runtime_package,
)
from nexus_web.runtime.availability.package.macos_build_proof import verify_macos_build_signature


def assemble_runtime_candidate(
    *, built_app: Path, built_broker: Path, cef_root: Path, inputs: MacOSBuildInputs, bridge: Path
) -> Path:
    from nexus_web.build_scripts.macos import build_helper

    identity = require_signing_identity()
    destination = built_app.parent / "candidate" / built_app.name
    if destination.parent.is_symlink():
        raise ValueError("The candidate directory must not be a symbolic link.")
    if destination.exists() and not (destination / "Contents" / "Resources" / BUILD_RECORD_NAME).is_file():
        raise ValueError("The candidate output contains an unrecognized application; move it before continuing.")
    with tempfile.TemporaryDirectory(prefix="nexus-candidate-", dir=built_app.parent) as temporary:
        staged = Path(temporary) / built_app.name
        shutil.copytree(built_app, staged, symlinks=True)
        build_helper.install_macos_runtime_legal_files(cef_root=cef_root, app=staged)
        if not build_helper.install_frame_broker(built_broker, staged):
            raise ValueError("The runtime candidate's frame broker could not be assembled.")
        if not macos_runtime_identity_path(staged).is_file():
            raise ValueError("The native build's original identity is missing; rebuild before assembling a candidate.")
        write_package_build_proof(app=staged, inputs=inputs, bridge=bridge, signer=identity)
        assert_macos_build_inputs_unchanged(build_helper._REPO_ROOT, inputs, cef_root=cef_root)
        if not build_helper.sign_runtime_app(staged):
            raise ValueError("The runtime candidate could not be signed.")
        validate_macos_runtime_package(
            staged, load_macos_runtime_identity(macos_runtime_identity_path(staged)), verify_hashes=True
        )
        verify_macos_build_signature(staged)
        assert_macos_build_inputs_unchanged(build_helper._REPO_ROOT, inputs, cef_root=cef_root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            shutil.rmtree(destination)
        staged.rename(destination)
    return destination
