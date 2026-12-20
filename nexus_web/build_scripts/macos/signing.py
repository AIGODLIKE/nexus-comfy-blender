"""Sign explicitly enumerated macOS code from the inside out."""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
from pathlib import Path

from nexus_web.contracts.json import is_object_mapping
from nexus_web.runtime.availability.package.macos import is_macho_binary

IDENTITY_ENV = "NEXUS_WEB_CODESIGN_IDENTITY"


def require_signing_identity() -> str:
    identity = os.environ.get(IDENTITY_ENV, "").strip()
    if not identity or identity == "-":
        raise ValueError(
            f"Set {IDENTITY_ENV} to the project's fixed code-signing identity; ad-hoc signing is disabled."
        )
    result = subprocess.run(
        ("security", "find-identity", "-v", "-p", "codesigning"),
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    identities = re.findall(r'\b([0-9A-Fa-f]{40}) "([^"]+)"', result.stdout)
    matches = [digest for digest, name in identities if identity.upper() == digest.upper() or identity == name]
    if len(matches) != 1:
        raise ValueError("The configured macOS signing identity is unavailable or ambiguous.")
    return str(matches[0])


def _bundle_executable(bundle: Path) -> Path:
    contents = bundle / ("Resources" if bundle.suffix == ".framework" else "Contents")
    payload = plistlib.loads((contents / "Info.plist").read_bytes())
    name = payload.get("CFBundleExecutable") if is_object_mapping(payload) else None
    if not isinstance(name, str) or not name or "/" in name:
        raise ValueError("A signing bundle must declare its existing executable.")
    executable = (bundle / name if bundle.suffix == ".framework" else contents / "MacOS" / name).resolve(strict=True)
    if not executable.is_relative_to(bundle.resolve(strict=True)):
        raise ValueError("A bundle executable resolves outside its signing bundle.")
    return executable


def _signing_targets(app: Path) -> tuple[Path, ...]:
    if not app.is_dir() or app.is_symlink():
        raise ValueError("The macOS signing target must be an existing application directory.")
    bundles = {
        app,
        *(
            path
            for path in app.rglob("*")
            if not path.is_symlink() and path.is_dir() and path.suffix in {".app", ".framework", ".xpc"}
        ),
    }
    executables = {_bundle_executable(bundle) for bundle in bundles}
    targets = set(bundles)
    for path in app.rglob("*"):
        if path.is_symlink():
            continue
        if path.is_file() and path.resolve() not in executables and is_macho_binary(path):
            targets.add(path)
    return tuple(sorted(targets, key=lambda path: (-len(path.parts), str(path))))


def sign_runtime_app(app: Path) -> None:
    identity = require_signing_identity()
    codesign = shutil.which("codesign")
    if codesign is None:
        raise ValueError("codesign is required to sign the macOS runtime candidate.")
    for target in _signing_targets(app):
        subprocess.run(
            (
                codesign,
                "--force",
                "--sign",
                identity,
                "--preserve-metadata=identifier,entitlements,flags,runtime",
                str(target),
            ),
            check=True,
            capture_output=True,
            text=True,
        )
    subprocess.run(
        (codesign, "--verify", "--deep", "--strict", "--verbose=2", str(app)),
        check=True,
        capture_output=True,
        text=True,
    )
