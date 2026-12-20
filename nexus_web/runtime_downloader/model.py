"""Runtime downloader task model: statuses, stages, requests, progress, and errors."""

from __future__ import annotations

import json
import math
import secrets
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, TypeVar, cast

from ..contracts.json import (
    JSONScalar,
    expect_int,
    expect_optional_int,
    expect_optional_str,
    expect_str,
)
from ..identity.paths import runtime_data_root
from ..runtime.availability.package.file_operations import filesystem_path, write_bytes_atomic
from ..runtime.availability.package.public_runtime import validate_runtime_install_id
from .update_model import (
    HostRequirement,
    JobPurpose,
    RuntimeArtifactTarget,
    RuntimeCompatibilityIdentity,
    parse_requirement,
    parse_target,
    requirement_payload,
    target_payload,
    validate_update_request,
)

_EnumT = TypeVar("_EnumT", bound=StrEnum)

_JOB_REQUEST_SCHEMA_VERSION: Final = 2
_JOB_CONTROL_SCHEMA_VERSION: Final = 1
_JOB_STATE_SCHEMA_VERSION: Final = 1
JOBS_DIR_NAME: Final = "runtime_downloader/jobs"
_REQUEST_FILENAME: Final = "request.json"
_CONTROL_FILENAME: Final = "control.json"
_STATE_FILENAME: Final = "state.json"
_PREPARED_FILENAME: Final = "prepared.json"
_WORKER_LOCK_FILENAME: Final = "worker.lock"
_WORKER_STDERR_FILENAME: Final = "worker.stderr.log"
_JOB_FILE_MAX_BYTES: Final = 128 * 1024

_REQUEST_KEYS: Final = frozenset(
    {
        "schema_version",
        "job_id",
        "created_at_unix_ms",
        "source",
        "identity",
        "manifest_url",
        "local_zip_path",
        "supersedes_job_id",
        "purpose",
        "target",
        "confirm_start",
    }
)
_CONTROL_KEYS: Final = frozenset({"schema_version", "command"})
_STATE_KEYS: Final = frozenset(
    {
        "schema_version",
        "sequence",
        "status",
        "stage",
        "source",
        "artifact_id",
        "artifact_url",
        "local_zip_path",
        "downloaded_bytes",
        "total_bytes",
        "speed_bytes_per_second",
        "prepared_dir",
        "commit_started",
        "error_code",
        "error_message",
    }
)


class TaskStatus(StrEnum):
    """Downloader task status; only the worker-written subset ever reaches disk."""

    IDLE = "idle"
    PROMPT = "prompt"
    UPDATE_AVAILABLE = "update_available"
    RUNNING = "running"
    PAUSED = "paused"
    WAITING = "waiting"
    DONE = "done"
    ERROR = "error"


WORKER_STATUS_VALUES: Final = frozenset(
    {TaskStatus.RUNNING.value, TaskStatus.PAUSED.value, TaskStatus.WAITING.value, TaskStatus.ERROR.value}
)


class WorkStage(StrEnum):
    """Worker stage within one task."""

    NONE = "none"
    FETCH = "fetch"
    DOWNLOAD = "download"
    VERIFY = "verify"
    EXTRACT = "extract"
    INSTALL = "install"
    START = "start"


class JobSource(StrEnum):
    """Runtime package source for one job."""

    ONLINE = "online"
    LOCAL = "local"


class ErrorCode(StrEnum):
    """User-actionable downloader error codes."""

    OFFLINE = "offline"
    NETWORK = "network"
    NO_PACKAGE = "no_package"
    INCOMPATIBLE = "incompatible"
    INVALID_MANIFEST = "invalid_manifest"
    TARGET_CHANGED = "target_changed"
    SPACE = "space"
    INVALID_PACKAGE = "invalid_package"
    IN_USE = "in_use"
    INSTALL = "install"
    START = "start"
    WORKER = "worker"


class ControlCommand(StrEnum):
    """Commands the main process sends to the worker through control.json."""

    NONE = "none"
    PAUSE = "pause"
    INSTALL_ALLOWED = "install_allowed"
    STOP_BEFORE_INSTALL = "stop_before_install"


class JobFileError(ValueError):
    """Raised when downloader job storage or a job file fails strict validation."""

    def __init__(self, message: str, *, reason: str | None = None, path: Path | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.path = path


class PauseRequested(Exception):
    """The user asked to pause; persist a resumable snapshot and exit cleanly."""


class StopRequested(Exception):
    """The main process asked to stop before install; exit cleanly."""


class ParentGone(Exception):
    """The parent Blender process disappeared; exit cleanly."""


@dataclass(frozen=True, slots=True)
class JobRequest:
    """Immutable task input persisted as request.json before any worker starts."""

    job_id: str
    created_at_unix_ms: int
    source: JobSource
    identity: HostRequirement
    manifest_url: str | None
    local_zip_path: str | None
    supersedes_job_id: str | None
    purpose: JobPurpose = JobPurpose.REPAIR
    target: RuntimeArtifactTarget | None = None
    confirm_start: bool = False

    @property
    def requires_start_confirmation(self) -> bool:
        return self.confirm_start or self.purpose is JobPurpose.COMPATIBLE_UPDATE

    @property
    def snapshots_macos_service(self) -> bool:
        return self.confirm_start and self.identity.platform == "macos"


@dataclass(frozen=True, slots=True)
class JobControl:
    """Single atomic command file owned by the main process."""

    command: ControlCommand


@dataclass(frozen=True, slots=True)
class JobState:
    """Worker-owned progress snapshot persisted as state.json."""

    sequence: int
    status: TaskStatus
    stage: WorkStage
    source: JobSource
    artifact_id: str | None
    artifact_url: str | None
    local_zip_path: str | None
    downloaded_bytes: int
    total_bytes: int | None
    speed_bytes_per_second: float
    prepared_dir: str | None
    commit_started: bool
    error_code: ErrorCode | None
    error_message: str | None

    @property
    def awaiting_start(self) -> bool:
        return self.status is TaskStatus.WAITING and self.stage is WorkStage.START


@dataclass(frozen=True, slots=True)
class JobPaths:
    """Filesystem layout of one resumable downloader job directory."""

    job_dir: Path

    @property
    def request_path(self) -> Path:
        return self.job_dir / _REQUEST_FILENAME

    @property
    def control_path(self) -> Path:
        return self.job_dir / _CONTROL_FILENAME

    @property
    def state_path(self) -> Path:
        return self.job_dir / _STATE_FILENAME

    @property
    def prepared_path(self) -> Path:
        return self.job_dir / _PREPARED_FILENAME

    @property
    def worker_lock_path(self) -> Path:
        return self.job_dir / _WORKER_LOCK_FILENAME

    @property
    def worker_stderr_path(self) -> Path:
        return self.job_dir / _WORKER_STDERR_FILENAME


def default_jobs_root() -> Path:
    """Return the root that holds every resumable downloader job directory."""

    return filesystem_path(runtime_data_root()) / JOBS_DIR_NAME


def job_paths_for(jobs_root: Path, job_id: str) -> JobPaths:
    """Return the job directory layout for one validated job id."""

    return JobPaths(jobs_root / validate_job_id(job_id))


def generate_job_id() -> str:
    """Return a random safe job directory id."""

    return secrets.token_hex(8)


def validate_job_id(job_id: str) -> str:
    """Validate a job directory id with the shared safe-directory rule."""

    return validate_runtime_install_id(job_id)


def write_job_request(path: Path, request: JobRequest) -> None:
    """Atomically persist the immutable job request."""

    _validate_job_request(request)
    payload: dict[str, object] = {
        "schema_version": _JOB_REQUEST_SCHEMA_VERSION,
        "job_id": validate_job_id(request.job_id),
        "created_at_unix_ms": request.created_at_unix_ms,
        "source": request.source.value,
        "identity": requirement_payload(request.identity),
        "manifest_url": request.manifest_url,
        "local_zip_path": request.local_zip_path,
        "supersedes_job_id": request.supersedes_job_id,
        "purpose": request.purpose.value,
        "target": None if request.target is None else target_payload(request.target),
    }
    if request.confirm_start:
        payload["confirm_start"] = True
    write_json_text_atomic(path, json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n", durable=True)


def read_job_request(path: Path) -> JobRequest:
    """Read and strictly validate one immutable job request."""

    payload = _read_strict_object(path, _REQUEST_KEYS)
    schema_version = expect_int(payload, "schema_version", error=_field_error)
    if schema_version not in {1, _JOB_REQUEST_SCHEMA_VERSION}:
        raise JobFileError("request.json schema_version 不受支持。")
    job_id = _validate_job_id_field(expect_str(payload, "job_id", error=_field_error), "job_id")
    created_at = expect_int(payload, "created_at_unix_ms", error=_field_error)
    source = _parse_enum(payload, "source", JobSource)
    identity = parse_requirement(payload.get("identity"), error=_identity_field_error)
    manifest_url = expect_optional_str(payload, "manifest_url", error=_field_error)
    local_zip_path = expect_optional_str(payload, "local_zip_path", error=_field_error)
    supersedes_raw = expect_optional_str(payload, "supersedes_job_id", error=_field_error)
    supersedes_job_id = (
        _validate_job_id_field(supersedes_raw, "supersedes_job_id") if supersedes_raw is not None else None
    )
    purpose = _parse_enum(payload, "purpose", JobPurpose)
    target_raw = payload.get("target")
    confirm_start = payload.get("confirm_start", False)
    if schema_version == 1:
        if purpose is not JobPurpose.REPAIR or target_raw is not None:
            raise JobFileError("request.json v1 兼容更新目标缺少运行组件发布序号，不能恢复。")
        target = None
    else:
        target = parse_target(target_raw, error=_field_error)
    request = JobRequest(
        job_id=job_id,
        created_at_unix_ms=created_at,
        source=source,
        identity=identity,
        manifest_url=manifest_url,
        local_zip_path=local_zip_path,
        supersedes_job_id=supersedes_job_id,
        purpose=purpose,
        target=target,
        confirm_start=cast(bool, confirm_start),
    )
    _validate_job_request(request)
    return request


def write_job_control(path: Path, control: JobControl) -> None:
    """Atomically persist the control command with full durability."""

    payload: dict[str, JSONScalar] = {
        "schema_version": _JOB_CONTROL_SCHEMA_VERSION,
        "command": control.command.value,
    }
    write_json_text_atomic(path, json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n", durable=True)


def read_job_control(path: Path) -> JobControl:
    """Read and strictly validate the control command."""

    payload = _read_strict_object(path, _CONTROL_KEYS)
    schema_version = expect_int(payload, "schema_version", error=_field_error)
    if schema_version != _JOB_CONTROL_SCHEMA_VERSION:
        raise JobFileError("control.json schema_version 不受支持。")
    return JobControl(command=_parse_enum(payload, "command", ControlCommand))


def write_job_state(path: Path, state: JobState, *, durable: bool) -> None:
    """Atomically replace state.json; only durable writes fsync file and directory."""

    _validate_job_state(state)
    write_json_text_atomic(path, _state_json_text(state), durable=durable)


def write_json_text_atomic(path: Path, text: str, *, durable: bool) -> None:
    """Atomically replace one small JSON file; durable writes also fsync the directory."""

    write_bytes_atomic(path, text.encode("utf-8"), durable=durable)


def read_job_state(path: Path) -> JobState:
    """Read and strictly validate one worker state snapshot."""

    payload = _read_strict_object(path, _STATE_KEYS)
    schema_version = expect_int(payload, "schema_version", error=_field_error)
    if schema_version != _JOB_STATE_SCHEMA_VERSION:
        raise JobFileError("state.json schema_version 不受支持。")
    sequence = expect_int(payload, "sequence", error=_field_error)
    if sequence < 1:
        raise _field_error("sequence")
    status = _parse_enum(payload, "status", TaskStatus)
    if status.value not in WORKER_STATUS_VALUES:
        raise _field_error("status")
    stage = _parse_enum(payload, "stage", WorkStage)
    source = _parse_enum(payload, "source", JobSource)
    artifact_id = expect_optional_str(payload, "artifact_id", error=_field_error)
    artifact_url = expect_optional_str(payload, "artifact_url", error=_field_error)
    local_zip_path = expect_optional_str(payload, "local_zip_path", error=_field_error)
    downloaded_bytes = expect_int(payload, "downloaded_bytes", error=_field_error)
    if downloaded_bytes < 0:
        raise _field_error("downloaded_bytes")
    total_bytes = expect_optional_int(payload, "total_bytes", error=_field_error)
    if total_bytes is not None and total_bytes < 1:
        raise _field_error("total_bytes")
    speed = _expect_speed(payload, "speed_bytes_per_second")
    prepared_dir = expect_optional_str(payload, "prepared_dir", error=_field_error)
    commit_started = _expect_bool(payload, "commit_started")
    error_code = _parse_optional_enum(payload, "error_code", ErrorCode)
    error_message = expect_optional_str(payload, "error_message", error=_field_error)
    if (error_code is None) != (error_message is None):
        raise _field_error("error_code")
    state = JobState(
        sequence=sequence,
        status=status,
        stage=stage,
        source=source,
        artifact_id=artifact_id,
        artifact_url=artifact_url,
        local_zip_path=local_zip_path,
        downloaded_bytes=downloaded_bytes,
        total_bytes=total_bytes,
        speed_bytes_per_second=speed,
        prepared_dir=prepared_dir,
        commit_started=commit_started,
        error_code=error_code,
        error_message=error_message,
    )
    _validate_job_state(state)
    return state


def _state_json_text(state: JobState) -> str:
    payload: dict[str, JSONScalar] = {
        "schema_version": _JOB_STATE_SCHEMA_VERSION,
        "sequence": state.sequence,
        "status": state.status.value,
        "stage": state.stage.value,
        "source": state.source.value,
        "artifact_id": state.artifact_id,
        "artifact_url": state.artifact_url,
        "local_zip_path": state.local_zip_path,
        "downloaded_bytes": state.downloaded_bytes,
        "total_bytes": state.total_bytes,
        "speed_bytes_per_second": state.speed_bytes_per_second,
        "prepared_dir": state.prepared_dir,
        "commit_started": state.commit_started,
        "error_code": state.error_code.value if state.error_code is not None else None,
        "error_message": state.error_message,
    }
    return json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n"


def _validate_job_request(request: JobRequest) -> None:
    _validate_job_id_field(request.job_id, "job_id")
    _validate_start_confirmation(request)
    if isinstance(request.created_at_unix_ms, bool) or request.created_at_unix_ms < 0:
        raise _field_error("created_at_unix_ms")
    if request.supersedes_job_id is not None:
        _validate_job_id_field(request.supersedes_job_id, "supersedes_job_id")
        if request.supersedes_job_id == request.job_id:
            raise JobFileError("supersedes_job_id 不能指向当前作业。")
    if request.source is JobSource.ONLINE:
        if not request.manifest_url or request.local_zip_path is not None:
            raise JobFileError("online 来源必须提供 manifest_url 且 local_zip_path 为空。")
    else:
        if not request.local_zip_path or request.manifest_url is not None:
            raise JobFileError("local 来源必须提供 local_zip_path 且 manifest_url 为空。")
        if not Path(request.local_zip_path).is_absolute():
            raise JobFileError("local_zip_path 必须是绝对路径。", reason="invalid_package")
    validate_update_request(
        purpose=request.purpose,
        source_is_online=request.source is JobSource.ONLINE,
        target=request.target,
        identity=request.identity,
        error=_request_update_error,
    )


def _request_update_error(field: str) -> JobFileError:
    messages = {
        "compatible_update target": "compatible_update 必须锁定完整的在线目标。",
        "compatible_update identity": "compatible_update 目标与作业兼容身份不一致。",
        "repair target": "repair 作业不能携带兼容更新目标。",
    }
    return JobFileError(messages.get(field, f"字段格式无效：{field}"))


def _validate_job_state(state: JobState) -> None:
    if state.sequence < 1:
        raise _field_error("sequence")
    if state.status.value not in WORKER_STATUS_VALUES:
        raise _field_error("status")
    _validate_state_progress(state)
    _validate_state_result(state)


def _validate_state_progress(state: JobState) -> None:
    if state.downloaded_bytes < 0:
        raise _field_error("downloaded_bytes")
    if state.total_bytes is not None:
        if state.total_bytes < 1 or state.downloaded_bytes > state.total_bytes:
            raise _field_error("total_bytes")
    if not math.isfinite(state.speed_bytes_per_second) or state.speed_bytes_per_second < 0:
        raise _field_error("speed_bytes_per_second")


def _validate_state_result(state: JobState) -> None:
    if state.prepared_dir is not None and (not state.prepared_dir or not Path(state.prepared_dir).is_absolute()):
        raise _field_error("prepared_dir")
    has_error = state.error_code is not None and state.error_message is not None
    if state.error_message is not None and not state.error_message:
        raise _field_error("error_message")
    if (state.error_code is None) != (state.error_message is None):
        raise _field_error("error_code")
    if (state.status is TaskStatus.ERROR) != has_error:
        raise _field_error("error_code")


def _read_strict_object(path: Path, allowed_keys: frozenset[str]) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            encoded = handle.read(_JOB_FILE_MAX_BYTES + 1)
        if len(encoded) > _JOB_FILE_MAX_BYTES:
            raise JobFileError(f"{path.name} 超过大小限制。", path=path)
        raw: object = json.loads(encoded.decode("utf-8"), object_pairs_hook=_strict_pairs)
    except JobFileError as exc:
        if exc.path is None:
            raise JobFileError(str(exc), reason=exc.reason, path=path) from exc
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise JobFileError(f"{path.name} 无法读取：{exc}", path=path) from exc
    if not isinstance(raw, dict):
        raise JobFileError(f"{path.name} 必须是对象。", path=path)
    payload: dict[str, object] = cast("dict[str, object]", raw)
    unknown = tuple(key for key in payload if key not in allowed_keys)
    if unknown:
        raise JobFileError(f"{path.name} 存在未知字段：{unknown!r}", path=path)
    return payload


def _strict_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise JobFileError(f"JSON 存在重复字段：{key!r}")
        payload[key] = value
    return payload


def _field_error(field: str) -> JobFileError:
    return JobFileError(f"字段无效：{field}")


def _validate_job_id_field(job_id: str, field: str) -> str:
    try:
        return validate_job_id(job_id)
    except ValueError:
        raise _field_error(field) from None


def _identity_field_error(field: str) -> JobFileError:
    prefix = "identity unknown fields: "
    if field.startswith(prefix):
        return JobFileError(f"identity 存在未知字段：{field.removeprefix(prefix)}")
    return _field_error(field)


def _parse_enum(payload: dict[str, object], key: str, enum_type: type[_EnumT]) -> _EnumT:
    value = payload.get(key)
    if not isinstance(value, str):
        raise _field_error(key)
    try:
        return enum_type(value)
    except ValueError:
        raise _field_error(key) from None


def _parse_optional_enum(payload: dict[str, object], key: str, enum_type: type[_EnumT]) -> _EnumT | None:
    value = payload.get(key)
    if value is None:
        return None
    return _parse_enum(payload, key, enum_type)


def _expect_speed(payload: dict[str, object], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _field_error(key)
    try:
        speed = float(value)
    except OverflowError:
        raise _field_error(key) from None
    if not math.isfinite(speed) or speed < 0:
        raise _field_error(key)
    return speed


def _expect_bool(payload: dict[str, object], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise _field_error(key)
    return value


__all__ = [
    "WORKER_STATUS_VALUES",
    "ControlCommand",
    "ErrorCode",
    "JobControl",
    "JobFileError",
    "JobPaths",
    "JobPurpose",
    "JobRequest",
    "JobSource",
    "JobState",
    "ParentGone",
    "PauseRequested",
    "StopRequested",
    "RuntimeCompatibilityIdentity",
    "HostRequirement",
    "RuntimeArtifactTarget",
    "TaskStatus",
    "WorkStage",
    "default_jobs_root",
    "generate_job_id",
    "job_paths_for",
    "read_job_control",
    "read_job_request",
    "read_job_state",
    "validate_job_id",
    "write_job_control",
    "write_job_request",
    "write_job_state",
    "write_json_text_atomic",
]


def _validate_start_confirmation(request: JobRequest) -> None:
    supported = request.identity.platform == "macos" or (
        request.identity.platform == "windows" and request.purpose is JobPurpose.REPAIR
    )
    if type(request.confirm_start) is not bool or (request.confirm_start and not supported):
        raise _field_error("confirm_start")
