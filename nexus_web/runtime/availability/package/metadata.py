"""Shared Web runtime package metadata."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Final, cast

# protocol version negotiated between the Python host and the helper process;
# must match the value embedded in the runtime identity card and the helper binary.
CURRENT_WEB_PROTOCOL: Final = 36
DEBUG_RUNTIME_VERSION: Final = "debug-candidate"
# Windows retains its independent release and package-input representation.
RUNTIME_RELEASE_VERSION: Final = "0.2.27"
MACOS_RUNTIME_RELEASE_VERSION: Final = "0.2.28"
RUNTIME_RELEASE_FILENAME: Final = "nexus_runtime_release.json"
_RELEASE_VERSION_RE: Final = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def release_version_key(value: str) -> tuple[int, int, int]:
    """Compare component releases without conflating them with framework versions."""
    match = _RELEASE_VERSION_RE.fullmatch(value) if len(value) <= 64 else None
    if match is None:
        raise ValueError("runtime release version must be X.Y.Z")
    return int(match[1]), int(match[2]), int(match[3])


def _unique_metadata_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError(f"duplicate field in package metadata: {name!r}")
        fields[name] = value
    return fields


def parse_package_metadata(text: str) -> dict[str, object]:
    """Read one unambiguous JSON object from a runtime identity card or release record."""
    try:
        raw: object = json.loads(text, object_pairs_hook=_unique_metadata_fields)
    except RecursionError as exc:
        raise ValueError("invalid package metadata") from exc
    if not isinstance(raw, dict):
        raise ValueError("package metadata must be a JSON object")
    return cast(dict[str, object], raw)


def parse_runtime_release(text: str) -> str:
    payload = parse_package_metadata(text)
    if set(payload) != {"schema_version", "version"}:
        raise ValueError("invalid runtime release metadata")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise ValueError("unsupported runtime release metadata")
    version = payload["version"]
    if not isinstance(version, str):
        raise ValueError("invalid runtime release version")
    release_version_key(version)
    return version


def normalized_package_member(name: str) -> str | None:
    """Return a store-relative identity-card path in the package's canonical spelling."""
    path = PurePosixPath(name.replace("\\", "/"))
    if not path.parts or path.is_absolute() or ".." in path.parts or any(":" in part for part in path.parts):
        return None
    return path.as_posix()


def runtime_release_relative_path(platform: str) -> Path:
    if platform == "macos":
        return Path("Contents", "Resources", RUNTIME_RELEASE_FILENAME)
    return Path(RUNTIME_RELEASE_FILENAME)


def _release_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        if path.is_symlink():
            raise ValueError("runtime release metadata link is broken") from None
        return None


def read_runtime_release(package_root: Path, platform: str) -> str | None:
    """Read the release number from package contents."""
    data = _release_bytes(package_root / runtime_release_relative_path(platform))
    return None if data is None else parse_runtime_release(data.decode("utf-8"))


def write_runtime_release(package_root: Path, platform: str) -> Path:
    version = MACOS_RUNTIME_RELEASE_VERSION if platform == "macos" else RUNTIME_RELEASE_VERSION
    release_version_key(version)
    path = package_root / runtime_release_relative_path(platform)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 1, "version": version}) + "\n", encoding="utf-8")
    return path


def validate_runtime_release(package_root: Path, platform: str, hashes: Mapping[str, str], *, deep: bool) -> str | None:
    relative = runtime_release_relative_path(platform)
    expected = hashes.get(relative.as_posix())
    data = _release_bytes(package_root / relative)
    if data is None and expected is None:
        return None
    if data is None or expected is None:
        raise ValueError("runtime release metadata is missing or not covered by package integrity")
    if deep and hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("runtime release metadata hash mismatch")
    return parse_runtime_release(data.decode("utf-8"))


__all__ = [
    "CURRENT_WEB_PROTOCOL",
    "DEBUG_RUNTIME_VERSION",
]
