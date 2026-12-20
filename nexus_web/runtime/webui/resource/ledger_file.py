"""Direct file-writer registration for the Web resource ledger."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol, TypeGuard, cast

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue
from .issue import WebResourceDataWriter, publish_resource_data_from_writer
from .manifest import resource_key
from .protocol import WebUIResourceRef
from .types import (
    DEFAULT_RESOURCE_TTL_SECONDS,
    WebResourceBinding,
    WebResourceIssue,
    WebResourceRecord,
    WebResourceUploadRecord,
)

_Clock = Callable[[], float]


class _FileLedgerTarget(Protocol):
    tmp_dir: Path
    data_dir: Path
    manifest_dir: Path
    _clock: _Clock

    def _resource_ref_for_registration(
        self,
        *,
        resource_id: str,
        kind: str,
        mime: str,
        byte_length: int,
        revision: int,
        extra: dict[str, JSONValue] | None,
    ) -> WebUIResourceRef: ...

    def _enforce_registration_budgets(
        self,
        *,
        binding: WebResourceBinding,
        byte_length: int,
        resource_key: str,
        ttl_seconds: float,
    ) -> None: ...

    def _ensure_directories(self) -> None: ...
    def _stored_record(self, resource_key: str) -> WebResourceRecord | WebResourceUploadRecord | None: ...
    def _commit_resource_record(
        self,
        *,
        previous: WebResourceRecord | None,
        record: WebResourceRecord,
    ) -> None: ...


def register_data_file_with_writer(
    target: object,
    *,
    binding: WebResourceBinding,
    resource_id: str,
    kind: str,
    mime: str,
    byte_length: int,
    writer: WebResourceDataWriter,
    ttl_seconds: float = DEFAULT_RESOURCE_TTL_SECONDS,
    extra: dict[str, JSONValue] | None = None,
) -> WebResourceIssue:
    """Register a resource whose data file is written directly by ``writer``."""

    ledger = cast(_FileLedgerTarget, target)
    if byte_length < 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource byte_length must be non-negative.",
        )
    resource_key_value = resource_key(binding=binding, resource_id=resource_id)
    previous = ledger._stored_record(resource_key_value)
    previous_record = previous if _is_resource_record(previous) else None
    ref = ledger._resource_ref_for_registration(
        resource_id=resource_id,
        kind=kind,
        mime=mime,
        byte_length=byte_length,
        revision=previous_record.ref.revision + 1 if previous_record is not None else 1,
        extra=extra,
    )
    ledger._enforce_registration_budgets(
        binding=binding,
        byte_length=byte_length,
        resource_key=resource_key_value,
        ttl_seconds=ttl_seconds,
    )
    ledger._ensure_directories()
    try:
        record, issue = publish_resource_data_from_writer(
            tmp_dir=ledger.tmp_dir,
            data_dir=ledger.data_dir,
            manifest_dir=ledger.manifest_dir,
            binding=binding,
            resource_key=resource_key_value,
            ref=ref,
            byte_length=byte_length,
            writer=writer,
            ttl_seconds=ttl_seconds,
            clock=ledger._clock,
        )
    except ValueError as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource writer produced invalid data.",
        ) from exc
    ledger._commit_resource_record(previous=previous_record, record=record)
    return issue


def _is_resource_record(value: object) -> TypeGuard[WebResourceRecord]:
    return isinstance(value, WebResourceRecord)


__all__ = ["register_data_file_with_writer"]
