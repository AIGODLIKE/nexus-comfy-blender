"""Generate the packaged Nexus UI Web release-version projection."""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Final, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_REPO_ROOT: Final = cast(Path, _repo_root_module.REPO_ROOT)
_MANIFEST_PATH: Final = Path("blender_manifest.toml")
_GENERATED_PATH: Final = Path("nexus_web/identity/_release_version.py")
_STABLE_VERSION_PATTERN: Final = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class ReleaseVersionError(RuntimeError):
    """Raised when the manifest version cannot be projected or is stale."""


@dataclass(frozen=True, slots=True)
class ReleaseVersion:
    """Stable three-component release identity read from the manifest."""

    text: str
    parts: tuple[int, int, int]


def read_manifest_release_version(*, repo_root: Path = _REPO_ROOT) -> ReleaseVersion:
    """Read and validate the release version directly from the manifest on disk."""

    manifest_path = repo_root / _MANIFEST_PATH
    try:
        raw = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ReleaseVersionError(f"Cannot read release manifest: {manifest_path}") from exc
    version = raw.get("version")
    if not isinstance(version, str):
        raise ReleaseVersionError("blender_manifest.toml must define a string version.")
    match = _STABLE_VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ReleaseVersionError(
            "Nexus UI Web release version must be stable MAJOR.MINOR.PATCH without prerelease or build metadata."
        )
    try:
        parts = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError as exc:
        raise ReleaseVersionError("Nexus UI Web release version contains an invalid numeric component.") from exc
    return ReleaseVersion(text=version, parts=parts)


def generated_release_version_text(version: ReleaseVersion) -> str:
    """Return the canonical generated Python module for ``version``."""

    major, minor, patch = version.parts
    return f'''# AUTO-GENERATED from blender_manifest.toml; do not edit by hand.
# Generate: .venv/bin/python3 nexus_web/build_scripts/generators/release_version.py

from __future__ import annotations

from typing import Final

WEB_VERSION_TEXT: Final = "{version.text}"
WEB_VERSION: Final[tuple[int, int, int]] = ({major}, {minor}, {patch})

__all__ = ["WEB_VERSION", "WEB_VERSION_TEXT"]
'''


def assert_release_version_current(*, repo_root: Path = _REPO_ROOT) -> ReleaseVersion:
    """Fail when the generated on-disk projection differs from the manifest."""

    version = read_manifest_release_version(repo_root=repo_root)
    generated_path = repo_root / _GENERATED_PATH
    expected = generated_release_version_text(version).encode("utf-8")
    try:
        actual = generated_path.read_bytes()
    except OSError as exc:
        raise ReleaseVersionError(f"Generated release version is missing; run: {generation_command()}") from exc
    if actual != expected:
        raise ReleaseVersionError(f"Generated release version is stale; run: {generation_command()}")
    return version


def write_release_version(*, repo_root: Path = _REPO_ROOT) -> Path:
    """Generate the release-version projection from the manifest."""

    version = read_manifest_release_version(repo_root=repo_root)
    generated_path = repo_root / _GENERATED_PATH
    try:
        generated_path.parent.mkdir(parents=True, exist_ok=True)
        generated_path.write_bytes(generated_release_version_text(version).encode("utf-8"))
    except OSError as exc:
        raise ReleaseVersionError(f"Cannot write generated release version: {generated_path}") from exc
    return generated_path


def generation_command() -> str:
    """Return the repository-relative command that refreshes the projection."""

    return ".venv/bin/python3 nexus_web/build_scripts/generators/release_version.py"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail instead of writing when the projection is stale.")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if cast(bool, args.check):
            version = assert_release_version_current()
            sys.stdout.write(f"Release version projection is current: {version.text}\n")
        else:
            generated_path = write_release_version()
            sys.stdout.write(f"Generated release version: {generated_path}\n")
    except ReleaseVersionError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ReleaseVersion",
    "ReleaseVersionError",
    "assert_release_version_current",
    "generated_release_version_text",
    "generation_command",
    "main",
    "read_manifest_release_version",
    "write_release_version",
]
