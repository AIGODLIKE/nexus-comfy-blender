"""Bounded metadata for framework-owned preload resources; no runtime imports."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal, cast

PRELOAD_FORMAT_VERSION = 3
PRELOAD_MANIFEST_PATH = "identity/preload_resources.json"
PRELOAD_RESOURCE_DIRECTORY = "runtime/preload_resources"
LOCAL_PAGE_MIME_PATH = f"{PRELOAD_RESOURCE_DIRECTORY}/local_page_mime.txt"
MAX_PRELOAD_MANIFEST_BYTES = 16 * 1024
MAX_PRELOAD_ENTRIES = 32
MAX_PRELOAD_RESOURCE_BYTES = 256 * 1024
MAX_PRELOAD_TOTAL_BYTES = 512 * 1024


class PreloadResourceError(RuntimeError):
    """Framework preload content is missing, invalid, or from another build."""


@dataclass(frozen=True, slots=True)
class PreloadResourceEntry:
    order: int
    path: str
    format: Literal["javascript", "local-page-mime"]
    byte_length: int
    sha256: str


@dataclass(frozen=True, slots=True)
class PreloadManifest:
    format_version: int
    resources: tuple[PreloadResourceEntry, ...]
    total_bytes: int


def read_bounded_file(path: Path, limit: int) -> bytes:
    """Read at most the configured limit plus one overflow byte."""

    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise PreloadResourceError("Framework preload input exceeds its byte limit. Restart Blender.")
    return data


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PreloadResourceError("Duplicate preload metadata field. Restart Blender.")
        result[key] = value
    return result


def _fields(value: object, expected: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or value.keys() != expected:
        raise PreloadResourceError("Invalid preload metadata fields. Restart Blender.")
    return cast(dict[str, object], value)


def _resource_path(path: object, resource_format: str) -> str:
    if not isinstance(path, str):
        raise PreloadResourceError("Invalid preload resource path. Restart Blender.")
    parsed = PurePosixPath(path)
    if (
        parsed.parent.as_posix() != PRELOAD_RESOURCE_DIRECTORY
        or (parsed.suffix != ".js" if resource_format == "javascript" else path != LOCAL_PAGE_MIME_PATH)
        or parsed.as_posix() != path
        or "\\" in path
        or ":" in path
        or "\x00" in path
        or ".." in parsed.parts
    ):
        raise PreloadResourceError("Preload resource path is outside its resource directory. Restart Blender.")
    return path


def _entry(value: object, order: int) -> PreloadResourceEntry:
    data = _fields(value, {"order", "path", "format", "byte_length", "sha256"})
    if type(data["order"]) is not int or data["order"] != order:
        raise PreloadResourceError("Invalid preload resource order. Restart Blender.")
    resource_format = data["format"]
    if resource_format not in ("javascript", "local-page-mime"):
        raise PreloadResourceError("Unsupported preload resource format. Restart Blender.")
    validated_format: Literal["javascript", "local-page-mime"] = (
        "javascript" if resource_format == "javascript" else "local-page-mime"
    )
    path = _resource_path(data["path"], validated_format)
    length = data["byte_length"]
    if type(length) is not int or not 0 < length <= MAX_PRELOAD_RESOURCE_BYTES:
        raise PreloadResourceError("Invalid preload resource length. Restart Blender.")
    digest = data["sha256"]
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise PreloadResourceError("Invalid preload resource digest. Restart Blender.")
    return PreloadResourceEntry(order, path, validated_format, length, digest)


def _resources(entries: object) -> tuple[PreloadResourceEntry, ...]:
    if not isinstance(entries, list):
        raise PreloadResourceError("Invalid preload resource count. Restart Blender.")
    items = cast(list[object], entries)
    if not 0 < len(items) <= MAX_PRELOAD_ENTRIES:
        raise PreloadResourceError("Invalid preload resource count. Restart Blender.")
    resources = tuple(_entry(value, order) for order, value in enumerate(items))
    if len({entry.path for entry in resources}) != len(resources):
        raise PreloadResourceError("Duplicate preload resource path. Restart Blender.")
    if sum(entry.format == "local-page-mime" for entry in resources) != 1 or not any(
        entry.format == "javascript" for entry in resources
    ):
        raise PreloadResourceError("Missing preload resource category. Restart Blender.")
    return resources


def parse_preload_manifest(data: bytes) -> PreloadManifest:
    if len(data) > MAX_PRELOAD_MANIFEST_BYTES:
        raise PreloadResourceError("Preload metadata exceeds its byte limit. Restart Blender.")
    try:
        raw: object = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise PreloadResourceError("Cannot decode preload metadata. Restart Blender.") from exc
    fields = _fields(raw, {"format_version", "resources", "total_bytes"})
    if type(fields["format_version"]) is not int or fields["format_version"] != PRELOAD_FORMAT_VERSION:
        raise PreloadResourceError("Unsupported preload package format. Restart Blender.")
    resources = _resources(fields["resources"])
    total = sum(entry.byte_length for entry in resources)
    if type(fields["total_bytes"]) is not int or fields["total_bytes"] != total or total > MAX_PRELOAD_TOTAL_BYTES:
        raise PreloadResourceError("Invalid preload total byte length. Restart Blender.")
    return PreloadManifest(PRELOAD_FORMAT_VERSION, resources, total)
