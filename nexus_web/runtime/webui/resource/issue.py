"""Publish signed resource issues and manifests."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable
from pathlib import Path

from ....contracts.errors import WebSessionError
from .manifest import (
    MANIFEST_FILE_SUFFIX,
    TMP_FILE_SUFFIX,
    cleanup_failed_publication,
    data_filename,
    new_resource_token,
    resource_token_digest,
    write_data_file,
    write_manifest_file,
)
from .protocol import WebUIResourceRef
from .types import WebResourceBinding, WebResourceIssue, WebResourceRecord

_Clock = Callable[[], float]
WebResourceDataWriter = Callable[[Path], None]


def publish_resource_data(
    *,
    tmp_dir: Path,
    data_dir: Path,
    manifest_dir: Path,
    binding: WebResourceBinding,
    resource_key: str,
    ref: WebUIResourceRef,
    data: bytes,
    ttl_seconds: float,
    clock: _Clock,
) -> tuple[WebResourceRecord, WebResourceIssue]:
    data_filename_value = data_filename()
    data_path = data_dir / data_filename_value
    write_data_file(tmp_dir=tmp_dir, destination=data_path, data=data)
    try:
        return publish_resource_manifest(
            tmp_dir=tmp_dir,
            data_dir=data_dir,
            manifest_dir=manifest_dir,
            binding=binding,
            resource_key=resource_key,
            ref=ref,
            data_filename_value=data_filename_value,
            ttl_seconds=ttl_seconds,
            clock=clock,
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        cleanup_failed_publication(data_path)
        raise


def publish_resource_data_from_writer(
    *,
    tmp_dir: Path,
    data_dir: Path,
    manifest_dir: Path,
    binding: WebResourceBinding,
    resource_key: str,
    ref: WebUIResourceRef,
    byte_length: int,
    writer: WebResourceDataWriter,
    ttl_seconds: float,
    clock: _Clock,
) -> tuple[WebResourceRecord, WebResourceIssue]:
    data_filename_value = data_filename()
    data_path = data_dir / data_filename_value
    tmp_path = tmp_dir / f"{data_filename_value}.{secrets.token_hex(8)}{TMP_FILE_SUFFIX}"
    data_published = False
    try:
        writer(tmp_path)
        if tmp_path.stat().st_size != byte_length:
            raise ValueError("Web resource writer produced an unexpected byte length.")
        os.replace(tmp_path, data_path)
        data_published = True
        return publish_resource_manifest(
            tmp_dir=tmp_dir,
            data_dir=data_dir,
            manifest_dir=manifest_dir,
            binding=binding,
            resource_key=resource_key,
            ref=ref,
            data_filename_value=data_filename_value,
            ttl_seconds=ttl_seconds,
            clock=clock,
        )
    except (OSError, RuntimeError, TypeError, ValueError, WebSessionError):
        cleanup_failed_publication(data_path if data_published else tmp_path)
        raise


def publish_resource_manifest(
    *,
    tmp_dir: Path,
    data_dir: Path,
    manifest_dir: Path,
    binding: WebResourceBinding,
    resource_key: str,
    ref: WebUIResourceRef,
    data_filename_value: str,
    ttl_seconds: float,
    clock: _Clock,
) -> tuple[WebResourceRecord, WebResourceIssue]:
    token = new_resource_token()
    token_digest = resource_token_digest(token)
    manifest_path = manifest_dir / f"{token_digest}{MANIFEST_FILE_SUFFIX}"
    data_path = data_dir / data_filename_value
    now = clock()
    record = WebResourceRecord(
        resource_key=resource_key,
        binding=binding,
        ref=ref,
        token=token,
        token_digest=token_digest,
        manifest_filename=manifest_path.name,
        data_filename=data_filename_value,
        expires_at_unix=now + ttl_seconds,
        created_at_unix=now,
    )
    write_manifest_file(tmp_dir=tmp_dir, destination=manifest_path, record=record)
    return record, _issue(record=record, manifest_path=manifest_path, data_path=data_path)


def _issue(*, record: WebResourceRecord, manifest_path: Path, data_path: Path) -> WebResourceIssue:
    return WebResourceIssue(
        ref=record.ref,
        token=record.token,
        token_digest=record.token_digest,
        manifest_path=manifest_path,
        data_path=data_path,
        expires_at_unix=record.expires_at_unix,
    )


__all__ = [
    "WebResourceDataWriter",
    "publish_resource_data",
    "publish_resource_data_from_writer",
    "publish_resource_manifest",
]
