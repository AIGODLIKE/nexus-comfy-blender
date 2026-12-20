"""Save-commit orchestration: validate a destination + resource pair, then write.

``plan_save_commit_with_ticket`` validates and normalizes one item after its
batch has taken exclusive ownership of the destination ticket; it never
touches the target path on disk. ``IncrementalSaveCommit`` performs a bounded
byte copy per ``advance`` call before atomically publishing the destination.
The wire drives that state machine from Blender app-timer ticks, so large
saves do not monopolize one main-thread callback.

Reuses ``take_uploaded_resource`` (``runtime/webui/action/resource_scope.py``)
for the source side, and ``tickets.py`` for the destination side. Both are
host-scoped by ``ResourceOperationBinding``, but ``take_uploaded_resource``
needs the ledger's own ``WebResourceBinding`` (surface id, browser state key)
that ``ResourceOperationBinding`` does not carry -- so this module takes the
full ``WebSessionInfo`` and derives each narrower binding itself, matching
how ``import_.py`` / ``publish.py`` already take ``session`` directly rather
than a pre-narrowed binding.
"""

from __future__ import annotations

import ctypes
import errno
import os
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Literal

from ...contracts.errors import WebSessionError, WebSessionErrorCode, report_exception
from ...contracts.session import WebSessionInfo
from ...contracts.window import WebResourceExportsSpec
from ...runtime.webui.action.resource_scope import take_uploaded_resource
from ...runtime.webui.resource.ledger import binding_from_session, get_web_resource_ledger
from ...runtime.webui.resource.manifest import unlink_if_present
from .errors import ResourceIOOperationCode, ResourceIORejectionCode, SavePolicyError
from .mime import clean_file_name
from .operations import ResourceOperationBinding
from .tickets import DestinationTicket

SaveNameConflictPolicy = Literal["confirm", "overwrite", "rename", "error"]

# Fill missing extensions for suggested names in directory saves. The import
# tables in mime.py group several text types under "text/plain" and cannot
# be reversed to recover the export extension.
_EXPORT_EXTENSIONS_BY_MIME: dict[str, tuple[str, ...]] = {
    "image/png": (".png",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/webp": (".webp",),
    "image/gif": (".gif",),
    "image/svg+xml": (".svg",),
    "application/json": (".json",),
    "text/plain": (".txt",),
    "text/csv": (".csv",),
    "text/markdown": (".md",),
}


@dataclass(frozen=True, slots=True)
class SaveCommitPlan:
    """Validated, normalized plan for one save commit; never touches disk.

    A plan is runnable when ``needs_confirmation`` and
    ``blocked_by_conflict`` are both false. Otherwise the caller must resolve
    the conflict before constructing ``IncrementalSaveCommit``.
    """

    source_data_path: Path
    target_real_path: Path
    file_name: str
    byte_length: int
    on_conflict: SaveNameConflictPolicy
    name_conflict: bool
    needs_confirmation: bool
    blocked_by_conflict: bool


@dataclass(frozen=True, slots=True)
class SaveResult:
    """Outcome of physically writing one committed save."""

    ok: bool
    operation_code: ResourceIOOperationCode | Literal["name_conflict"] | None
    written_path: Path | None
    byte_length: int | None
    message: str


@dataclass(slots=True)
class IncrementalSaveCommit:
    """Copy one runnable save plan in caller-sized increments.

    Destination tickets deliberately stay outside this object: a directory
    ticket may authorize several sequential items in one batch, while a file
    ticket authorizes only the first item that attempts to use it. The wire
    owns that batch transaction and enforces those consumption rules.
    """

    plan: SaveCommitPlan
    _source_path: Path = field(init=False)
    _target_path: Path = field(init=False)
    _tmp_path: Path = field(init=False)
    _source_stream: BinaryIO | None = field(init=False, default=None)
    _target_stream: BinaryIO | None = field(init=False, default=None)
    _owns_tmp_path: bool = field(init=False, default=False)
    _result: SaveResult | None = field(init=False, default=None)
    _cancelled: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        self._source_path, self._target_path = _require_runnable(self.plan)
        temporary_name = f".nexus-save-{secrets.token_hex(8)}.partial"
        if temporary_name == self._target_path.name.casefold():
            temporary_name = "." + temporary_name
        self._tmp_path = self._target_path.with_name(temporary_name)

    def advance(self, *, max_bytes: int) -> SaveResult | None:
        """Copy at most ``max_bytes`` and return the final result at EOF."""

        if max_bytes <= 0:
            raise ValueError("Incremental save chunk size must be positive.")
        if self._cancelled:
            raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Save commit was cancelled.")
        if self._result is not None:
            return self._result
        try:
            self._open_streams()
            source = self._source_stream
            if source is None:
                raise OSError("Web save source stream is unavailable.")
            chunk = source.read(max_bytes)
            if chunk:
                self._write_chunk(chunk)
                return None
            return self._finish()
        except OSError as exc:
            return self._fail(exc)

    def cancel(self) -> None:
        """Stop an unfinished copy and remove its private files."""

        if self._cancelled or self._result is not None:
            return
        errors = self._close_streams()
        errors.extend(self._cleanup_files())
        if errors:
            for cleanup_error in errors[1:]:
                errors[0].add_note(f"Additional incremental save cleanup failed: {cleanup_error}")
            raise errors[0]
        self._cancelled = True

    def _open_streams(self) -> None:
        if self._source_stream is not None and self._target_stream is not None:
            return
        self._target_path.parent.mkdir(parents=True, exist_ok=True)
        self._source_stream = self._source_path.open("rb", buffering=0)
        try:
            self._target_stream = self._tmp_path.open("xb", buffering=0)
            self._owns_tmp_path = True
        except OSError:
            self._source_stream.close()
            self._source_stream = None
            raise

    def _write_chunk(self, chunk: bytes) -> None:
        target = self._target_stream
        if target is None:
            raise OSError("Web save target stream is unavailable.")
        remaining = memoryview(chunk)
        while remaining:
            written = target.write(remaining)
            if written <= 0:
                raise OSError("Web save target stopped accepting bytes.")
            remaining = remaining[written:]

    def _finish(self) -> SaveResult:
        close_errors = self._close_streams()
        if close_errors:
            return self._fail(close_errors[0], extra_errors=close_errors[1:])
        try:
            written_bytes = self._tmp_path.stat().st_size
            if written_bytes != self.plan.byte_length:
                raise OSError("Web save resource changed size while being written.")
            # Delete the private upload before the atomic publish. If cleanup
            # fails, the destination is still untouched and the attempt can be
            # reported honestly as failed.
            unlink_if_present(self._source_path)
            self._publish()
        except FileExistsError:
            try:
                self._remove_tmp_file()
            except OSError as exc:
                return self._fail(exc)
            self._result = SaveResult(False, "name_conflict", None, None, "A file with this name already exists.")
            return self._result
        except OSError as exc:
            return self._fail(exc)
        self._result = SaveResult(
            ok=True,
            operation_code=None,
            written_path=self._target_path,
            byte_length=written_bytes,
            message="saved",
        )
        try:
            self._remove_tmp_file()
        except OSError as exc:
            # The complete destination is already published. Keep its success
            # and byte count even if the staging link cannot be removed.
            try:
                self._remove_tmp_file()
            except OSError as retry_error:
                exc.add_note(f"Temporary file cleanup retry failed: {retry_error}")
                report_exception(
                    "ResourceIO",
                    exc,
                    "saved file, but temporary file cleanup failed",
                    throttle_key="ResourceIO:save_commit_published_cleanup",
                )
        return self._result

    def _publish(self) -> None:
        if self.plan.on_conflict == "overwrite":
            os.replace(self._tmp_path, self._target_path)
            self._owns_tmp_path = False
            return
        original = self._target_path
        for index in range(1000):
            candidate = original
            if index:
                candidate, occupied = _probe_rename_candidate(original, index)
                if occupied:
                    continue
            try:
                self._owns_tmp_path = _publish_without_replacement(self._tmp_path, candidate)
            except FileExistsError:
                if self.plan.on_conflict != "rename":
                    raise
            else:
                self._target_path = candidate
                return
        raise FileExistsError(errno.EEXIST, "Could not find a free save file name.", original)

    def _remove_tmp_file(self) -> None:
        if self._owns_tmp_path:
            unlink_if_present(self._tmp_path)
            self._owns_tmp_path = False

    def _cleanup_files(self) -> list[OSError]:
        errors: list[OSError] = []
        try:
            self._remove_tmp_file()
        except OSError as exc:
            errors.append(exc)
        try:
            unlink_if_present(self._source_path)
        except OSError as exc:
            errors.append(exc)
        return errors

    def _fail(self, error: OSError, *, extra_errors: list[OSError] | None = None) -> SaveResult:
        errors = [error]
        if extra_errors:
            errors.extend(extra_errors)
        errors.extend(self._close_streams())
        errors.extend(self._cleanup_files())
        for cleanup_error in errors[1:]:
            errors[0].add_note(f"Additional incremental save failure: {cleanup_error}")
        report_exception(
            "ResourceIO",
            errors[0],
            "save commit failed",
            throttle_key="ResourceIO:save_commit",
        )
        self._result = SaveResult(
            ok=False,
            operation_code=ResourceIOOperationCode.WRITE_FAILED,
            written_path=None,
            byte_length=None,
            message=(
                "This drive does not support safe file creation. Save on your computer first, then copy to the drive."
                if error.errno in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}
                else "Save operation failed."
            ),
        )
        return self._result

    def _close_streams(self) -> list[OSError]:
        errors: list[OSError] = []
        for attribute in ("_target_stream", "_source_stream"):
            stream = getattr(self, attribute)
            if stream is None:
                continue
            try:
                stream.close()
            except OSError as exc:
                errors.append(exc)
            setattr(self, attribute, None)
        return errors


def _publish_without_replacement(staged: Path, target: Path) -> bool:
    """Publish without clobbering a concurrent writer. Return whether staging still exists."""
    try:
        os.link(staged, target)
        return True
    except OSError as exc:
        if exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS} and getattr(
            exc, "winerror", None
        ) not in {1, 50}:
            raise
        if sys.platform == "win32":
            os.rename(staged, target)  # Windows rename rejects an occupied destination.
        elif sys.platform == "darwin":
            libc = ctypes.CDLL(None, use_errno=True)
            rename_exclusive = libc.renamex_np
            rename_exclusive.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            rename_exclusive.restype = ctypes.c_int
            if rename_exclusive(os.fsencode(staged), os.fsencode(target), 0x00000004) != 0:  # RENAME_EXCL
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code), target) from exc
        else:
            raise
    return False


def plan_save_commit_with_ticket(
    *,
    session: WebSessionInfo,
    ticket: DestinationTicket,
    resource_id: str,
    suggested_name: str | None = None,
    on_conflict: SaveNameConflictPolicy = "confirm",
    exports: WebResourceExportsSpec | None = None,
    saved_bytes: int = 0,
) -> SaveCommitPlan:
    """Plan a save using a destination already owned by one batch."""

    binding = ResourceOperationBinding.from_session(session)
    if ticket.binding != binding:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Save destination belongs to another session."
        )
    directory_file_name = _suggested_file_name(suggested_name) if ticket.kind == "directory" else None
    resource_binding = binding_from_session(session)
    taken = take_uploaded_resource(ledger=get_web_resource_ledger(), binding=resource_binding, resource_id=resource_id)
    try:
        _enforce_export_limits(exports, mime=taken.mime, byte_length=taken.byte_length, saved_bytes=saved_bytes)
        target_path = ticket.real_path
        if directory_file_name is not None:
            target_path /= _normalize_file_name(directory_file_name, mime=taken.mime)
        effective_policy = _save_conflict_policy(on_conflict, exports)
        resolved_path, conflict, needs_confirmation, blocked = _resolve_save_target(
            target_path=target_path,
            on_conflict=effective_policy,
        )
    except (WebSessionError, SavePolicyError, OSError):
        unlink_if_present(taken.path)
        raise
    return SaveCommitPlan(
        source_data_path=taken.path,
        target_real_path=resolved_path,
        file_name=resolved_path.name,
        byte_length=taken.byte_length,
        on_conflict=effective_policy,
        name_conflict=conflict,
        needs_confirmation=needs_confirmation,
        blocked_by_conflict=blocked,
    )


def _enforce_export_limits(
    exports: WebResourceExportsSpec | None, *, mime: str, byte_length: int, saved_bytes: int
) -> None:
    if exports is None:
        return
    normalized_mime = mime.split(";", 1)[0].strip().lower()
    if normalized_mime not in exports.accept:
        raise SavePolicyError(ResourceIORejectionCode.TYPE_NOT_ALLOWED, "This file type is not allowed for export.")
    if byte_length > exports.max_file_bytes:
        raise SavePolicyError(ResourceIORejectionCode.FILE_TOO_LARGE, "File exceeds the window's export size limit.")
    if saved_bytes + byte_length > exports.max_batch_bytes:
        raise SavePolicyError(
            ResourceIORejectionCode.BATCH_TOO_LARGE, "File exceeds the remaining export batch budget."
        )


def _save_conflict_policy(
    requested: SaveNameConflictPolicy, exports: WebResourceExportsSpec | None
) -> SaveNameConflictPolicy:
    if exports is None:
        return requested
    if requested == "error" or exports.overwrite == "error":
        return "error"
    if exports.overwrite == "rename":
        return "rename"
    # Confirmation belongs to the trusted page; an explicit overwrite can be
    # its confirmed retry. A permissive declaration never forces that choice.
    return requested


def discard_plan_source(plan: SaveCommitPlan) -> None:
    """Release only the taken upload, preserving a shared batch ticket."""

    unlink_if_present(plan.source_data_path)


def _require_runnable(plan: SaveCommitPlan) -> tuple[Path, Path]:
    if plan.needs_confirmation or plan.blocked_by_conflict:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Save commit plan is not ready to run.")
    return plan.source_data_path, plan.target_real_path


def _resolve_save_target(
    *,
    target_path: Path,
    on_conflict: SaveNameConflictPolicy,
) -> tuple[Path, bool, bool, bool]:
    conflict = _name_is_occupied(target_path)
    resolved_path = target_path
    needs_confirmation = False
    blocked = False
    if conflict:
        if on_conflict == "rename":
            resolved_path = _first_available_path(target_path)
        elif on_conflict == "confirm":
            needs_confirmation = True
        elif on_conflict == "error":
            blocked = True
        # "overwrite" keeps resolved_path == target_path as-is.
    return resolved_path, conflict, needs_confirmation, blocked


def _suggested_file_name(suggested_name: str | None) -> str:
    if not suggested_name:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web save commit requires a suggested file name for a directory destination.",
        )
    return clean_file_name(suggested_name)


def _normalize_file_name(name: str, *, mime: str) -> str:
    extensions = _EXPORT_EXTENSIONS_BY_MIME.get(mime)
    if not extensions:
        # Unknown mime: nothing to normalize against, keep the cleaned name as-is.
        return name
    candidate = Path(name)
    if not candidate.suffix:
        return f"{candidate.name}{extensions[0]}"
    # Keep explicit extensions even when they differ from the content MIME.
    return name


def _first_available_path(path: Path) -> Path:
    if not _name_is_occupied(path):
        return path
    for index in range(1, 1000):
        candidate, occupied = _probe_rename_candidate(path, index)
        if not occupied:
            return candidate
    raise WebSessionError(
        WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web save commit could not find a free file name."
    )


def _probe_rename_candidate(path: Path, index: int) -> tuple[Path, bool]:
    marker = f" ({index})"
    stem, suffix = path.stem, path.suffix
    candidate = path.with_name(f"{stem}{marker}{suffix}")
    try:
        return candidate, _name_is_occupied(candidate)
    except OSError as exc:
        # Windows can report ERROR_INVALID_NAME for an overlong component
        # and ERROR_FILENAME_EXCED_RANGE for an overlong path.
        if exc.errno != errno.ENAMETOOLONG and getattr(exc, "winerror", None) not in (123, 206):
            raise
    # Keep at least one stem character. A suffix that fills most of the
    # original name may itself need shortening to make room for the marker.
    stem_trim = min(len(marker), len(stem) - 1)
    suffix_trim = len(marker) - stem_trim
    fitted_stem = stem[: len(stem) - stem_trim]
    fitted_suffix = suffix[: max(0, len(suffix) - suffix_trim)]
    candidate = path.with_name(f"{fitted_stem}{marker}{fitted_suffix}")
    return candidate, _name_is_occupied(candidate)


def _name_is_occupied(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


__all__ = [
    "IncrementalSaveCommit",
    "SaveCommitPlan",
    "SaveNameConflictPolicy",
    "SaveResult",
    "discard_plan_source",
    "plan_save_commit_with_ticket",
]
