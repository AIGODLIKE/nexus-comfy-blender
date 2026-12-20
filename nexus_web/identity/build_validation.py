"""Standalone, standard-library validation of delivered framework bytes.

This module may be loaded by filename without importing the framework. Hashing
is deliberately lazy and is only used by delivery tools, never by election.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

BUILD_FORMAT = 1
BUILD_RECORD = "identity/_provider_build.py"
RELEASE_RECORD = "identity/_release_version.py"
LEGACY_RELEASE = (0, 1, 1)
LEGACY_GENERATION = 2
_FIELDS = frozenset({"FORMAT_VERSION", "RELEASE_VERSION", "COMPATIBILITY_GENERATION", "CONTENT_SHA256"})
_NON_EXECUTABLE = frozenset(
    {"LICENSE", "NOTICE.md", "THIRD_PARTY_LICENSES.md", "native/symbols/blender_pdb_resolver/THIRD_PARTY_LICENSES.md"}
)
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class BuildIdentityError(RuntimeError):
    """A malformed identity, stale delivery, or unsafe identity history."""


@dataclass(frozen=True)
class BuildIdentity:
    format_version: int
    release_version: str
    generation: int
    fingerprint: str


def version_parts(value: object) -> tuple[int, int, int]:
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise BuildIdentityError("Framework release must be stable MAJOR.MINOR.PATCH.")
    try:
        return int(match[1]), int(match[2]), int(match[3])
    except ValueError as exc:
        raise BuildIdentityError("Framework release contains an invalid numeric component.") from exc


def validate_identity(
    format_version: object, release: object, generation: object, fingerprint: object
) -> BuildIdentity:
    if type(format_version) is not int or format_version != BUILD_FORMAT:
        raise BuildIdentityError("Unknown or missing framework build format.")
    version_parts(release)
    if type(generation) is not int or generation <= LEGACY_GENERATION:
        raise BuildIdentityError("Invalid framework compatibility generation.")
    if not isinstance(fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None:
        raise BuildIdentityError("Invalid or missing full framework SHA-256.")
    return BuildIdentity(BUILD_FORMAT, cast(str, release), generation, fingerprint)


def _assignment(node: ast.stmt) -> tuple[str, ast.expr] | None:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id, node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        return node.target.id, node.value
    return None


def literal_assignments(data: bytes, *, strict: bool = False) -> dict[str, object]:
    try:
        nodes = ast.parse(data).body
        result: dict[str, object] = {}
        for node in nodes:
            assignment = _assignment(node)
            if assignment is None:
                if strict:
                    raise BuildIdentityError("Build identity must contain only fixed literal assignments.")
                continue
            name, value = assignment
            if strict and name in result:
                raise BuildIdentityError("Duplicate build identity field.")
            if strict or name in {"WEB_VERSION_TEXT", "WEB_VERSION", "_COMPATIBILITY_GENERATION"}:
                result[name] = ast.literal_eval(value)
        return result
    except (SyntaxError, ValueError, TypeError, UnicodeError) as exc:
        raise BuildIdentityError("Cannot parse framework identity literals.") from exc


def parse_identity(data: bytes) -> BuildIdentity:
    fields = literal_assignments(data, strict=True)
    if fields.keys() != _FIELDS:
        raise BuildIdentityError("Missing or unexpected framework build identity fields.")
    return validate_identity(
        fields["FORMAT_VERSION"],
        fields["RELEASE_VERSION"],
        fields["COMPATIBILITY_GENERATION"],
        fields["CONTENT_SHA256"],
    )


def identity_text(identity: BuildIdentity) -> str:
    return (
        "# AUTO-GENERATED; use build_scripts/generators/provider_build.py.\n"
        f"FORMAT_VERSION = {identity.format_version}\n"
        f'RELEASE_VERSION = "{identity.release_version}"\n'
        f"COMPATIBILITY_GENERATION = {identity.generation}\n"
        f'CONTENT_SHA256 = "{identity.fingerprint}"\n'
    )


def framework_paths(manifest: Mapping[str, object]) -> tuple[str, ...]:
    build = manifest.get("build")
    raw = cast(Mapping[str, object], build).get("paths") if isinstance(build, Mapping) else None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in cast(list[object], raw)):
        raise BuildIdentityError("Manifest must contain explicit build.paths.")
    paths = cast(list[str], raw)
    if len(paths) != len(set(paths)):
        raise BuildIdentityError("Duplicate manifest path.")
    for path in paths:
        _validate_path(path)
    result = tuple(sorted(path.removeprefix("nexus_web/") for path in paths if path.startswith("nexus_web/")))
    return checked_paths(result)


def _validate_path(path: str) -> None:
    parsed = PurePosixPath(path)
    if (
        not path
        or not parsed.parts
        or parsed.is_absolute()
        or ".." in parsed.parts
        or "\\" in path
        or ":" in path
        or parsed.as_posix() != path
    ):
        raise BuildIdentityError(f"Non-canonical or escaping delivery path: {path}")


def checked_paths(paths: Iterable[str]) -> tuple[str, ...]:
    result = tuple(sorted(paths))
    if len(result) != len(set(result)):
        raise BuildIdentityError("Duplicate framework delivery path.")
    for path in result:
        _validate_path(path)
    if BUILD_RECORD not in result or RELEASE_RECORD not in result:
        raise BuildIdentityError("Framework manifest must include both identity records.")
    return result


def read_delivery_file(root: Path, path: str) -> bytes:
    source = root / path
    try:
        resolved = source.resolve(strict=True)
        if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
            raise BuildIdentityError(f"Delivery path is not a contained file: {path}")
        return resolved.read_bytes()
    except OSError as exc:
        raise BuildIdentityError(f"Cannot read framework delivery file: {path}") from exc


def _require_lf(path: str, data: bytes) -> None:
    # UTF-8 without NUL is text, irrespective of extension. Native bytes stay raw.
    if b"\x00" in data:
        return
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return
    if b"\r" in data:
        raise BuildIdentityError(f"Framework text must use LF bytes: {path}")


def content_fingerprint(paths: Iterable[str], read: Callable[[str], bytes]) -> str:
    import hashlib

    total = hashlib.sha256(b"nexus-web-provider-build\x00v1\x00")
    for path in checked_paths(paths):
        if path == BUILD_RECORD:
            continue
        data = read(path)
        _require_lf(path, data)
        if path in _NON_EXECUTABLE:
            continue
        encoded = path.encode("utf-8")
        total.update(len(encoded).to_bytes(8, "big"))
        total.update(encoded)
        total.update(hashlib.sha256(data).digest())
    return total.hexdigest()


def check_delivery(
    root: Path,
    paths: Iterable[str],
    *,
    expected: BuildIdentity | None = None,
    exact_files: bool = False,
) -> BuildIdentity:
    frozen_paths = checked_paths(paths)
    if exact_files:
        actual = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
        if actual != set(frozen_paths):
            raise BuildIdentityError("Delivered framework file set differs from the frozen manifest.")
    return check_delivery_reader(frozen_paths, lambda path: read_delivery_file(root, path), expected=expected)


def check_delivery_reader(
    paths: Iterable[str], read: Callable[[str], bytes], *, expected: BuildIdentity | None = None
) -> BuildIdentity:
    record = read(BUILD_RECORD)
    _require_lf(BUILD_RECORD, record)
    identity = parse_identity(record)
    if expected is not None and identity != expected:
        raise BuildIdentityError("Framework identity changed during delivery.")
    projection = literal_assignments(read(RELEASE_RECORD))
    if projection.get("WEB_VERSION_TEXT") != identity.release_version or projection.get("WEB_VERSION") != version_parts(
        identity.release_version
    ):
        raise BuildIdentityError("Framework version projection differs from build identity.")
    if content_fingerprint(paths, read) != identity.fingerprint:
        raise BuildIdentityError("Stale framework build identity: content SHA-256 differs; regenerate before delivery.")
    return identity
