"""Cache layout, breakpoint metadata, and cleanup for runtime downloads."""

from __future__ import annotations

import errno
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import filesystem_path
from .model import ErrorCode, RuntimeCompatibilityIdentity, write_json_text_atomic
from .transfer import (
    RemoteArtifact,
    TransferError,
    expect_int,
    expect_optional_str,
    expect_str,
    normalize_response_validator,
    strict_pairs,
)
from .update_model import identity_payload, parse_identity_fields

_PART_METADATA_KEYS: Final = frozenset(
    {
        "schema_version",
        "artifact_id",
        "url",
        "sha256",
        "size_bytes",
        "downloaded_bytes",
        "etag",
        "last_modified",
        "source_key",
        "platform",
        "arch",
        "cef_version",
        "chromium_version",
        "web_protocol",
        "bridge_abi",
        "runtime_revision",
        "nexus_web_ui_version",
    }
)
_PART_METADATA_MAX_BYTES: Final = 128 * 1024


def _cache_payload_groups(root: Path) -> dict[Path, tuple[Path, ...]]:
    groups: dict[Path, list[Path]] = {}
    if not root.is_dir() or root.is_symlink():
        return {}
    for source in root.iterdir():
        if source.is_symlink() or not source.is_dir():
            continue
        for path in source.iterdir():
            lock = _cache_payload_lock(path)
            if lock is not None:
                groups.setdefault(lock, []).append(path)
    return {lock: tuple(paths) for lock, paths in groups.items()}


def _cache_payload_lock(path: Path) -> Path | None:
    if not path.name.startswith("artifact-"):
        return None
    if not (path.is_file() or path.is_symlink()):
        return None
    for suffix in (".zip.part", ".part.json", ".zip"):
        if path.name.endswith(suffix):
            return path.with_name(path.name.removesuffix(suffix) + ".lock")
    return None


@dataclass(frozen=True, slots=True)
class ArtifactCachePaths:
    directory: Path
    part_path: Path
    part_json_path: Path
    zip_path: Path
    lock_path: Path


@dataclass(frozen=True, slots=True)
class PartMetadata:
    artifact_id: str
    url: str
    sha256: str
    size_bytes: int
    downloaded_bytes: int
    etag: str | None
    last_modified: str | None
    source_key: str
    runtime_revision: int
    nexus_web_ui_version: str
    identity: RuntimeCompatibilityIdentity


def artifact_download_cache_present(cache_root: Path) -> bool:
    """Only cache payloads, rather than persistent lock carriers, count."""
    root = filesystem_path(cache_root) / "downloads"
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        return True
    return any(paths for paths in _cache_payload_groups(root).values())


def clear_artifact_download_cache(cache_root: Path) -> bool:
    """Clear recognized idle payloads without replacing their lock objects."""
    root = filesystem_path(cache_root) / "downloads"
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        root.unlink()
        return True
    removed = 0
    blocked = 0
    for lock_path, paths in _cache_payload_groups(root).items():
        lock = SystemFileLock(lock_path, write_diagnostics=False)
        if not lock.acquire(blocking=False):
            blocked += 1
            continue
        try:
            for path in paths:
                if path.is_symlink() or path.is_file():
                    path.unlink()
                    removed += 1
        finally:
            lock.release()
    remaining = len(_cache_payload_groups(root))
    if blocked or remaining:
        raise OSError(
            errno.EBUSY,
            f"download cache cleanup incomplete: {max(blocked, remaining)} artifacts remain ({blocked} in use)",
        )
    return removed > 0


def artifact_cache_paths(cache_root: Path, source_key: str, artifact_id: str) -> ArtifactCachePaths:
    directory = filesystem_path(cache_root) / "downloads" / source_key
    artifact_key = f"artifact-{artifact_id}"
    return ArtifactCachePaths(
        directory=directory,
        part_path=directory / f"{artifact_key}.zip.part",
        part_json_path=directory / f"{artifact_key}.part.json",
        zip_path=directory / f"{artifact_key}.zip",
        lock_path=directory / f"{artifact_key}.lock",
    )


def read_part_metadata(path: Path) -> PartMetadata | None:
    if not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            encoded = handle.read(_PART_METADATA_MAX_BYTES + 1)
        if len(encoded) > _PART_METADATA_MAX_BYTES:
            return None
        raw: object = json.loads(encoded.decode("utf-8"), object_pairs_hook=strict_pairs)
    except (OSError, ValueError, RecursionError, TransferError):
        return None
    if not isinstance(raw, dict):
        return None
    payload: dict[str, object] = cast("dict[str, object]", raw)
    unknown = tuple(key for key in payload if key not in _PART_METADATA_KEYS)
    if unknown or frozenset(payload) != _PART_METADATA_KEYS:
        return None
    try:
        if expect_int(payload, "schema_version") != 2:
            return None
        identity = parse_identity_fields(payload, error=_metadata_identity_error)
        etag = expect_optional_str(payload, "etag")
        last_modified = expect_optional_str(payload, "last_modified")
        if normalize_response_validator(etag, last_modified) != (etag, last_modified):
            return None
        return PartMetadata(
            artifact_id=expect_str(payload, "artifact_id"),
            url=expect_str(payload, "url"),
            sha256=expect_str(payload, "sha256"),
            size_bytes=expect_int(payload, "size_bytes"),
            downloaded_bytes=expect_int(payload, "downloaded_bytes"),
            etag=etag,
            last_modified=last_modified,
            source_key=expect_str(payload, "source_key"),
            runtime_revision=expect_int(payload, "runtime_revision"),
            nexus_web_ui_version=expect_str(payload, "nexus_web_ui_version"),
            identity=identity,
        )
    except TransferError:
        return None


def write_part_metadata(path: Path, metadata: PartMetadata, *, durable: bool) -> None:
    payload: dict[str, object] = {
        "schema_version": 2,
        "artifact_id": metadata.artifact_id,
        "url": metadata.url,
        "sha256": metadata.sha256,
        "size_bytes": metadata.size_bytes,
        "downloaded_bytes": metadata.downloaded_bytes,
        "etag": metadata.etag,
        "last_modified": metadata.last_modified,
        "source_key": metadata.source_key,
        "runtime_revision": metadata.runtime_revision,
        "nexus_web_ui_version": metadata.nexus_web_ui_version,
    }
    payload.update(identity_payload(metadata.identity))
    text = json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    write_json_text_atomic(path, text, durable=durable)


def _metadata_identity_error(field: str) -> TransferError:
    return TransferError(ErrorCode.NO_PACKAGE, f"download metadata identity is invalid: {field}")


def metadata_matches(
    metadata: PartMetadata,
    *,
    artifact: RemoteArtifact,
    identity: RuntimeCompatibilityIdentity,
    source_key: str,
) -> bool:
    return (
        metadata.artifact_id == artifact.artifact_id
        and metadata.url == artifact.url
        and metadata.sha256 == artifact.sha256
        and metadata.size_bytes == artifact.size_bytes
        and metadata.source_key == source_key
        and metadata.runtime_revision == artifact.runtime_revision
        and metadata.nexus_web_ui_version == artifact.nexus_web_ui_version
        and metadata.identity == identity
    )


__all__ = ["artifact_download_cache_present", "clear_artifact_download_cache"]
