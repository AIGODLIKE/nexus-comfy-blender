"""Upload-ticket helpers for the Web resource ledger."""

from __future__ import annotations

import json
import math
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue
from ...web_limits import WEBUI_MIME_MAX_LENGTH
from .manifest import (
    MANIFEST_FILE_SUFFIX,
    data_filename,
    json_number,
    new_resource_token,
    resource_key,
    resource_token_digest,
    validate_upload_manifest,
    write_upload_manifest_file,
)
from .types import (
    DEFAULT_RESOURCE_UPLOAD_TTL_SECONDS,
    RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES,
    RESOURCE_UPLOAD_MAX_BYTES,
    WebResourceBinding,
    WebResourceUploadIssue,
    WebResourceUploadRecord,
    same_resource_document,
)

if TYPE_CHECKING:
    from .ledger import WebResourceLedger


def issue_upload(
    ledger: WebResourceLedger,
    *,
    binding: WebResourceBinding,
    byte_length: int,
    mime: str,
    ttl_seconds: float = DEFAULT_RESOURCE_UPLOAD_TTL_SECONDS,
) -> WebResourceUploadIssue:
    """Mint one pending upload capability bound to the current document."""

    normalized_mime = _normalized_upload_mime(mime)
    _enforce_upload_budgets(ledger, binding=binding, byte_length=byte_length, ttl_seconds=ttl_seconds)
    ledger._ensure_directories()
    token = new_resource_token()
    token_digest = resource_token_digest(token)
    resource_id = _new_upload_resource_id(ledger, binding)
    resource_key_value = resource_key(binding=binding, resource_id=resource_id)
    now = ledger._clock()
    record = WebResourceUploadRecord(
        resource_key=resource_key_value,
        resource_id=resource_id,
        binding=binding,
        token=token,
        token_digest=token_digest,
        manifest_filename=f"{token_digest}{MANIFEST_FILE_SUFFIX}",
        data_filename=data_filename(),
        mime=normalized_mime,
        byte_length=byte_length,
        expires_at_unix=now + ttl_seconds,
        created_at_unix=now,
    )
    manifest_path = ledger.manifest_dir / record.manifest_filename
    data_path = ledger.data_dir / record.data_filename
    write_upload_manifest_file(tmp_dir=ledger.tmp_dir, destination=manifest_path, record=record)
    ledger._put_stored_record(record)
    return WebResourceUploadIssue(
        resource_id=resource_id,
        token=token,
        token_digest=token_digest,
        manifest_path=manifest_path,
        data_path=data_path,
        expires_at_unix=record.expires_at_unix,
        mime=record.mime,
        byte_length=record.byte_length,
    )


def read_upload_manifest_for_token(ledger: WebResourceLedger, token: str) -> dict[str, JSONValue]:
    """Read a pending upload manifest, expiring it first if its TTL has elapsed."""

    path = ledger.manifest_path_for_token(token)
    expected_token_digest = path.stem
    manifest = _read_upload_manifest_file(path, expected_token_digest=expected_token_digest)
    expires_at = json_number(manifest.get("expiresAtUnix"), default=0.0)
    if expires_at <= ledger._clock():
        ledger._delete_manifest_payload(manifest, manifest_path=path)
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
            "Web resource upload token is not available.",
        )
    return manifest


def _read_upload_manifest_file(path: Path, *, expected_token_digest: str) -> dict[str, JSONValue]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
            "Web resource upload token is not available.",
        ) from exc
    except json.JSONDecodeError as exc:
        raise WebSessionError(
            WebSessionErrorCode.CORRUPT,
            "Web resource upload manifest is invalid.",
        ) from exc
    if not isinstance(payload, dict):
        raise WebSessionError(WebSessionErrorCode.CORRUPT, "Web resource upload manifest is invalid.")
    manifest = cast(dict[str, JSONValue], payload)
    validate_upload_manifest(manifest, expected_token_digest=expected_token_digest)
    return manifest


def _enforce_upload_budgets(
    ledger: WebResourceLedger,
    *,
    binding: WebResourceBinding,
    byte_length: int,
    ttl_seconds: float,
) -> None:
    if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource upload TTL must be positive.",
        )
    if byte_length <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource upload byte length is invalid.",
        )
    if byte_length > RESOURCE_UPLOAD_MAX_BYTES:
        raise WebSessionError(
            WebSessionErrorCode.RESOURCE_BUDGET_EXCEEDED,
            "Web resource upload exceeds the per-upload byte budget.",
        )
    projected_total = _document_upload_total_bytes(ledger, binding) + byte_length
    if projected_total > RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES:
        raise WebSessionError(
            WebSessionErrorCode.RESOURCE_BUDGET_EXCEEDED,
            "Web document exceeds the resource upload byte budget.",
        )


def _document_upload_total_bytes(ledger: WebResourceLedger, binding: WebResourceBinding) -> int:
    total = 0
    now = ledger._clock()
    for record in ledger._stored_records():
        if not isinstance(record, WebResourceUploadRecord):
            continue
        if record.expires_at_unix <= now:
            continue
        if same_resource_document(record.binding, binding):
            total += record.byte_length
    return total


def _new_upload_resource_id(ledger: WebResourceLedger, binding: WebResourceBinding) -> str:
    for _ in range(8):
        candidate = f"upload.{secrets.token_hex(16)}"
        if not ledger._has_stored_record(resource_key(binding=binding, resource_id=candidate)):
            return candidate
    raise WebSessionError(
        WebSessionErrorCode.CORRUPT,
        "Web resource upload id generation failed.",
    )


def _normalized_upload_mime(value: str) -> str:
    normalized = str(value).strip()
    if (
        not normalized
        or len(normalized) > WEBUI_MIME_MAX_LENGTH
        or "/" not in normalized
        or "\0" in normalized
        or "\r" in normalized
        or "\n" in normalized
    ):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource upload mime is invalid.")
    return normalized


__all__ = ["issue_upload", "read_upload_manifest_for_token"]
