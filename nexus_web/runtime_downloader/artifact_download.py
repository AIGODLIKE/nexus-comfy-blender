"""Resumable artifact streaming and verified cache promotion.

The .part file size is always the truth; part.json is diagnostic metadata.
Pause and stop requests persist the breakpoint with a data fsync before exit.
"""

from __future__ import annotations

import errno
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import fsync_directory, replace_file, sha256_file
from .download_cache import (
    ArtifactCachePaths,
    PartMetadata,
    artifact_cache_paths,
    metadata_matches,
    read_part_metadata,
    write_part_metadata,
)
from .model import ErrorCode, ParentGone, PauseRequested, RuntimeCompatibilityIdentity, StopRequested, WorkStage
from .transfer import (
    RemoteArtifact,
    RetryableTransfer,
    TransferError,
    TransferHooks,
    close_response,
    interruptible_sleep,
    normalize_response_validator,
    open_response,
    parse_transfer_int,
    read_interruptible_download_chunk,
    response_header,
    response_status,
    response_validator,
    run_with_retries,
)

_PROGRESS_MIN_INTERVAL: Final = 0.1
_PROGRESS_MAX_INTERVAL: Final = 0.5
_PROGRESS_MIN_BYTES: Final = 1024 * 1024
_LOCK_WAIT_INTERVAL: Final = 0.5
_SPEED_WINDOW_SECONDS: Final = 3.0
_CONTENT_RANGE_RE: Final = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
_CONTENT_RANGE_TOTAL_RE: Final = re.compile(r"bytes \*/(\d+)")


class _RestartFromZero(TransferError):
    """The server cannot honor the resume breakpoint; restart the download."""


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """Verified local ZIP plus its manifest SHA-256."""

    zip_path: Path
    sha256: str
    lease: SystemFileLock | None = None


@dataclass(frozen=True, slots=True)
class _DownloadContext:
    paths: ArtifactCachePaths
    artifact: RemoteArtifact
    identity: RuntimeCompatibilityIdentity
    source_key: str
    check_space: Callable[[int], None] | None


@dataclass(frozen=True, slots=True)
class _BreakpointRequest:
    offset: int
    etag: str | None
    last_modified: str | None
    headers: dict[str, str]


def download_artifact(
    *,
    artifact: RemoteArtifact,
    identity: RuntimeCompatibilityIdentity,
    cache_root: Path,
    source_key: str,
    hooks: TransferHooks,
    check_space: Callable[[int], None] | None = None,
    retain_lock: bool = False,
) -> DownloadResult:
    """Download or resume the artifact, returning a hash-verified ZIP."""

    try:
        if artifact.size_bytes < 1:
            raise TransferError(ErrorCode.INVALID_PACKAGE, "runtime artifact size must be positive")
        paths = artifact_cache_paths(cache_root, source_key, artifact.artifact_id)
        paths.directory.mkdir(parents=True, exist_ok=True)
        lock = SystemFileLock(paths.lock_path, diagnostics={"pid": os.getpid(), "schema_version": 1})
        while not lock.acquire(blocking=False):
            hooks.report_lock_wait()
            interruptible_sleep(_LOCK_WAIT_INTERVAL, hooks, WorkStage.DOWNLOAD)
        context = _DownloadContext(
            paths=paths,
            artifact=artifact,
            identity=identity,
            source_key=source_key,
            check_space=check_space,
        )
        transferred = False
        try:
            result = _download_with_artifact_lock(context, hooks=hooks)
            if retain_lock:
                transferred = True
                return replace(result, lease=lock)
            return result
        finally:
            if not transferred:
                lock.release()
    except (TransferError, PauseRequested, StopRequested, ParentGone):
        raise
    except OSError as exc:
        code = ErrorCode.SPACE if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) else ErrorCode.INSTALL
        raise TransferError(code, f"runtime download cache cannot be updated: {exc}") from exc


def _download_with_artifact_lock(context: _DownloadContext, *, hooks: TransferHooks) -> DownloadResult:
    paths = context.paths
    artifact = context.artifact
    hooks.report_stage(WorkStage.DOWNLOAD)
    if paths.zip_path.is_file():
        hooks.report_stage(WorkStage.VERIFY)
        if _reusable_zip(paths.zip_path, artifact, hooks):
            _check_download_space(context.check_space, 0)
            return DownloadResult(zip_path=paths.zip_path, sha256=artifact.sha256)
        hooks.report_stage(WorkStage.DOWNLOAD)
    _remove_invalid_cached_zip(paths.zip_path)
    offset = _breakpoint_request(context).offset
    if offset == artifact.size_bytes:
        hooks.report_stage(WorkStage.VERIFY)
        if _hash_matches(paths.part_path, artifact.sha256, hooks):
            _check_download_space(context.check_space, 0)
            _promote_part(paths)
            return DownloadResult(zip_path=paths.zip_path, sha256=artifact.sha256)
        _discard_breakpoint(paths)
        offset = 0
        hooks.report_stage(WorkStage.DOWNLOAD)
    _check_download_space(context.check_space, artifact.size_bytes - offset)
    restarted = False
    while True:

        def _attempt() -> None:
            _download_attempt(context, hooks=hooks)

        try:
            run_with_retries(_attempt, hooks=hooks, stage=WorkStage.DOWNLOAD)
            break
        except _RestartFromZero:
            _discard_breakpoint(paths)
            if restarted:
                raise
            restarted = True
            _check_download_space(context.check_space, artifact.size_bytes)
    hooks.report_stage(WorkStage.VERIFY)
    if not _hash_matches(paths.part_path, artifact.sha256, hooks):
        _discard_breakpoint(paths)
        raise TransferError(ErrorCode.INVALID_PACKAGE, "downloaded artifact SHA-256 does not match the manifest")
    _promote_part(paths)
    return DownloadResult(zip_path=paths.zip_path, sha256=artifact.sha256)


def _download_attempt(
    context: _DownloadContext,
    *,
    hooks: TransferHooks,
) -> None:
    request = _breakpoint_request(context)
    response = open_response(context.artifact.url, headers=request.headers, allow_416=True)
    try:
        validated_response = _prepare_download_response(response, context, request, hooks)
        if validated_response is None:
            return
        stream_request, expected_response_bytes = validated_response
        new_etag, new_last_modified = response_validator(response)
        if new_etag is None and new_last_modified is None:
            new_etag, new_last_modified = stream_request.etag, stream_request.last_modified
        _stream_response(
            response,
            context,
            offset=stream_request.offset,
            etag=new_etag,
            last_modified=new_last_modified,
            expected_response_bytes=expected_response_bytes,
            hooks=hooks,
        )
    finally:
        close_response(response)


def _breakpoint_request(context: _DownloadContext) -> _BreakpointRequest:
    paths = context.paths
    fresh_request = _BreakpointRequest(offset=0, etag=None, last_modified=None, headers={})
    metadata = read_part_metadata(paths.part_json_path)
    if metadata is None or not metadata_matches(
        metadata,
        artifact=context.artifact,
        identity=context.identity,
        source_key=context.source_key,
    ):
        _discard_breakpoint(paths)
        return fresh_request
    try:
        part_stat = paths.part_path.stat()
    except FileNotFoundError:
        _discard_breakpoint(paths)
        return fresh_request
    if not stat.S_ISREG(part_stat.st_mode) or part_stat.st_size > context.artifact.size_bytes:
        _discard_breakpoint(paths)
        return fresh_request
    offset = part_stat.st_size
    etag = metadata.etag if offset > 0 else None
    last_modified = metadata.last_modified if offset > 0 else None
    headers: dict[str, str] = {}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"
        if etag is not None:
            headers["If-Range"] = etag
        # Historical date-only checkpoints lack proof that the date was a strong validator.
        # Range is optional and the final full hash still binds these bytes to the selected target.
    return _BreakpointRequest(offset=offset, etag=etag, last_modified=last_modified, headers=headers)


def _prepare_download_response(
    response: object,
    context: _DownloadContext,
    request: _BreakpointRequest,
    hooks: TransferHooks,
) -> tuple[_BreakpointRequest, int] | None:
    status = response_status(response)
    if status == 416:
        _handle_range_unsatisfiable(response, artifact=context.artifact, offset=request.offset)
        return None
    if status == 200:
        _require_content_length(response, context.artifact.size_bytes)
        if request.offset > 0:
            try:
                hooks.check_control(WorkStage.DOWNLOAD)
            except PauseRequested:
                hooks.report_progress(request.offset, context.artifact.size_bytes, 0.0)
                raise
            _discard_breakpoint(context.paths)
            _check_download_space(context.check_space, context.artifact.size_bytes)
            request = _BreakpointRequest(offset=0, etag=None, last_modified=None, headers={})
        return request, context.artifact.size_bytes
    if status == 206:
        if request.offset == 0:
            raise TransferError(ErrorCode.NETWORK, "server returned 206 to a non-Range request")
        expected_response_bytes = _validate_partial_response(
            response,
            artifact=context.artifact,
            offset=request.offset,
            etag=request.etag,
            last_modified=request.last_modified,
        )
        return request, expected_response_bytes
    raise TransferError(ErrorCode.NETWORK, f"unexpected status for artifact download: {status}")


def _stream_response(
    response: object,
    context: _DownloadContext,
    *,
    offset: int,
    etag: str | None,
    last_modified: str | None,
    expected_response_bytes: int,
    hooks: TransferHooks,
) -> None:
    paths = context.paths
    artifact = context.artifact
    started_at = hooks.monotonic()
    sampler = _SpeedSampler(hooks.monotonic, initial_bytes=offset, initial_time=started_at)
    downloaded = offset
    response_bytes = 0
    last_report_time = started_at
    last_report_bytes = offset

    def _persist_metadata(durable: bool) -> None:
        write_part_metadata(
            paths.part_json_path,
            PartMetadata(
                artifact_id=artifact.artifact_id,
                url=artifact.url,
                sha256=artifact.sha256,
                size_bytes=artifact.size_bytes,
                downloaded_bytes=downloaded,
                etag=etag,
                last_modified=last_modified,
                source_key=context.source_key,
                runtime_revision=artifact.runtime_revision,
                nexus_web_ui_version=artifact.nexus_web_ui_version,
                identity=context.identity,
            ),
            durable=durable,
        )

    with paths.part_path.open("ab" if offset > 0 else "wb") as handle:
        while True:
            chunk = read_interruptible_download_chunk(
                response,
                hooks=hooks,
                handle=handle,
                checkpoint=_persist_metadata,
            )
            if not chunk:
                break
            if response_bytes + len(chunk) > expected_response_bytes:
                error = _RestartFromZero if offset else TransferError
                raise error(ErrorCode.NETWORK, "artifact response exceeds its declared byte range")
            handle.write(chunk)
            downloaded += len(chunk)
            response_bytes += len(chunk)
            now = hooks.monotonic()
            sampler.add(downloaded, now=now)
            if (now - last_report_time >= _PROGRESS_MAX_INTERVAL) or (
                downloaded - last_report_bytes >= _PROGRESS_MIN_BYTES
                and now - last_report_time >= _PROGRESS_MIN_INTERVAL
            ):
                last_report_time = now
                last_report_bytes = downloaded
                hooks.report_progress(downloaded, artifact.size_bytes, sampler.speed_at(now))
                handle.flush()
                _persist_metadata(False)
        handle.flush()
        if downloaded == artifact.size_bytes:
            os.fsync(handle.fileno())
    hooks.report_progress(downloaded, artifact.size_bytes, sampler.speed)
    _persist_metadata(downloaded == artifact.size_bytes)
    if response_bytes < expected_response_bytes:
        raise RetryableTransfer("artifact connection closed before the declared response range")
    if downloaded < artifact.size_bytes:
        raise RetryableTransfer("artifact connection closed before the manifest size")


def _handle_range_unsatisfiable(response: object, *, artifact: RemoteArtifact, offset: int) -> None:
    content_range = response_header(response, "Content-Range")
    total = None
    if content_range is not None:
        match = _CONTENT_RANGE_TOTAL_RE.fullmatch(content_range.strip())
        if match is not None:
            try:
                total = parse_transfer_int(match.group(1))
            except ValueError:
                total = None
    if total == artifact.size_bytes and offset == artifact.size_bytes:
        return
    error = _RestartFromZero if offset else TransferError
    raise error(ErrorCode.NETWORK, "server rejected the download range (HTTP 416)", http_status=416)


def _header_values(response: object, name: str) -> list[str]:
    headers = getattr(response, "headers", None)
    return [] if headers is None else [value for key, value in headers.items() if key.lower() == name]


def _require_content_length(response: object, size: int, *, error: type[TransferError] = TransferError) -> None:
    expected = re.compile(rf"0*{size}")
    for value in _header_values(response, "content-length"):
        if expected.fullmatch(value.strip(" \t")) is None:
            raise error(ErrorCode.NETWORK, "artifact Content-Length contradicts the expected response size")


def _validate_partial_response(
    response: object,
    *,
    artifact: RemoteArtifact,
    offset: int,
    etag: str | None,
    last_modified: str | None,
) -> int:
    start, end = _parse_validated_content_range(response, artifact=artifact, offset=offset)
    size = end - start + 1
    _require_content_length(response, size, error=_RestartFromZero)
    _require_response_validators(response, etag=etag, last_modified=last_modified)
    return size


def _parse_validated_content_range(response: object, *, artifact: RemoteArtifact, offset: int) -> tuple[int, int]:
    ranges = _header_values(response, "content-range")
    match = _CONTENT_RANGE_RE.fullmatch(ranges[0].strip()) if len(ranges) == 1 else None
    if match is None:
        raise _RestartFromZero(ErrorCode.NETWORK, "206 response lacks a single Content-Range")
    try:
        start = parse_transfer_int(match.group(1))
        end = parse_transfer_int(match.group(2))
        total = parse_transfer_int(match.group(3))
    except ValueError:
        raise _RestartFromZero(ErrorCode.NETWORK, "206 Content-Range carries an invalid integer") from None
    if start != offset or end < start or end >= total or total != artifact.size_bytes:
        raise _RestartFromZero(ErrorCode.NETWORK, "206 Content-Range contradicts the breakpoint or manifest")
    return start, end


def _require_response_validators(response: object, *, etag: str | None, last_modified: str | None) -> None:
    raw_etag = response_header(response, "ETag")
    raw_last_modified = response_header(response, "Last-Modified")
    response_etag, _ = normalize_response_validator(raw_etag, None)
    _, response_last_modified = normalize_response_validator(None, raw_last_modified)
    if etag is not None and response_etag is not None and response_etag != etag:
        raise _RestartFromZero(ErrorCode.NETWORK, "206 ETag contradicts the breakpoint metadata")
    if last_modified is not None and response_last_modified is not None and response_last_modified != last_modified:
        raise _RestartFromZero(ErrorCode.NETWORK, "206 Last-Modified contradicts the breakpoint metadata")


def _reusable_zip(zip_path: Path, artifact: RemoteArtifact, hooks: TransferHooks) -> bool:
    if not zip_path.is_file():
        return False
    return zip_path.stat().st_size == artifact.size_bytes and _hash_matches(zip_path, artifact.sha256, hooks)


def _remove_invalid_cached_zip(zip_path: Path) -> None:
    if zip_path.is_symlink() or zip_path.is_file():
        zip_path.unlink()
        return
    if zip_path.exists():
        raise TransferError(ErrorCode.INSTALL, f"runtime ZIP cache path is not a file: {zip_path}")


def _hash_matches(path: Path, expected_sha256: str, hooks: TransferHooks) -> bool:
    digest = sha256_file(path, check_control=lambda: hooks.check_control(WorkStage.VERIFY))
    return digest == expected_sha256


def _promote_part(paths: ArtifactCachePaths) -> None:
    replace_file(paths.part_path, paths.zip_path)
    try:
        paths.part_json_path.unlink()
    except FileNotFoundError:
        pass
    fsync_directory(paths.directory)


def _discard_breakpoint(paths: ArtifactCachePaths) -> None:
    for path in (paths.part_path, paths.part_json_path):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _check_download_space(check_space: Callable[[int], None] | None, remaining_bytes: int) -> None:
    if check_space is not None:
        check_space(max(0, remaining_bytes))


class _SpeedSampler:
    """Short-window smoothed download speed from cumulative byte samples."""

    def __init__(
        self,
        monotonic: Callable[[], float],
        *,
        initial_bytes: int | None = None,
        initial_time: float | None = None,
    ) -> None:
        self._monotonic = monotonic
        self._samples: list[tuple[float, int]] = []
        self._previous: tuple[float, int] | None = None
        if initial_bytes is not None:
            self.add(initial_bytes, now=initial_time)

    def add(self, downloaded_bytes: int, *, now: float | None = None) -> None:
        timestamp = self._monotonic() if now is None else now
        self._samples.append((timestamp, downloaded_bytes))
        cutoff = timestamp - _SPEED_WINDOW_SECONDS
        expired = [sample for sample in self._samples if sample[0] < cutoff]
        if expired:
            self._previous = expired[-1]
        self._samples = [sample for sample in self._samples if sample[0] >= cutoff]

    def speed_at(self, now: float) -> float:
        if not self._samples:
            return 0.0
        last_time, last_bytes = self._samples[-1]
        if now - last_time > _SPEED_WINDOW_SECONDS:
            return 0.0
        if len(self._samples) >= 2:
            first_time, first_bytes = self._samples[0]
        elif self._previous is not None:
            first_time, first_bytes = self._previous
        else:
            return 0.0
        span = last_time - first_time
        delta = last_bytes - first_bytes
        if span <= 0 or delta <= 0:
            return 0.0
        return delta / span

    @property
    def speed(self) -> float:
        return self.speed_at(self._monotonic())


__all__ = [
    "DownloadResult",
    "download_artifact",
]
