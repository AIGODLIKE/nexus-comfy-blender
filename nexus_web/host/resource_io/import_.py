"""Discover directory files and normalize local paths into wire import items.

Extracted from ``host/input/external_files.py``. Batch decisions run through
:mod:`policy`, MIME and name handling through :mod:`mime`, and registration
through :mod:`publish`. Per-item size and type checks stay inline to preserve
the original order (size before type) and mime type narrowing. Directory scans
report incomplete traversal without changing the shared per-item publish path.

Every import source (drag, paste, pick, directory) leases items before
publication. Accepted items can then be released by a functional receipt,
session cleanup, or the lease expiry backstop.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, WebSessionError
from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo
from ...runtime.webui.resource.import_lease import ImportLeaseRegistry, get_import_lease_registry
from ...runtime.webui.resource.ledger import binding_from_session
from ...runtime.webui.resource.types import WebResourceBinding
from .errors import ResourceIORejectionCode
from .ids import new_item_id, new_resource_id
from .mime import clean_file_name, mime_for_path
from .operations import OperationCleanupHandle, ResourceOperationBinding, get_resource_operation_registry
from .policy import ImportPolicy, batch_rejection_code
from .publish import publish_local_file, rejection_code_for_publish_error


def scan_import_directory(
    *,
    root: Path | str,
    recursive: bool,
    max_directory_files: int,
) -> tuple[tuple[Path, ...], tuple[JSONValue, ...]]:
    """Collect importable paths while reporting incomplete directory scans."""

    root_path = Path(root)
    collected: list[Path] = []
    rejected: list[JSONValue] = []

    def record_scan_error(error: OSError) -> None:
        failed_path = Path(error.filename) if isinstance(error.filename, str) else root_path
        rejected.append(
            _rejected(
                clean_file_name(failed_path.name),
                ResourceIORejectionCode.UNREADABLE,
                "Directory could not be scanned.",
            )
        )

    for directory, _directory_names, file_names in os.walk(
        root_path,
        topdown=True,
        onerror=record_scan_error,
        followlinks=False,
    ):
        for file_name in file_names:
            if len(collected) >= max_directory_files:
                rejected.append(
                    _rejected(
                        clean_file_name(root_path.name),
                        ResourceIORejectionCode.TOO_MANY_FILES,
                        "Directory contains too many files.",
                    )
                )
                return tuple(collected), tuple(rejected)
            collected.append(Path(directory) / file_name)
        if not recursive:
            break
    return tuple(collected), tuple(rejected)


def prepare_import_items(
    *,
    session: WebSessionInfo,
    paths: tuple[Path | str, ...],
    policy: ImportPolicy,
    import_id: str,
    operation_id: str | None = None,
) -> tuple[list[JSONValue], list[JSONValue]]:
    """Validate and publish paths, returning (accepted files, rejected items).

    ``import_id`` must be the same id the caller embeds in the wire payload's
    ``importId`` field: it is also the key functional receipts
    (``reportImport``) use to release the lease this registers for every
    accepted item. A picker operation takes responsibility for rolling back
    the batch before any resources are published.
    """

    entries = [_path_entry(path) for path in paths]
    batch_bytes = sum(entry.byte_length or 0 for entry in entries if entry.path is not None)
    batch_code = batch_rejection_code(
        file_count=len(entries),
        batch_bytes=batch_bytes,
        policy=policy,
    )
    if batch_code is not None:
        message = _batch_message(batch_code)
        return ([], [_rejected(entry.name, batch_code, message) for entry in entries])
    leases = get_import_lease_registry()
    binding = binding_from_session(session)

    def cleanup() -> None:
        leases.discard_import(binding=binding, import_id=import_id)

    if operation_id is not None and not get_resource_operation_registry().add_cleanup_handle(
        operation_id=operation_id,
        binding=ResourceOperationBinding.from_session(session),
        handle=OperationCleanupHandle(cleanup=cleanup),
    ):
        raise RuntimeError("Resource IO operation cannot own the import batch.")
    files: list[JSONValue] = []
    rejected: list[JSONValue] = []
    try:
        for entry in entries:
            accepted, refusal = _prepare_single(
                entry=entry, policy=policy, leases=leases, binding=binding, import_id=import_id
            )
            if accepted is not None:
                files.append(accepted)
            elif refusal is not None:
                rejected.append(refusal)
    except RECOVERABLE_EXCEPTIONS:
        if operation_id is None:
            cleanup()
        raise
    return (files, rejected)


def discard_prepared_import(*, session: WebSessionInfo, import_id: str) -> None:
    """Release an import that could not be handed to a page or its buffer."""

    get_import_lease_registry().discard_import(binding=binding_from_session(session), import_id=import_id)


@dataclass(frozen=True, slots=True)
class _PathEntry:
    name: str
    path: Path | None
    byte_length: int | None
    error: str | None = None


def _path_entry(value: Path | str) -> _PathEntry:
    raw_path = Path(value)
    name = clean_file_name(raw_path.name)
    try:
        path = raw_path.expanduser().resolve(strict=True)
        if not path.is_file():
            return _PathEntry(name=name, path=None, byte_length=None, error="not_file")
        byte_length = path.stat().st_size
    except (OSError, RuntimeError, ValueError):
        return _PathEntry(name=name, path=None, byte_length=None, error="unreadable")
    if byte_length <= 0:
        return _PathEntry(name=name, path=None, byte_length=None, error="empty")
    return _PathEntry(name=name, path=path, byte_length=byte_length)


def _prepare_single(
    *,
    entry: _PathEntry,
    policy: ImportPolicy,
    leases: ImportLeaseRegistry,
    binding: WebResourceBinding,
    import_id: str,
) -> tuple[JSONValue | None, JSONValue | None]:
    if entry.error is not None or entry.path is None or entry.byte_length is None:
        return (None, _rejected(entry.name, ResourceIORejectionCode.UNREADABLE, "File is not readable."))
    if entry.byte_length > policy.max_file_bytes:
        return (None, _rejected(entry.name, ResourceIORejectionCode.FILE_TOO_LARGE, "File is too large."))
    mime = mime_for_path(entry.path)
    if policy.accept is not None and mime not in policy.accept:
        return (None, _rejected(entry.name, ResourceIORejectionCode.TYPE_NOT_ALLOWED, "File type is not allowed."))
    item_id = new_item_id()
    resource_id = new_resource_id()
    leases.register_import_lease(binding=binding, import_id=import_id, items=((item_id, resource_id),))
    try:
        accepted = publish_local_file(
            binding=binding,
            item_id=item_id,
            resource_id=resource_id,
            path=entry.path,
            name=entry.name,
            mime=mime,
            expected_byte_length=entry.byte_length,
        )
    except WebSessionError as exc:
        code = rejection_code_for_publish_error(exc)
    except OSError:
        code = ResourceIORejectionCode.UNREADABLE
    else:
        return (accepted, None)
    leases.release_import_items(binding=binding, import_id=import_id, item_ids=(item_id,))
    return (None, _rejected(entry.name, code, "File could not be imported."))


def _batch_message(code: ResourceIORejectionCode) -> str:
    if code is ResourceIORejectionCode.TOO_MANY_FILES:
        return "Too many files."
    return "File batch is too large."


def _rejected(name: str, code: ResourceIORejectionCode, message: str) -> JSONValue:
    return {"name": name, "code": code.value, "message": message}


__all__ = [
    "discard_prepared_import",
    "prepare_import_items",
    "scan_import_directory",
]
