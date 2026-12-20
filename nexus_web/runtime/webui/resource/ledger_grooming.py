"""Cache grooming helpers for the Web resource ledger."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ....contracts.errors import WebSessionError
from ....contracts.json import JSONValue
from .manifest import (
    MANIFEST_FILE_SUFFIX,
    is_valid_manifest_filename,
    json_data_filename,
    json_number,
    unlink_if_present,
    validate_resource_manifest,
    validate_upload_manifest,
)
from .types import WebResourceGroomingReport

if TYPE_CHECKING:
    from .ledger import WebResourceLedger


def groom(ledger: WebResourceLedger, *, orphan_min_age_seconds: float) -> WebResourceGroomingReport:
    """Delete expired manifests, invalid manifests, old orphan data, and old temp files."""

    ledger._ensure_directories()
    now = ledger._clock()
    manifests_scanned = 0
    expired_removed = 0
    invalid_removed = 0
    referenced_data: set[str] = set()
    for path in tuple(ledger.manifest_dir.glob(f"*{MANIFEST_FILE_SUFFIX}")):
        manifests_scanned += 1
        if not is_valid_manifest_filename(path.name):
            unlink_if_present(path)
            invalid_removed += 1
            continue
        try:
            result = _read_grooming_manifest(path)
        except FileNotFoundError:
            continue
        if result is None:
            invalid_removed += 1
            continue
        manifest = result
        data_filename_value = json_data_filename(manifest.get("dataFileName"))
        if data_filename_value is None:
            unlink_if_present(path)
            invalid_removed += 1
            continue
        referenced_data.add(data_filename_value)
        expires_at = json_number(manifest.get("expiresAtUnix"), default=0.0)
        if expires_at > now:
            continue
        ledger._delete_manifest_payload(manifest, manifest_path=path)
        expired_removed += 1
    orphan_removed = ledger._delete_orphan_data_files(referenced_data, now=now, min_age_seconds=orphan_min_age_seconds)
    temp_removed = ledger._delete_old_temp_files(now=now, min_age_seconds=orphan_min_age_seconds)
    ledger._discard_missing_store_records(now=now)
    return WebResourceGroomingReport(
        manifests_scanned=manifests_scanned,
        expired_manifests_removed=expired_removed,
        invalid_manifests_removed=invalid_removed,
        orphan_data_files_removed=orphan_removed,
        temp_files_removed=temp_removed,
    )


def _read_grooming_manifest(path: Path) -> dict[str, JSONValue] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        unlink_if_present(path)
        return None
    if not isinstance(raw, dict):
        unlink_if_present(path)
        return None
    manifest = cast(dict[str, JSONValue], raw)
    try:
        validate_resource_manifest(manifest, expected_token_digest=path.stem)
    except WebSessionError:
        try:
            validate_upload_manifest(manifest, expected_token_digest=path.stem)
        except WebSessionError:
            unlink_if_present(path)
            return None
    return manifest


__all__ = ["groom"]
