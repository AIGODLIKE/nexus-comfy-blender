"""Short-lived manifest-only worker used for one compatible-update check."""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

_EXTENSION_ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    if str(_EXTENSION_ROOT) not in sys.path:
        sys.path.insert(0, str(_EXTENSION_ROOT))
    __package__ = "nexus_web.runtime_downloader"

from ..cef.process_control import pid_is_alive
from .model import ErrorCode, HostRequirement, RuntimeArtifactTarget, WorkStage, write_json_text_atomic
from .transfer import (
    TransferError,
    TransferHooks,
    fetch_manifest,
    runtime_artifact_target,
    select_artifact,
    source_key_for_manifest_url,
)
from .update_model import (
    accepts_artifact,
    compatibility_identity,
    parse_requirement,
    parse_target,
    requirement_payload,
    target_payload,
    validate_identity,
    validate_target,
)

_SCHEMA_VERSION: Final = 2
_REQUEST_FILENAME: Final = "request.json"
_RESULT_FILENAME: Final = "result.json"
_REQUEST_KEYS: Final = frozenset(
    {
        "schema_version",
        "owner_id",
        "service_epoch",
        "identity",
        "manifest_url",
        "source_key",
    }
)
_RESULT_KEYS: Final = frozenset(
    {
        "schema_version",
        "owner_id",
        "service_epoch",
        "identity",
        "manifest_url",
        "source_key",
        "target",
        "error",
    }
)


@dataclass(frozen=True, slots=True)
class UpdateCheckRequest:
    owner_id: str
    service_epoch: int
    identity: HostRequirement
    manifest_url: str
    source_key: str


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    owner_id: str
    service_epoch: int
    identity: HostRequirement
    manifest_url: str
    source_key: str
    target: RuntimeArtifactTarget | None
    error: str | None


def check_request_path(check_dir: Path) -> Path:
    return check_dir / _REQUEST_FILENAME


def check_result_path(check_dir: Path) -> Path:
    return check_dir / _RESULT_FILENAME


def build_check_argv(*, python_launch: tuple[str, ...], check_dir: Path, parent_pid: int) -> tuple[str, ...]:
    return (*python_launch, str(Path(__file__).resolve()), str(check_dir), str(parent_pid))


def write_check_request(path: Path, request: UpdateCheckRequest) -> None:
    _validate_request(request)
    payload = {
        "schema_version": _SCHEMA_VERSION,
        "owner_id": request.owner_id,
        "service_epoch": request.service_epoch,
        "identity": requirement_payload(request.identity),
        "manifest_url": request.manifest_url,
        "source_key": request.source_key,
    }
    write_json_text_atomic(path, json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n", durable=True)


def read_check_request(path: Path) -> UpdateCheckRequest:
    payload = _read_object(path, _REQUEST_KEYS)
    if _integer(payload, "schema_version") != _SCHEMA_VERSION:
        raise ValueError("update check request schema is invalid")
    request = UpdateCheckRequest(
        owner_id=_text(payload, "owner_id"),
        service_epoch=_integer(payload, "service_epoch"),
        identity=parse_requirement(payload.get("identity"), error=_check_error),
        manifest_url=_text(payload, "manifest_url"),
        source_key=_text(payload, "source_key"),
    )
    _validate_request(request)
    return request


def write_check_result(path: Path, result: UpdateCheckResult) -> None:
    _validate_result(result)
    payload = {
        "schema_version": _SCHEMA_VERSION,
        "owner_id": result.owner_id,
        "service_epoch": result.service_epoch,
        "identity": requirement_payload(result.identity),
        "manifest_url": result.manifest_url,
        "source_key": result.source_key,
        "target": None if result.target is None else target_payload(result.target),
        "error": result.error,
    }
    write_json_text_atomic(path, json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n", durable=True)


def read_check_result(path: Path) -> UpdateCheckResult:
    payload = _read_object(path, _RESULT_KEYS)
    if _integer(payload, "schema_version") != _SCHEMA_VERSION:
        raise ValueError("update check result schema is invalid")
    error_raw = payload.get("error")
    if error_raw is not None and (not isinstance(error_raw, str) or not error_raw):
        raise ValueError("update check result error is invalid")
    result = UpdateCheckResult(
        owner_id=_text(payload, "owner_id"),
        service_epoch=_integer(payload, "service_epoch"),
        identity=parse_requirement(payload.get("identity"), error=_check_error),
        manifest_url=_text(payload, "manifest_url"),
        source_key=_text(payload, "source_key"),
        target=parse_target(payload.get("target"), error=_check_error),
        error=error_raw,
    )
    if (result.target is None) == (result.error is None):
        raise ValueError("update check result must carry exactly one target or error")
    _validate_result(result)
    return result


def run_check(check_dir: Path, parent_pid: int) -> int:
    try:
        request = read_check_request(check_request_path(check_dir))
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"update check request is invalid: {exc}\n")
        return 3
    if not pid_is_alive(parent_pid):
        return 0

    def check_parent(_stage: WorkStage) -> None:
        if not pid_is_alive(parent_pid):
            raise TransferError(ErrorCode.NETWORK, "parent process exited")

    hooks = TransferHooks(
        check_control=check_parent,
        report_stage=lambda _stage: None,
        report_progress=lambda _downloaded, _total, _speed: None,
        report_lock_wait=lambda: None,
        sleep=time.sleep,
        monotonic=time.monotonic,
    )
    try:
        artifact = select_artifact(fetch_manifest(request.manifest_url, hooks), request.identity)
        result = UpdateCheckResult(
            owner_id=request.owner_id,
            service_epoch=request.service_epoch,
            identity=request.identity,
            manifest_url=request.manifest_url,
            source_key=request.source_key,
            target=runtime_artifact_target(artifact),
            error=None,
        )
    except TransferError as exc:
        result = UpdateCheckResult(
            owner_id=request.owner_id,
            service_epoch=request.service_epoch,
            identity=request.identity,
            manifest_url=request.manifest_url,
            source_key=request.source_key,
            target=None,
            error=f"{exc.code.value}: {exc}",
        )
    try:
        write_check_result(check_result_path(check_dir), result)
    except OSError as exc:
        sys.stderr.write(f"update check result could not be written: {exc}\n")
        return 4
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        return 2
    try:
        parent_pid = int(args[1])
    except ValueError:
        return 2
    return run_check(Path(args[0]).resolve(), parent_pid)


def make_check_request(
    *,
    owner_id: str,
    service_epoch: int,
    identity: HostRequirement,
    manifest_url: str,
) -> UpdateCheckRequest:
    return UpdateCheckRequest(
        owner_id=owner_id,
        service_epoch=service_epoch,
        identity=identity,
        manifest_url=manifest_url,
        source_key=source_key_for_manifest_url(manifest_url),
    )


def _validate_request(request: UpdateCheckRequest) -> None:
    if (
        not request.owner_id
        or "\0" in request.owner_id
        or isinstance(request.service_epoch, bool)
        or request.service_epoch < 1
    ):
        raise ValueError("update check provider generation is invalid")
    if (
        not request.manifest_url
        or "\0" in request.manifest_url
        or request.source_key != source_key_for_manifest_url(request.manifest_url)
    ):
        raise ValueError("update check manifest source is invalid")
    validate_identity(request.identity, error=_check_error)


def _validate_result(result: UpdateCheckResult) -> None:
    _validate_request(
        UpdateCheckRequest(
            owner_id=result.owner_id,
            service_epoch=result.service_epoch,
            identity=result.identity,
            manifest_url=result.manifest_url,
            source_key=result.source_key,
        )
    )
    if (result.target is None) == (result.error is None):
        raise ValueError("update check result must carry exactly one target or error")
    if result.error is not None and ("\0" in result.error or not result.error):
        raise ValueError("update check result error is invalid")
    if result.target is not None:
        validate_target(result.target, error=_check_error)
        if not accepts_artifact(result.identity, compatibility_identity(result.target)):
            raise ValueError("update check target identity is invalid")


def _check_error(field: str) -> ValueError:
    return ValueError(f"update check {field} is invalid")


def _read_object(path: Path, keys: frozenset[str]) -> dict[str, object]:
    raw: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_strict_pairs)
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name} fields are invalid")
    payload = cast(dict[str, object], raw)
    if frozenset(payload) != keys:
        raise ValueError(f"{path.name} fields are invalid")
    return payload


def _strict_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise ValueError(f"duplicate JSON field: {key}")
        payload[key] = value
    return payload


def _text(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid text field: {key}")
    return value


def _integer(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"invalid integer field: {key}")
    return value


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "UpdateCheckRequest",
    "UpdateCheckResult",
    "build_check_argv",
    "check_request_path",
    "check_result_path",
    "make_check_request",
    "read_check_request",
    "read_check_result",
    "run_check",
    "write_check_request",
    "write_check_result",
]
