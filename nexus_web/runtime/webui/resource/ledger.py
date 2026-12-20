"""File-backed resource ledger for trusted local WebUI documents."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, MutableMapping
from pathlib import Path
from typing import TypeAlias, TypeGuard, cast

from ....contracts.errors import RECOVERABLE_EXCEPTIONS, WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ....identity.paths import runtime_cache_root
from ....identity.resolution import shared_namespace
from ....sharing import get_or_create_owned_state
from .async_cleanup import enqueue_resource_file_deletions
from .issue import WebResourceDataWriter, publish_resource_data, publish_resource_manifest
from .ledger_file import register_data_file_with_writer
from .manifest import (
    MANIFEST_FILE_SUFFIX,
    delete_manifest_payload,
    delete_old_temp_files,
    delete_orphan_data_files,
    new_resource_token,
    resource_key,
    resource_token_digest,
    unlink_if_present,
)
from .protocol import WebUIResourceRef, parse_resource_ref, resource_ref_to_json
from .types import (
    DEFAULT_RESOURCE_TTL_SECONDS,
    DEFAULT_RESOURCE_UPLOAD_TTL_SECONDS,
    RESOURCE_DOCUMENT_MAX_BYTES,
    RESOURCE_MANIFEST_VERSION,
    RESOURCE_MAX_BYTES,
    RESOURCE_MAX_DELIVERED_BYTES_PER_WINDOW,
    RESOURCE_MAX_IN_FLIGHT_BYTES,
    RESOURCE_MAX_IN_FLIGHT_READS,
    RESOURCE_ROLLING_DELIVERY_WINDOW_SECONDS,
    RESOURCE_TOKEN_BYTES,
    RESOURCE_TOKEN_LENGTH,
    RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES,
    RESOURCE_UPLOAD_MAX_BYTES,
    WebResourceBinding,
    WebResourceGroomingReport,
    WebResourceIssue,
    WebResourceRecord,
    WebResourceUploadIssue,
    WebResourceUploadRecord,
    same_resource_document,
)

_RESOURCE_LEDGER_NAMESPACE = shared_namespace("runtime")
_RESOURCE_LEDGER_NAME = "web_resources"
_CACHE_DIR_NAME = "resources"
_MANIFEST_DIR_NAME = "manifests"
_DATA_DIR_NAME = "data"
_TMP_DIR_NAME = "tmp"
_RESOURCE_REF_REQUIRED_FIELDS = frozenset(("resourceId", "kind", "mime", "byteLength", "revision"))
_DEFAULT_ORPHAN_MIN_AGE_SECONDS = 24.0 * 60.0 * 60.0
_Clock: TypeAlias = Callable[[], float]
_StoredRecord: TypeAlias = WebResourceRecord | WebResourceUploadRecord
_ResourceStore: TypeAlias = MutableMapping[str, _StoredRecord]


def resource_cache_root() -> Path:
    """Return the helper-visible resource cache root."""

    return runtime_cache_root() / _CACHE_DIR_NAME


def get_web_resource_ledger() -> WebResourceLedger:
    """Return a ledger bound to the process-wide Web resource cache."""

    return WebResourceLedger(cache_root=resource_cache_root())


def binding_from_session(session: WebSessionInfo) -> WebResourceBinding:
    """Return a resource binding for the current document of one session."""

    if session.document_id is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resources require an active document.",
        )
    return WebResourceBinding(
        plugin_id=session.plugin_id,
        client_key=session.client_key,
        window_key=session.window_key,
        session_id=session.session_id,
        document_id=session.document_id,
        surface_id=session.surface_id,
        browser_state_key=session.browser_state_key,
        connection_epoch=session.connection_epoch,
    )


def groom_web_resource_cache() -> WebResourceGroomingReport:
    """Groom stale resource manifests and orphan files in the default cache."""

    return get_web_resource_ledger().groom()


def discard_web_resources_for_session(session: WebSessionInfo) -> None:
    """Discard resources owned by one session/document lifecycle."""

    get_web_resource_ledger().discard_session(session=session, async_unlink=True)


def discard_web_resources_for_client(*, plugin_id: str, client_key: str) -> None:
    """Discard resources owned by one plugin client."""

    get_web_resource_ledger().discard_client(plugin_id=plugin_id, client_key=client_key)


class WebResourceLedger:
    """Publish resource data files and token-hashed manifests under one cache root."""

    def __init__(
        self,
        *,
        cache_root: Path | str,
        store: _ResourceStore | None = None,
        clock: _Clock | None = None,
    ) -> None:
        self.cache_root = Path(cache_root).expanduser()
        self._store = store if store is not None else _resource_store()
        self._clock = clock or time.time

    @property
    def manifest_dir(self) -> Path:
        return self.cache_root / _MANIFEST_DIR_NAME

    @property
    def data_dir(self) -> Path:
        return self.cache_root / _DATA_DIR_NAME

    @property
    def tmp_dir(self) -> Path:
        return self.cache_root / _TMP_DIR_NAME

    def register_bytes(
        self,
        *,
        binding: WebResourceBinding,
        resource_id: str,
        kind: str,
        mime: str,
        data: bytes,
        ttl_seconds: float = DEFAULT_RESOURCE_TTL_SECONDS,
        extra: dict[str, JSONValue] | None = None,
    ) -> WebResourceIssue:
        """Register bytes, advance the resource revision, and publish a manifest."""

        byte_length = len(data)
        resource_key_value = resource_key(binding=binding, resource_id=resource_id)
        previous = self._store.get(resource_key_value)
        previous_record = previous if _is_resource_record(previous) else None
        ref = self._resource_ref_for_registration(
            resource_id=resource_id,
            kind=kind,
            mime=mime,
            byte_length=byte_length,
            revision=previous_record.ref.revision + 1 if previous_record is not None else 1,
            extra=extra,
        )
        self._enforce_registration_budgets(
            binding=binding,
            byte_length=byte_length,
            resource_key=resource_key_value,
            ttl_seconds=ttl_seconds,
        )
        self._ensure_directories()
        record, issue = publish_resource_data(
            tmp_dir=self.tmp_dir,
            data_dir=self.data_dir,
            manifest_dir=self.manifest_dir,
            binding=binding,
            resource_key=resource_key_value,
            ref=ref,
            data=data,
            ttl_seconds=ttl_seconds,
            clock=self._clock,
        )
        self._commit_resource_record(previous=previous_record, record=record)
        return issue

    def register_data_file(
        self,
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
        return register_data_file_with_writer(
            self,
            binding=binding,
            resource_id=resource_id,
            kind=kind,
            mime=mime,
            byte_length=byte_length,
            writer=writer,
            ttl_seconds=ttl_seconds,
            extra=extra,
        )

    def issue_upload(
        self,
        *,
        binding: WebResourceBinding,
        byte_length: int,
        mime: str,
        ttl_seconds: float = DEFAULT_RESOURCE_UPLOAD_TTL_SECONDS,
    ) -> WebResourceUploadIssue:
        """Mint one pending upload capability bound to the current document."""

        from .upload_ledger import issue_upload

        return issue_upload(self, binding=binding, byte_length=byte_length, mime=mime, ttl_seconds=ttl_seconds)

    def current_ref(self, *, binding: WebResourceBinding, resource_id: str) -> WebUIResourceRef | None:
        """Return the current live descriptor for one document-bound resource."""

        record = self._current_record(binding=binding, resource_id=resource_id)
        return record.ref if record is not None else None

    def stored_ref(self, *, binding: WebResourceBinding, resource_id: str) -> WebUIResourceRef | None:
        """Return the stored descriptor for revision comparison, even after token expiry."""

        record = self._stored_resource_record(binding=binding, resource_id=resource_id)
        return record.ref if record is not None else None

    def signed_url_for_ref(
        self,
        *,
        binding: WebResourceBinding,
        ref: WebUIResourceRef,
        ttl_seconds: float = DEFAULT_RESOURCE_TTL_SECONDS,
    ) -> WebResourceIssue | None:
        """Return or refresh a capability URL issue for a live resource revision."""

        record = self._record_for_ref(binding=binding, ref=ref)
        if record is None:
            return None
        now = self._clock()
        manifest_path, data_path = self._record_paths(record)
        if record.expires_at_unix > now and manifest_path.is_file() and data_path.is_file():
            return WebResourceIssue(
                ref=record.ref,
                token=record.token,
                token_digest=record.token_digest,
                manifest_path=manifest_path,
                data_path=data_path,
                expires_at_unix=record.expires_at_unix,
            )
        if not data_path.is_file():
            self._delete_record_manifest(record)
            self._store.pop(record.resource_key, None)
            return None
        self._enforce_registration_budgets(
            binding=binding,
            byte_length=record.ref.byte_length,
            resource_key=record.resource_key,
            ttl_seconds=ttl_seconds,
        )
        self._delete_record_manifest(record)
        refreshed, issue = publish_resource_manifest(
            tmp_dir=self.tmp_dir,
            data_dir=self.data_dir,
            manifest_dir=self.manifest_dir,
            binding=binding,
            resource_key=record.resource_key,
            ref=record.ref,
            data_filename_value=record.data_filename,
            ttl_seconds=ttl_seconds,
            clock=self._clock,
        )
        self._store[record.resource_key] = refreshed
        return issue

    def _resource_ref_for_registration(
        self,
        *,
        resource_id: str,
        kind: str,
        mime: str,
        byte_length: int,
        revision: int,
        extra: dict[str, JSONValue] | None,
    ) -> WebUIResourceRef:
        extra_payload = dict(extra or {})
        if _RESOURCE_REF_REQUIRED_FIELDS.intersection(extra_payload):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "Web resource optional fields must not override resourceRef fields.",
            )
        return parse_resource_ref(
            {
                "resourceId": _normalized_required_text(resource_id, label="resource_id"),
                "kind": _normalized_required_text(kind, label="kind"),
                "mime": _normalized_required_text(mime, label="mime"),
                "byteLength": byte_length,
                "revision": revision,
                **extra_payload,
            }
        )

    def _enforce_registration_budgets(
        self,
        *,
        binding: WebResourceBinding,
        byte_length: int,
        resource_key: str,
        ttl_seconds: float,
    ) -> None:
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "Web resource TTL must be positive.",
            )
        if byte_length > RESOURCE_MAX_BYTES:
            raise WebSessionError(
                WebSessionErrorCode.RESOURCE_BUDGET_EXCEEDED,
                "Web resource exceeds the per-resource byte budget.",
            )
        projected_total = self._document_total_bytes(binding, excluding_resource_key=resource_key) + byte_length
        if projected_total > RESOURCE_DOCUMENT_MAX_BYTES:
            raise WebSessionError(
                WebSessionErrorCode.RESOURCE_BUDGET_EXCEEDED,
                "Web document exceeds the resource byte budget.",
            )

    def revoke_resource(self, *, binding: WebResourceBinding, resource_id: str) -> bool:
        """Revoke the current resource revision after deleting its stored files."""

        resource_key_value = resource_key(binding=binding, resource_id=resource_id)
        record = self._store.get(resource_key_value)
        if not _is_resource_record(record):
            return False
        self._delete_record_files(record)
        self._store.pop(resource_key_value, None)
        return True

    def discard_session(self, *, session: WebSessionInfo, async_unlink: bool = False) -> int:
        """Delete every resource owned by one Web session."""

        return self._discard_records(
            lambda record: (
                record.binding.plugin_id == session.plugin_id
                and record.binding.client_key == session.client_key
                and record.binding.session_id == session.session_id
            ),
            async_unlink=async_unlink,
        )

    def discard_client(self, *, plugin_id: str, client_key: str) -> int:
        """Delete every resource owned by one plugin client."""

        return self._discard_records(
            lambda record: record.binding.plugin_id == plugin_id and record.binding.client_key == client_key,
        )

    def manifest_path_for_token(self, token: str) -> Path:
        """Return the manifest path addressed by one resource token."""

        try:
            token_digest = resource_token_digest(token)
        except ValueError as exc:
            raise WebSessionError(
                WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
                "Web resource token is not available.",
            ) from exc
        return self.manifest_dir / f"{token_digest}{MANIFEST_FILE_SUFFIX}"

    def read_upload_manifest_for_token(self, token: str) -> dict[str, JSONValue]:
        """Read a pending upload manifest, expiring it first if its TTL has elapsed."""

        from .upload_ledger import read_upload_manifest_for_token

        return read_upload_manifest_for_token(self, token)

    def groom(self, *, orphan_min_age_seconds: float = _DEFAULT_ORPHAN_MIN_AGE_SECONDS) -> WebResourceGroomingReport:
        """Delete expired manifests, invalid manifests, old orphan data, and old temp files."""

        from .ledger_grooming import groom

        return groom(self, orphan_min_age_seconds=orphan_min_age_seconds)

    def _ensure_directories(self) -> None:
        from .cache_security import ensure_resource_cache_directory

        for directory in (self.cache_root, self.manifest_dir, self.data_dir, self.tmp_dir):
            ensure_resource_cache_directory(directory)

    def _stored_record(self, resource_key: str) -> _StoredRecord | None:
        return self._store.get(resource_key)

    def _put_stored_record(self, record: _StoredRecord) -> None:
        self._store[record.resource_key] = record

    def _commit_resource_record(
        self,
        *,
        previous: WebResourceRecord | None,
        record: WebResourceRecord,
    ) -> None:
        if previous is not None:
            try:
                self._delete_record_files(previous)
            except RECOVERABLE_EXCEPTIONS as exc:
                try:
                    self._delete_record_files(record)
                except RECOVERABLE_EXCEPTIONS as rollback_error:
                    exc.add_note(f"New Web resource rollback also failed: {rollback_error}")
                raise
        self._store[record.resource_key] = record

    def _pop_stored_record(self, resource_key: str) -> _StoredRecord | None:
        return self._store.pop(resource_key, None)

    def _has_stored_record(self, resource_key: str) -> bool:
        return resource_key in self._store

    def _stored_records(self) -> tuple[_StoredRecord, ...]:
        return tuple(self._store.values())

    def _document_total_bytes(self, binding: WebResourceBinding, *, excluding_resource_key: str) -> int:
        return sum(
            record.ref.byte_length
            for key, record in tuple(self._store.items())
            if key != excluding_resource_key
            and _is_resource_record(record)
            and not (record.expires_at_unix <= self._clock())
            and same_resource_document(record.binding, binding)
        )

    def _discard_records(
        self,
        predicate: Callable[[_StoredRecord], bool],
        *,
        async_unlink: bool = False,
    ) -> int:
        if async_unlink:
            return self._discard_records_async(predicate)
        count = 0
        errors: list[Exception] = []
        for key, record in tuple(self._store.items()):
            if not predicate(record):
                continue
            try:
                if self._discard_record(key, record):
                    count += 1
            except RECOVERABLE_EXCEPTIONS as exc:
                errors.append(exc)
        if errors:
            for cleanup_error in errors[1:]:
                errors[0].add_note(f"Additional Web resource cleanup failed: {cleanup_error}")
            raise errors[0]
        return count

    def _discard_records_async(self, predicate: Callable[[_StoredRecord], bool]) -> int:
        count = 0
        paths: list[Path] = []
        for key, record in tuple(self._store.items()):
            if not predicate(record) or (not _is_resource_record(record) and not _is_upload_record(record)):
                continue
            self._store.pop(key, None)
            paths.extend(self._record_paths(record))
            count += 1
        if paths:
            enqueue_resource_file_deletions(paths)
        return count

    def _delete_record_files(self, record: WebResourceRecord) -> None:
        self._delete_stored_record_files(record)

    def _delete_record_manifest(self, record: WebResourceRecord) -> None:
        unlink_if_present(self._record_paths(record)[0])

    def _delete_upload_record_files(self, record: WebResourceUploadRecord) -> None:
        self._delete_stored_record_files(record)

    def _delete_manifest_payload(self, manifest: dict[str, JSONValue], *, manifest_path: Path) -> None:
        delete_manifest_payload(data_dir=self.data_dir, manifest=manifest, manifest_path=manifest_path)

    def _delete_orphan_data_files(self, referenced_data: set[str], *, now: float, min_age_seconds: float) -> int:
        return delete_orphan_data_files(self.data_dir, referenced_data, now=now, min_age_seconds=min_age_seconds)

    def _delete_old_temp_files(self, *, now: float, min_age_seconds: float) -> int:
        return delete_old_temp_files(self.tmp_dir, now=now, min_age_seconds=min_age_seconds)

    def _discard_missing_store_records(self, *, now: float) -> None:
        for key, record in tuple(self._store.items()):
            if _is_upload_record(record):
                manifest_path, data_path = self._record_paths(record)
                if record.expires_at_unix <= now:
                    self._delete_upload_record_files(record)
                    self._store.pop(key, None)
                elif not manifest_path.is_file() and not data_path.is_file():
                    self._store.pop(key, None)
                continue
            if not _is_resource_record(record) or (
                record.expires_at_unix <= now or not self._record_paths(record)[0].is_file()
            ):
                self._store.pop(key, None)

    def _current_record(self, *, binding: WebResourceBinding, resource_id: str) -> WebResourceRecord | None:
        record = self._stored_resource_record(binding=binding, resource_id=resource_id)
        if record is None or record.expires_at_unix <= self._clock() or not self._record_paths(record)[0].is_file():
            return None
        return record

    def _record_for_ref(self, *, binding: WebResourceBinding, ref: WebUIResourceRef) -> WebResourceRecord | None:
        record = self._stored_resource_record(binding=binding, resource_id=ref.resource_id)
        if record is None or record.ref.revision != ref.revision:
            return None
        if resource_ref_to_json(record.ref) != resource_ref_to_json(ref):
            return None
        return record

    def _stored_resource_record(self, *, binding: WebResourceBinding, resource_id: str) -> WebResourceRecord | None:
        record = self._store.get(resource_key(binding=binding, resource_id=resource_id))
        return record if _is_resource_record(record) and same_resource_document(record.binding, binding) else None

    def _discard_record(self, key: str, record: _StoredRecord) -> bool:
        if _is_upload_record(record):
            self._delete_upload_record_files(record)
            self._store.pop(key, None)
            return True
        if not _is_resource_record(record):
            return False
        self._delete_record_files(record)
        self._store.pop(key, None)
        return True

    def _record_paths(self, record: _StoredRecord) -> tuple[Path, Path]:
        return self.manifest_dir / record.manifest_filename, self.data_dir / record.data_filename

    def _delete_stored_record_files(self, record: _StoredRecord) -> None:
        for path in self._record_paths(record):
            unlink_if_present(path)


def _resource_store() -> _ResourceStore:
    raw = get_or_create_owned_state(
        namespace=_RESOURCE_LEDGER_NAMESPACE,
        name=_RESOURCE_LEDGER_NAME,
        state_kind="runtime.webui.resource_ledger",
        state_abi=1,
        factory=_new_resource_store,
    )
    if isinstance(raw, MutableMapping):
        return cast(_ResourceStore, raw)
    raise RuntimeError("Web resource ledger shared slot is not a mutable mapping.")


def _new_resource_store() -> object:
    return {}


def _normalized_required_text(value: str, *, label: str) -> str:
    normalized = str(value).strip()
    if not normalized or "\0" in normalized:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web resource {label} is invalid.")
    return normalized


def _is_resource_record(value: object) -> TypeGuard[WebResourceRecord]:
    return isinstance(value, WebResourceRecord)


def _is_upload_record(value: object) -> TypeGuard[WebResourceUploadRecord]:
    return isinstance(value, WebResourceUploadRecord)


__all__ = [
    "DEFAULT_RESOURCE_TTL_SECONDS",
    "DEFAULT_RESOURCE_UPLOAD_TTL_SECONDS",
    "RESOURCE_DOCUMENT_MAX_BYTES",
    "RESOURCE_MANIFEST_VERSION",
    "RESOURCE_MAX_BYTES",
    "RESOURCE_MAX_DELIVERED_BYTES_PER_WINDOW",
    "RESOURCE_MAX_IN_FLIGHT_BYTES",
    "RESOURCE_MAX_IN_FLIGHT_READS",
    "RESOURCE_ROLLING_DELIVERY_WINDOW_SECONDS",
    "RESOURCE_TOKEN_BYTES",
    "RESOURCE_TOKEN_LENGTH",
    "RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES",
    "RESOURCE_UPLOAD_MAX_BYTES",
    "WebResourceBinding",
    "WebResourceDataWriter",
    "WebResourceGroomingReport",
    "WebResourceIssue",
    "WebResourceLedger",
    "WebResourceRecord",
    "WebResourceUploadIssue",
    "WebResourceUploadRecord",
    "binding_from_session",
    "discard_web_resources_for_client",
    "discard_web_resources_for_session",
    "get_web_resource_ledger",
    "groom_web_resource_cache",
    "new_resource_token",
    "resource_cache_root",
    "resource_token_digest",
]
