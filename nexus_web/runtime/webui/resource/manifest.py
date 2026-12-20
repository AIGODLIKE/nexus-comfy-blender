"""Resource token, manifest, and filename helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
from pathlib import Path
from typing import NoReturn, cast

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue
from ...web_limits import WEBUI_MIME_MAX_LENGTH
from ..protocol_base import WebUIProtocolError
from .protocol import parse_resource_ref, resource_ref_to_json
from .types import (
    RESOURCE_MANIFEST_VERSION,
    RESOURCE_TOKEN_BYTES,
    RESOURCE_TOKEN_LENGTH,
    RESOURCE_UPLOAD_MAX_BYTES,
    WebResourceBinding,
    WebResourceRecord,
    WebResourceUploadRecord,
)

DATA_FILE_PREFIX = "res_"
DATA_FILE_SUFFIX = ".bin"
MANIFEST_FILE_SUFFIX = ".json"
TMP_FILE_SUFFIX = ".tmp"
_TOKEN_RE = re.compile(rf"^[A-Za-z0-9_-]{{{RESOURCE_TOKEN_LENGTH}}}$")
_TOKEN_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_DATA_FILENAME_RE = re.compile(rf"^{re.escape(DATA_FILE_PREFIX)}[0-9a-f]{{32}}{re.escape(DATA_FILE_SUFFIX)}$")
_MANIFEST_FILENAME_RE = re.compile(rf"^[0-9a-f]{{64}}{re.escape(MANIFEST_FILE_SUFFIX)}$")


def new_resource_token() -> str:
    """Return one 32-byte random, base64url-no-padding resource token."""

    raw = secrets.token_bytes(RESOURCE_TOKEN_BYTES)
    if len(raw) != RESOURCE_TOKEN_BYTES:
        raise RuntimeError("Web resource token source returned an invalid byte count.")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(token) != RESOURCE_TOKEN_LENGTH:
        raise RuntimeError("Web resource token encoding drifted from the 43-character contract.")
    validate_resource_token(token)
    return token


def resource_token_digest(token: str) -> str:
    """Return the SHA-256 hex digest used as the manifest file name stem."""

    normalized = validate_resource_token(token)
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def data_filename() -> str:
    return f"{DATA_FILE_PREFIX}{secrets.token_hex(16)}{DATA_FILE_SUFFIX}"


def validate_resource_token(token: str) -> str:
    """Return ``token`` only when it matches the base64url no-padding contract."""

    if not _TOKEN_RE.fullmatch(token):
        raise ValueError("Web resource token is invalid.")
    return token


def is_valid_data_filename(value: str) -> bool:
    return _DATA_FILENAME_RE.fullmatch(value) is not None


def is_valid_manifest_filename(value: str) -> bool:
    return _MANIFEST_FILENAME_RE.fullmatch(value) is not None


def json_data_filename(value: JSONValue | None) -> str | None:
    candidate = json_string(value)
    if candidate is None or not is_valid_data_filename(candidate):
        return None
    return candidate


def unlink_if_present(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return


def cleanup_failed_publication(path: Path) -> None:
    """Distinguish a rollback failure from the original publication error."""

    try:
        unlink_if_present(path)
    except OSError as exc:
        raise RuntimeError("Failed to clean up an incomplete Web resource publication.") from exc


def write_data_file(*, tmp_dir: Path, destination: Path, data: bytes) -> None:
    tmp = tmp_dir / f"{destination.name}.{secrets.token_hex(8)}{TMP_FILE_SUFFIX}"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, destination)
    except OSError:
        unlink_if_present(tmp)
        raise


def write_manifest_file(*, tmp_dir: Path, destination: Path, record: WebResourceRecord) -> None:
    tmp = tmp_dir / f"{destination.stem}.{secrets.token_hex(8)}{TMP_FILE_SUFFIX}"
    payload = manifest_payload(record)
    text = json_payload_text(payload)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, destination)
    except OSError:
        cleanup_failed_publication(tmp)
        raise


def write_upload_manifest_file(*, tmp_dir: Path, destination: Path, record: WebResourceUploadRecord) -> None:
    tmp = tmp_dir / f"{destination.stem}.{secrets.token_hex(8)}{TMP_FILE_SUFFIX}"
    payload = upload_manifest_payload(record)
    text = json_payload_text(payload)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, destination)
    except OSError:
        unlink_if_present(tmp)
        raise


def json_payload_text(payload: dict[str, JSONValue]) -> str:
    return json_dumps(payload) + "\n"


def json_dumps(payload: dict[str, JSONValue]) -> str:
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def delete_manifest_payload(*, data_dir: Path, manifest: dict[str, JSONValue], manifest_path: Path) -> None:
    unlink_if_present(manifest_path)
    data_filename = json_data_filename(manifest.get("dataFileName"))
    if data_filename is not None:
        unlink_if_present(data_dir / data_filename)


def delete_orphan_data_files(data_dir: Path, referenced_data: set[str], *, now: float, min_age_seconds: float) -> int:
    removed = 0
    for path in tuple(data_dir.glob(f"{DATA_FILE_PREFIX}*{DATA_FILE_SUFFIX}")):
        if path.name in referenced_data:
            continue
        try:
            age_seconds = now - path.stat().st_mtime
        except FileNotFoundError:
            continue
        if age_seconds < min_age_seconds:
            continue
        unlink_if_present(path)
        removed += 1
    return removed


def delete_old_temp_files(tmp_dir: Path, *, now: float, min_age_seconds: float) -> int:
    removed = 0
    for path in tuple(tmp_dir.glob(f"*{TMP_FILE_SUFFIX}")):
        try:
            age_seconds = now - path.stat().st_mtime
        except FileNotFoundError:
            continue
        if age_seconds < min_age_seconds:
            continue
        unlink_if_present(path)
        removed += 1
    return removed


def resource_key(*, binding: WebResourceBinding, resource_id: str) -> str:
    payload = "\0".join(
        (
            binding.plugin_id,
            binding.client_key,
            binding.window_key or "",
            binding.session_id,
            binding.document_id,
            binding.surface_id,
            binding.browser_state_key,
            resource_id,
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def manifest_payload(record: WebResourceRecord) -> dict[str, JSONValue]:
    binding = record.binding
    return {
        "version": RESOURCE_MANIFEST_VERSION,
        "binding": {
            "pluginId": binding.plugin_id,
            "clientKey": binding.client_key,
            "windowKey": binding.window_key,
            "sessionId": binding.session_id,
            "documentId": binding.document_id,
            "surfaceId": binding.surface_id,
            "browserStateKey": binding.browser_state_key,
            "connectionEpoch": binding.connection_epoch,
        },
        "resource": resource_ref_to_json(record.ref),
        "resourceKey": record.resource_key,
        "tokenSha256": record.token_digest,
        "mime": record.ref.mime,
        "byteLength": record.ref.byte_length,
        "expiresAtUnix": record.expires_at_unix,
        "createdAtUnix": record.created_at_unix,
        "dataFileName": record.data_filename,
    }


def upload_manifest_payload(record: WebResourceUploadRecord) -> dict[str, JSONValue]:
    binding = record.binding
    return {
        "version": RESOURCE_MANIFEST_VERSION,
        "direction": "upload",
        "state": "pending",
        "binding": {
            "pluginId": binding.plugin_id,
            "clientKey": binding.client_key,
            "windowKey": binding.window_key,
            "sessionId": binding.session_id,
            "documentId": binding.document_id,
            "surfaceId": binding.surface_id,
            "browserStateKey": binding.browser_state_key,
            "connectionEpoch": binding.connection_epoch,
        },
        "resourceId": record.resource_id,
        "resourceKey": record.resource_key,
        "tokenSha256": record.token_digest,
        "mime": record.mime,
        "byteLength": record.byte_length,
        "expiresAtUnix": record.expires_at_unix,
        "createdAtUnix": record.created_at_unix,
        "dataFileName": record.data_filename,
    }


# INTENTIONAL_KEEP: Read-side counterpart to manifest serialization, reserved
# for persisted-manifest recovery after schema validation.
def binding_from_manifest(manifest: dict[str, JSONValue]) -> WebResourceBinding:
    """Return the binding from an already validated persisted manifest."""

    raw = manifest.get("binding")
    binding = raw if isinstance(raw, dict) else {}
    values = cast(dict[str, JSONValue], binding)
    return WebResourceBinding(
        plugin_id=json_string(values.get("pluginId")) or "",
        client_key=json_string(values.get("clientKey")) or "",
        window_key=json_string(values.get("windowKey")),
        session_id=json_string(values.get("sessionId")) or "",
        document_id=json_string(values.get("documentId")) or "",
        surface_id=json_string(values.get("surfaceId")) or "",
        browser_state_key=json_string(values.get("browserStateKey")) or "",
        connection_epoch=int(json_number(values.get("connectionEpoch"), default=1.0)),
    )


def validate_resource_manifest(manifest: dict[str, JSONValue], *, expected_token_digest: str | None = None) -> None:
    """Validate the persisted manifest schema before it can influence IO."""

    _validate_manifest_version(manifest.get("version"))
    _validate_manifest_token_digest(manifest.get("tokenSha256"), expected_token_digest=expected_token_digest)
    if json_string(manifest.get("direction")) is not None:
        _raise_invalid_manifest()
    if json_data_filename(manifest.get("dataFileName")) is None:
        _raise_invalid_manifest()
    _validate_manifest_resource(manifest)
    _validate_manifest_timestamps(manifest)
    _validate_manifest_binding(manifest.get("binding"))


def validate_upload_manifest(manifest: dict[str, JSONValue], *, expected_token_digest: str | None = None) -> None:
    """Validate one pending upload manifest before it can influence IO."""

    _validate_manifest_version(manifest.get("version"))
    _validate_manifest_token_digest(manifest.get("tokenSha256"), expected_token_digest=expected_token_digest)
    if json_string(manifest.get("direction")) != "upload" or json_string(manifest.get("state")) != "pending":
        _raise_invalid_manifest()
    if json_data_filename(manifest.get("dataFileName")) is None:
        _raise_invalid_manifest()
    if json_string(manifest.get("resourceId")) is None or json_string(manifest.get("resourceKey")) is None:
        _raise_invalid_manifest()
    byte_length = _manifest_positive_int(manifest.get("byteLength"))
    if byte_length > RESOURCE_UPLOAD_MAX_BYTES:
        _raise_invalid_manifest()
    mime = json_string(manifest.get("mime"))
    if (
        mime is None
        or len(mime) > WEBUI_MIME_MAX_LENGTH
        or "/" not in mime
        or "\0" in mime
        or "\r" in mime
        or "\n" in mime
    ):
        _raise_invalid_manifest()
    _validate_manifest_timestamps(manifest)
    _validate_manifest_binding(manifest.get("binding"))


def _validate_manifest_version(value: JSONValue | None) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value != RESOURCE_MANIFEST_VERSION:
        _raise_invalid_manifest()


def _validate_manifest_token_digest(value: JSONValue | None, *, expected_token_digest: str | None) -> None:
    token_digest = json_string(value)
    if token_digest is None or _TOKEN_DIGEST_RE.fullmatch(token_digest) is None:
        _raise_invalid_manifest()
    if expected_token_digest is not None and token_digest != expected_token_digest:
        _raise_invalid_manifest()


def _validate_manifest_resource(manifest: dict[str, JSONValue]) -> None:
    byte_length = _manifest_non_negative_int(manifest.get("byteLength"))
    mime = json_string(manifest.get("mime"))
    if mime is None or json_string(manifest.get("resourceKey")) is None:
        _raise_invalid_manifest()
    try:
        ref = parse_resource_ref(manifest.get("resource"))
    except WebUIProtocolError as exc:
        raise _invalid_manifest_error() from exc
    if ref.byte_length != byte_length or ref.mime != mime:
        _raise_invalid_manifest()


def _validate_manifest_timestamps(manifest: dict[str, JSONValue]) -> None:
    _manifest_positive_number(manifest.get("expiresAtUnix"))
    _manifest_non_negative_number(manifest.get("createdAtUnix"))


def json_string(value: JSONValue | None) -> str | None:
    return value if isinstance(value, str) and value else None


def json_number(value: JSONValue | None, *, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    return default


def _validate_manifest_binding(value: JSONValue | None) -> None:
    if not isinstance(value, dict):
        _raise_invalid_manifest()
    values = cast(dict[str, JSONValue], value)
    for key in ("pluginId", "clientKey", "sessionId", "documentId", "surfaceId", "browserStateKey"):
        if json_string(values.get(key)) is None:
            _raise_invalid_manifest()
    window_key = values.get("windowKey")
    if window_key is not None and not isinstance(window_key, str):
        _raise_invalid_manifest()
    epoch = values.get("connectionEpoch")
    if not isinstance(epoch, int) or isinstance(epoch, bool) or epoch <= 0:
        _raise_invalid_manifest()


def _manifest_non_negative_int(value: JSONValue | None) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        _raise_invalid_manifest()
    return value


def _manifest_positive_int(value: JSONValue | None) -> int:
    number = _manifest_non_negative_int(value)
    if number <= 0:
        _raise_invalid_manifest()
    return number


def _manifest_positive_number(value: JSONValue | None) -> float:
    number = _manifest_non_negative_number(value)
    if number <= 0:
        _raise_invalid_manifest()
    return number


def _manifest_non_negative_number(value: JSONValue | None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        _raise_invalid_manifest()
    return float(value)


def _invalid_manifest_error() -> WebSessionError:
    return WebSessionError(WebSessionErrorCode.CORRUPT, "Web resource manifest is invalid.")


def _raise_invalid_manifest() -> NoReturn:
    raise _invalid_manifest_error()


__all__ = [
    "DATA_FILE_PREFIX",
    "DATA_FILE_SUFFIX",
    "MANIFEST_FILE_SUFFIX",
    "TMP_FILE_SUFFIX",
    "binding_from_manifest",
    "data_filename",
    "delete_manifest_payload",
    "delete_old_temp_files",
    "delete_orphan_data_files",
    "is_valid_data_filename",
    "is_valid_manifest_filename",
    "json_dumps",
    "json_data_filename",
    "json_number",
    "json_payload_text",
    "json_string",
    "manifest_payload",
    "new_resource_token",
    "resource_key",
    "resource_token_digest",
    "unlink_if_present",
    "validate_resource_manifest",
    "validate_resource_token",
    "validate_upload_manifest",
    "write_data_file",
    "write_manifest_file",
    "write_upload_manifest_file",
]
