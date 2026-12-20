# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Public command-line entry for installing the Nexus UI Web runtime.

Thin orchestration over the standard downloader pipeline: download,
verification, and the install transaction all live in the existing worker.
This entry only creates one job, allows it immediately (there is no Blender
side to coordinate with here), watches its progress, and verifies the
committed pointer before reporting success.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ..contracts.availability import WebRuntimePackageStatus
from ..runtime.availability.package.file_lock import SystemFileLock
from ..runtime.availability.package.file_operations import filesystem_path
from ..runtime.availability.package.install import public_runtime_layout
from ..runtime.availability.package.install_model import PublicRuntimeInstallError
from ..runtime.availability.package.ownership import runtime_transaction_lock
from ..runtime.availability.package.public_runtime import (
    PublicRuntimePackageLayout,
    RuntimePackagePointerError,
    read_current_pointer,
    resolve_current_runtime_package,
)
from .compatible_update import compatible_update_pending
from .controller_contracts import DownloaderError, JobBusyError
from .diagnostics import failure_facts, read_failure, redact_detail
from .job_manager import DownloaderJobManager
from .job_runtime import JobSnapshot, SubprocessWorkerLauncher, WorkerLauncher
from .model import (
    ErrorCode,
    HostRequirement,
    JobFileError,
    JobSource,
    JobState,
    TaskStatus,
    WorkStage,
    default_jobs_root,
    job_paths_for,
    read_job_state,
)
from .panel_copy import _COPY
from .platform_identity import current_compatibility_identity
from .prepared_package import PackageError, require_original_repair_identity
from .transfer import DEFAULT_MANIFEST_URL

EXIT_OK = 0
EXIT_CANCELLED = 1
EXIT_USAGE = 2
EXIT_NETWORK = 10
EXIT_INVALID_PACKAGE = 11
EXIT_IN_USE = 12
EXIT_INSTALL_FAILED = 13
EXIT_VERIFY_FAILED = 14

_WATCH_INTERVAL_SECONDS = 0.25


@dataclass(frozen=True, slots=True)
class _CliResult:
    """One terminal CLI outcome ready for both human and machine output."""

    ok: bool
    code: str
    exit_code: int
    message: str
    detail: str | None = None
    package_id: str | None = None


_ERROR_OUTCOMES: dict[ErrorCode, tuple[str, int, str]] = {
    ErrorCode.OFFLINE: ("network", EXIT_NETWORK, "当前环境不允许联网下载。"),
    ErrorCode.NETWORK: ("network", EXIT_NETWORK, "下载失败，请检查网络后重试。"),
    ErrorCode.INVALID_MANIFEST: ("invalid_manifest", EXIT_NETWORK, "下载清单无效。"),
    ErrorCode.INCOMPATIBLE: ("incompatible", EXIT_NETWORK, "当前插件与该平台提供的组件不兼容。"),
    ErrorCode.NO_PACKAGE: ("no_package", EXIT_NETWORK, "没有可用于此电脑的运行组件。"),
    ErrorCode.TARGET_CHANGED: ("target_changed", EXIT_NETWORK, "下载目标已变化，请重试。"),
    ErrorCode.SPACE: ("install_failed", EXIT_INSTALL_FAILED, "磁盘空间不足，请清理后重试。"),
    ErrorCode.INVALID_PACKAGE: ("invalid_package", EXIT_INVALID_PACKAGE, "安装包无效，请重新下载或更换安装包。"),
    ErrorCode.IN_USE: ("in_use", EXIT_IN_USE, "运行组件正在被使用，请关闭所有正在使用它的 Blender 后重试。"),
    ErrorCode.INSTALL: ("install_failed", EXIT_INSTALL_FAILED, "安装事务失败，请重试。"),
    ErrorCode.START: ("start_failed", EXIT_VERIFY_FAILED, "安装完成但运行组件未能通过复核。"),
    ErrorCode.WORKER: ("install_failed", EXIT_INSTALL_FAILED, "后台安装进程意外结束，请重试。"),
}

_STAGE_TEXT: dict[WorkStage, str] = {
    WorkStage.FETCH: "正在获取安装信息…",
    WorkStage.DOWNLOAD: "正在下载运行组件…",
    WorkStage.VERIFY: "正在校验下载文件…",
    WorkStage.EXTRACT: "正在解压运行组件…",
    WorkStage.INSTALL: "正在安装运行组件…",
    WorkStage.START: "正在完成安装…",
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m nexus_web.runtime_downloader",
        description="安装 Nexus UI Web 运行组件 / Install the Nexus UI Web runtime.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    install = subparsers.add_parser("install", help="安装运行组件 / install the runtime")
    source = install.add_mutually_exclusive_group(required=True)
    source.add_argument("--online", action="store_true", help="在线下载安装 / download and install online")
    source.add_argument(
        "--zip", dest="zip_path", metavar="PATH", help="从本地 ZIP 安装 / install from a local ZIP file"
    )
    install.add_argument(
        "--manifest-url", metavar="URL", default=None, help="覆盖下载清单地址 / override the manifest URL"
    )
    install.add_argument("--json", action="store_true", help="机器可读输出 / machine-readable output")
    install.add_argument("--yes", action="store_true", help="跳过交互确认 / skip the confirmation prompt")
    return parser


def _emit(result: _CliResult, *, json_mode: bool) -> int:
    if json_mode:
        payload: dict[str, object] = {"ok": result.ok, "code": result.code, "message": result.message}
        if result.detail:
            payload["detail"] = result.detail
        if result.package_id:
            payload["package_id"] = result.package_id
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(result.message + "\n")
        if result.detail:
            sys.stdout.write(result.detail + "\n")
    return result.exit_code


def _confirm(args: argparse.Namespace, manifest_url: str | None) -> bool:
    stream = sys.stderr if args.json else sys.stdout
    try:
        if args.online:
            stream.write(
                f"将下载并安装 Nexus UI Web 运行组件 / Download and install the Nexus UI Web runtime:\n  {manifest_url}\n"
            )
        else:
            stream.write(f"将安装本地运行组件包 / Install the local runtime package:\n  {args.zip_path}\n")
        stream.write("继续？/ Continue? [y/N] ")
        stream.flush()
        answer = input()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in {"y", "yes"}


def _progress_text(snapshot: JobSnapshot) -> str:
    text = _STAGE_TEXT.get(snapshot.stage)
    if text is None:
        return ""
    if snapshot.stage is WorkStage.DOWNLOAD and snapshot.total_bytes:
        percent = min(100, int(snapshot.downloaded_bytes * 100 / snapshot.total_bytes))
        return f"正在下载运行组件… {percent}%"
    return text or ""


def _watch(manager: DownloaderJobManager, job_id: str, *, json_mode: bool, owner: SystemFileLock) -> JobSnapshot:
    last_text = ""
    while True:
        snapshot = manager.snapshot(job_id)
        if snapshot.worker_alive and snapshot.status is TaskStatus.WAITING and snapshot.stage is WorkStage.NONE:
            if owner.acquire(blocking=False):
                manager.allow_install(job_id)
        if not json_mode:
            text = _progress_text(snapshot)
            if text and text != last_text:
                sys.stdout.write(text + "\n")
                sys.stdout.flush()
                last_text = text
        if not snapshot.worker_alive:
            break
        time.sleep(_WATCH_INTERVAL_SECONDS)
    manager.wait_for_exit(job_id, timeout_seconds=5.0)
    return manager.snapshot(job_id)


def _evaluate_terminal_state(job_id: str, *, jobs_root: Path, exit_code: int | None) -> _CliResult | None:
    """Judge one finished job by its raw persisted state; None means success."""

    try:
        state = read_job_state(job_paths_for(jobs_root, job_id).state_path)
    except (JobFileError, OSError):
        state = None
    if state is not None and state.error_code is not None:
        return _terminal_failure(state, job_paths_for(jobs_root, job_id).job_dir)
    if exit_code not in (None, 0):
        return _CliResult(False, "install_failed", EXIT_INSTALL_FAILED, "后台安装进程异常退出，请重试。")
    if state is None or state.status is not TaskStatus.WAITING or state.stage is not WorkStage.START:
        return _CliResult(False, "install_failed", EXIT_INSTALL_FAILED, "后台安装进程意外结束，请重试。")
    return None


def _terminal_failure(state: JobState, job_dir: Path) -> _CliResult:
    assert state.error_code is not None
    outcome = _ERROR_OUTCOMES.get(state.error_code)
    code, mapped_exit, message = (
        outcome if outcome is not None else ("install_failed", EXIT_INSTALL_FAILED, "安装失败，请重试。")
    )
    facts = read_failure(job_dir, state.sequence, state.stage.value)
    if facts is not None and facts.reason not in {"install", "network"}:
        message = _COPY.get(facts.reason, (message, message))[0]
    detail = (
        facts.detail
        if facts is not None
        else (None if state.error_message is None else redact_detail(state.error_message))
    )
    return _CliResult(False, code, mapped_exit, message, detail=detail)


def _verify_committed(layout: PublicRuntimePackageLayout) -> str:
    """Return the committed package id; raise RuntimePackagePointerError when inconsistent."""

    resolution = resolve_current_runtime_package(layout)
    if resolution.status is not WebRuntimePackageStatus.AVAILABLE or compatible_update_pending(layout):
        raise RuntimePackagePointerError(resolution.message)
    pointer = read_current_pointer(layout)
    if not layout.ready_path(pointer.package_id).is_file():
        raise RuntimePackagePointerError("installed package is missing its ready sentinel")
    if not layout.package_root(pointer.package_id).is_dir():
        raise RuntimePackagePointerError("installed package root is missing")
    return pointer.package_id


@dataclass(frozen=True, slots=True)
class _InstallPlan:
    """Validated install input ready to become one downloader job."""

    identity: HostRequirement
    layout: PublicRuntimePackageLayout
    manifest_url: str | None
    zip_path: Path | None


def _plan_install(args: argparse.Namespace) -> _InstallPlan | _CliResult:
    if args.manifest_url is not None and not args.online:
        return _CliResult(False, "usage", EXIT_USAGE, "--manifest-url 只能与 --online 一起使用。")
    zip_path = None
    if args.zip_path is not None:
        zip_path = Path(args.zip_path)
        if not zip_path.is_absolute():
            return _CliResult(False, "usage", EXIT_USAGE, "--zip 需要一个已存在 ZIP 文件的绝对路径。")
    try:
        identity = current_compatibility_identity()
        layout = public_runtime_layout(identity.platform, identity.arch)
    except PublicRuntimeInstallError as exc:
        return _CliResult(
            False, "install_failed", EXIT_INSTALL_FAILED, "此平台暂不支持 Nexus UI Web 运行组件。", detail=str(exc)
        )
    manifest_url = (args.manifest_url or DEFAULT_MANIFEST_URL) if args.online else None
    return _InstallPlan(identity=identity, layout=layout, manifest_url=manifest_url, zip_path=zip_path)


def _finish_install(
    manager: DownloaderJobManager,
    job_id: str,
    snapshot: JobSnapshot,
    *,
    layout: PublicRuntimePackageLayout,
) -> _CliResult:
    failure = _evaluate_terminal_state(
        job_id,
        jobs_root=default_jobs_root(),
        exit_code=snapshot.last_worker_exit_code,
    )
    if failure is not None:
        return failure
    try:
        package_id = _verify_committed(layout)
        require_original_repair_identity(layout, package_id, manager.read_request(job_id).identity)
    except PackageError as exc:
        message = _COPY.get(exc.reason or exc.code.value, _COPY["invalid_package"])[0]
        return _CliResult(False, exc.code.value, EXIT_VERIFY_FAILED, message, detail=redact_detail(str(exc)))
    except RuntimePackagePointerError as exc:
        return _CliResult(False, "start_failed", EXIT_VERIFY_FAILED, "安装完成但复核未通过，请重试。", detail=str(exc))
    try:
        manager.complete(job_id)
    except (OSError, RuntimeError) as exc:
        return _CliResult(
            False,
            "install_failed",
            EXIT_INSTALL_FAILED,
            "组件文件已就位，但安装清理尚未完成。",
            detail=redact_detail(str(exc)),
        )
    return _CliResult(
        True,
        "ok",
        EXIT_OK,
        "已安装所选运行组件。" if snapshot.commit_started else "现有运行组件已可用。",
        package_id=package_id,
    )


def _can_use_local_path(manager: DownloaderJobManager, path: Path) -> bool:
    if filesystem_path(path).is_file():
        return True
    candidate = manager.scan().resume_candidate
    return candidate is not None and candidate.request.local_zip_path == str(path) and not candidate.selection_rejected


def _run_install(args: argparse.Namespace, *, launcher: WorkerLauncher | None) -> int:
    json_mode = bool(args.json)
    plan = _plan_install(args)
    if isinstance(plan, _CliResult):
        return _emit(plan, json_mode=json_mode)
    manager = DownloaderJobManager(
        jobs_root=default_jobs_root(),
        identity=plan.identity,
        python_launch=(sys.executable,),
        launcher=SubprocessWorkerLauncher() if launcher is None else launcher,
    )
    if plan.zip_path is not None and not _can_use_local_path(manager, plan.zip_path):
        return _emit(
            _CliResult(False, "usage", EXIT_USAGE, "--zip 需要一个已存在 ZIP 文件的绝对路径。"), json_mode=json_mode
        )
    if not args.yes and not _confirm(args, plan.manifest_url):
        return _emit(_CliResult(False, "cancelled", EXIT_CANCELLED, "已取消。"), json_mode=json_mode)
    owner = runtime_transaction_lock(plan.layout)
    try:
        job_id = manager.confirm_repair(
            owner=owner,
            source=JobSource.ONLINE if args.online else JobSource.LOCAL,
            manifest_url=plan.manifest_url,
            local_zip_path=plan.zip_path,
        )
        manager.start(job_id, handoff_owner=owner)
        snapshot = _watch(manager, job_id, json_mode=json_mode, owner=owner)
        return _emit(_finish_install(manager, job_id, snapshot, layout=plan.layout), json_mode=json_mode)
    except JobBusyError as exc:
        return _emit(
            _CliResult(False, "busy", EXIT_INSTALL_FAILED, "另一个安装任务尚未完成，请从原入口继续。", detail=str(exc)),
            json_mode=json_mode,
        )
    except DownloaderError as exc:
        return _emit(
            _CliResult(
                False, "install_failed", EXIT_INSTALL_FAILED, "无法安全继续安装。", detail=redact_detail(str(exc))
            ),
            json_mode=json_mode,
        )
    except KeyboardInterrupt:
        return _emit(
            _CliResult(False, "cancelled", EXIT_CANCELLED, "已取消；安装进程将安全收尾。"), json_mode=json_mode
        )
    finally:
        owner.release()


def main(argv: Sequence[str] | None = None, *, launcher: WorkerLauncher | None = None) -> int:
    """CLI entry; returns the process exit code."""

    args = _build_parser().parse_args(argv)
    if args.command == "install":
        try:
            return _run_install(args, launcher=launcher)
        except (OSError, JobFileError) as exc:
            facts = failure_facts(exc)
            code, exit_code, message = _ERROR_OUTCOMES[ErrorCode.INSTALL]
            if facts.reason != "install":
                message = _COPY.get(facts.reason, (message, message))[0]
            return _emit(_CliResult(False, code, exit_code, message, detail=facts.detail), json_mode=bool(args.json))
    return EXIT_USAGE


__all__ = [
    "EXIT_CANCELLED",
    "EXIT_IN_USE",
    "EXIT_INSTALL_FAILED",
    "EXIT_INVALID_PACKAGE",
    "EXIT_NETWORK",
    "EXIT_OK",
    "EXIT_USAGE",
    "EXIT_VERIFY_FAILED",
    "main",
]
