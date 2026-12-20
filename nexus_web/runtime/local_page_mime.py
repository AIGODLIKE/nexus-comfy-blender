"""Validate the bounded local-page MIME data before preparing a snapshot."""

from __future__ import annotations

import re

from ..identity.preload import PreloadResourceError

MAX_MIME_DATA_BYTES = 32 * 1024
MAX_MIME_MAPPINGS = 256
MAX_UTF8_RULES = 32


def _mime(value: str, *, family: bool = False) -> bool:
    parts = value.split("/")
    return (
        len(value) <= 127
        and len(parts) == 2
        and all(
            (family and index == 1 and part == "*")
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*", part) is not None
            for index, part in enumerate(parts)
        )
    )


def _utf8_rules(record: list[str]) -> None:
    if (
        record[0] != "utf8"
        or not 1 <= len(record) - 1 <= MAX_UTF8_RULES
        or len({rule.lower() for rule in record[1:]}) != len(record) - 1
        or not all(_mime(rule, family=True) for rule in record[1:])
    ):
        raise PreloadResourceError("Invalid local-page MIME UTF-8 declarations. Restart Blender.")


def _mappings(records: list[list[str]]) -> None:
    invalid = "Invalid local-page MIME mappings. Restart Blender."
    count = records[0]
    if len(count) != 2 or count[0] != "mappings" or re.fullmatch(r"[1-9][0-9]{0,2}", count[1]) is None:
        raise PreloadResourceError(invalid)
    if int(count[1]) > MAX_MIME_MAPPINGS or len(records) - 1 != int(count[1]):
        raise PreloadResourceError(invalid)
    seen: set[str] = set()
    for record in records[1:]:
        if len(record) != 2 or re.fullmatch(r"[A-Za-z0-9]{1,32}", record[0]) is None or not _mime(record[1]):
            raise PreloadResourceError(invalid)
        extension = record[0].lower()
        if extension in seen:
            raise PreloadResourceError(invalid)
        seen.add(extension)


def validate_local_page_mime(content: bytes) -> None:
    """The versioned ASCII records contain only mappings and UTF-8 choices."""
    invalid = "Invalid local-page MIME data. Restart Blender."
    if not 0 < len(content) <= MAX_MIME_DATA_BYTES:
        raise PreloadResourceError(invalid)
    try:
        text = content.decode("ascii")
    except UnicodeError as exc:
        raise PreloadResourceError(invalid) from exc
    lines = text.split("\n")
    if len(lines) < 7 or lines.pop() != "" or lines[0] != "local-page-mime 1":
        raise PreloadResourceError(invalid)
    records = [line.split(" ") for line in lines[1:]]
    for record, name in zip(records[:2], ("fallback", "extensionless-main"), strict=True):
        if len(record) != 2 or record[0] != name or not _mime(record[1]):
            raise PreloadResourceError(invalid)
    _utf8_rules(records[2])
    _mappings(records[3:])
