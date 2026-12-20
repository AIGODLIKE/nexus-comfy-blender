"""Subprocess launcher for the local CEF helper."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import IO, Protocol, cast

from ..contracts.errors import RECOVERABLE_EXCEPTIONS, report_exception
from ..contracts.platform import is_posix, is_windows
from ..identity.runtime import cli_name
from .args import HelperLaunchConfig, helper_command, helper_environment
from .control import (
    close_helper_control_anchor,
    open_helper_control_anchor,
    reset_helper_control_fifo,
)
from .helper_state import HelperStateIdentity, write_helper_state
from .orphans import cleanup_stale_helper_state
from .process_control import (
    force_terminate_windows_process_tree,
    posix_sigkill_signal,
    process_group_is_alive,
    signal_process_group,
    terminate_process_group,
)
from .windows_lifecycle import (
    WindowsKillOnCloseJob,
    create_kill_on_close_job_for_process,
    set_windows_handle_inheritable,
)

_SENSITIVE_COMMAND_PREFIXES = (
    f"{cli_name('process-token')}=",
    f"{cli_name('frame-auth-token')}=",
)
_ROLLBACK_PROCESS_GROUP_WAIT_SECONDS = 1.0
_ROLLBACK_PROCESS_GROUP_POLL_SECONDS = 0.01
_ROLLBACK_INCOMPLETE_MESSAGE = "Helper launch cleanup could not be fully confirmed."
_LAUNCH_CLEANUP_EXCEPTIONS = (*RECOVERABLE_EXCEPTIONS, subprocess.SubprocessError)
_CleanupAction = Callable[[], bool | None]


class _WindowsStartupInfo(Protocol):
    lpAttributeList: dict[str, list[int]]


class _WindowsStartupInfoFactory(Protocol):
    def __call__(self) -> _WindowsStartupInfo: ...


@dataclass(frozen=True, slots=True)
class HelperLaunchResult:
    """Result returned after the helper survived the ready window."""

    process: subprocess.Popen[bytes] | None
    command: tuple[str, ...]
    working_dir: str
    message: str
    exit_code: int | None = None
    control_anchor_fd: int | None = None
    windows_job: WindowsKillOnCloseJob | None = None


@dataclass(frozen=True, slots=True)
class _HelperLaunchContext:
    command: tuple[str, ...]
    working_dir: str
    environment: dict[str, str]
    log_handle: IO[bytes] | None

    @property
    def output_target(self) -> IO[bytes] | int:
        return self.log_handle if self.log_handle is not None else subprocess.DEVNULL


def _prepare_helper_launch(config: HelperLaunchConfig) -> _HelperLaunchContext:
    context = _HelperLaunchContext(
        command=helper_command(config),
        working_dir=str(config.package_path),
        environment=helper_environment(config),
        log_handle=_open_helper_log(config),
    )
    if context.log_handle is not None:
        _write_launch_diagnostics(
            context.log_handle,
            command=context.command,
            working_dir=context.working_dir,
            environment=context.environment,
        )
    return context


def _close_launch_log(context: _HelperLaunchContext) -> None:
    if context.log_handle is not None:
        context.log_handle.close()


def _launch_failure(
    context: _HelperLaunchContext,
    message: str,
    *,
    control_anchor_fd: int | None = None,
) -> HelperLaunchResult:
    log_closed = _run_launch_cleanup(
        lambda: _close_launch_log(context),
        "failed to close helper launch log",
        throttle_key="HelperLaunch:log_cleanup",
    )
    anchor_closed = _run_launch_cleanup(
        lambda: close_helper_control_anchor(control_anchor_fd),
        "failed to close helper launch control anchor",
        throttle_key="HelperLaunch:control_anchor_cleanup",
    )
    result = HelperLaunchResult(
        process=None,
        command=context.command,
        working_dir=context.working_dir,
        message=message,
    )
    return _with_cleanup_status(result, cleanup_incomplete=not (log_closed and anchor_closed))


def _run_launch_cleanup(action: _CleanupAction, message: str, *, throttle_key: str) -> bool:
    try:
        completed = action()
    except _LAUNCH_CLEANUP_EXCEPTIONS as exc:
        report_exception(
            "HelperLaunch",
            exc,
            message,
            throttle_key=throttle_key,
        )
        return False
    if completed is False:
        report_exception(
            "HelperLaunch",
            RuntimeError(message),
            message,
            throttle_key=throttle_key,
        )
        return False
    return True


def _with_cleanup_status(result: HelperLaunchResult, *, cleanup_incomplete: bool) -> HelperLaunchResult:
    if not cleanup_incomplete:
        return result
    return replace(result, message=f"{result.message} {_ROLLBACK_INCOMPLETE_MESSAGE}")


def _rollback_started_helper(
    result: HelperLaunchResult,
    *,
    process: subprocess.Popen[bytes],
    process_group_id: int | None,
    windows_job: WindowsKillOnCloseJob | None,
    control_anchor_fd: int | None,
) -> HelperLaunchResult:
    """Release a failed launch without allowing cleanup errors to hide its cause."""

    cleanup_incomplete = False
    windows_tree_stopped = False
    if windows_job is not None:
        if _run_launch_cleanup(
            windows_job.close_checked,
            "failed to close helper launch Job",
            throttle_key="HelperLaunch:job_cleanup",
        ):
            # KILL_ON_JOB_CLOSE is the Windows process-tree termination guarantee.
            windows_tree_stopped = True
        else:
            cleanup_incomplete = True
    if is_windows() and not windows_tree_stopped:
        windows_tree_stopped = _run_launch_cleanup(
            lambda: force_terminate_windows_process_tree(process.pid),
            "failed to confirm helper launch process-tree termination",
            throttle_key="HelperLaunch:windows_tree_cleanup",
        )
        if not windows_tree_stopped:
            cleanup_incomplete = True
    root_reaped = _run_launch_cleanup(
        lambda: terminate_helper(process, shutdown_timeout_seconds=0.0) is not None,
        "failed to confirm helper launch process exit",
        throttle_key="HelperLaunch:process_cleanup",
    )
    if not root_reaped:
        cleanup_incomplete = True
    if process_group_id is not None:
        process_group_stopped = _run_launch_cleanup(
            lambda: _ensure_process_group_stopped(process_group_id),
            "failed to confirm helper launch process-group termination",
            throttle_key="HelperLaunch:process_group_cleanup",
        )
        if not process_group_stopped:
            cleanup_incomplete = True
    anchor_closed = _run_launch_cleanup(
        lambda: close_helper_control_anchor(control_anchor_fd),
        "failed to close helper launch control anchor",
        throttle_key="HelperLaunch:control_anchor_cleanup",
    )
    if not anchor_closed:
        cleanup_incomplete = True
    return _with_cleanup_status(result, cleanup_incomplete=cleanup_incomplete)


def _ensure_process_group_stopped(process_group_id: int) -> bool:
    if not process_group_is_alive(process_group_id):
        return True
    force_signal = posix_sigkill_signal()
    if force_signal is None or not signal_process_group(process_group_id, signal_number=force_signal):
        return False
    deadline = time.monotonic() + _ROLLBACK_PROCESS_GROUP_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not process_group_is_alive(process_group_id):
            return True
        time.sleep(_ROLLBACK_PROCESS_GROUP_POLL_SECONDS)
    return not process_group_is_alive(process_group_id)


def _spawn_helper(config: HelperLaunchConfig, context: _HelperLaunchContext) -> subprocess.Popen[bytes]:
    if os.name == "posix":
        return subprocess.Popen(
            context.command,
            cwd=context.working_dir,
            env=context.environment,
            stdin=subprocess.DEVNULL,
            stdout=context.output_target,
            stderr=subprocess.STDOUT,
            close_fds=True,
            # new session so SIGINT from the terminal doesn't reach the helper
            start_new_session=True,
            pass_fds=_pass_fds(config.host_watchdog_fd, config.upstream_fd),
        )
    # Windows launch handles must be inheritable only for the Popen call.
    _mark_windows_launch_handles_inheritable(config)
    try:
        return subprocess.Popen(
            context.command,
            cwd=context.working_dir,
            env=context.environment,
            stdin=subprocess.DEVNULL,
            stdout=context.output_target,
            stderr=subprocess.STDOUT,
            close_fds=True,
            startupinfo=_windows_startupinfo(config),
        )
    finally:
        _restore_windows_launch_handles(config)


def _wait_for_helper_startup(
    config: HelperLaunchConfig,
    context: _HelperLaunchContext,
    process: subprocess.Popen[bytes],
    control_anchor_fd: int | None,
    ready_timeout_seconds: float,
) -> HelperLaunchResult:
    helper_process_group: int | None = None
    windows_job: WindowsKillOnCloseJob | None = None
    try:
        _close_launch_log(context)
        helper_process_group = _process_group_id(process)
        windows_job = create_kill_on_close_job_for_process(process.pid)
    except (OSError, ValueError) as exc:
        return _rollback_started_helper(
            HelperLaunchResult(
                process=None,
                command=context.command,
                working_dir=context.working_dir,
                message=f"Nexus UI Web helper launch transaction failed before ownership transfer: {exc}",
            ),
            process=process,
            process_group_id=helper_process_group,
            windows_job=windows_job,
            control_anchor_fd=control_anchor_fd,
        )
    deadline = time.monotonic() + max(0.0, ready_timeout_seconds)
    while time.monotonic() < deadline:
        try:
            exit_code = process.poll()
        except (OSError, subprocess.SubprocessError) as exc:
            return _rollback_started_helper(
                HelperLaunchResult(
                    process=None,
                    command=context.command,
                    working_dir=context.working_dir,
                    message=f"Nexus UI Web helper startup status could not be checked: {exc}",
                ),
                process=process,
                process_group_id=helper_process_group,
                windows_job=windows_job,
                control_anchor_fd=control_anchor_fd,
            )
        if exit_code is not None:
            return _rollback_started_helper(
                HelperLaunchResult(
                    process=None,
                    command=context.command,
                    working_dir=context.working_dir,
                    message=f"Nexus UI Web helper exited during startup with code {exit_code}.",
                    exit_code=exit_code,
                ),
                process=process,
                process_group_id=helper_process_group,
                windows_job=windows_job,
                control_anchor_fd=control_anchor_fd,
            )
        time.sleep(0.01)  # 100Hz poll -- just catching early crashes, not waiting for ready
    try:
        write_helper_state(
            config.helper_paths,
            _launched_helper_identity(
                config,
                helper_pid=process.pid,
                helper_process_group=helper_process_group,
            ),
        )
    except OSError as exc:
        return _rollback_started_helper(
            HelperLaunchResult(
                process=None,
                command=context.command,
                working_dir=context.working_dir,
                message=f"Nexus UI Web helper state could not be persisted: {exc}",
            ),
            process=process,
            process_group_id=helper_process_group,
            windows_job=windows_job,
            control_anchor_fd=control_anchor_fd,
        )
    return HelperLaunchResult(
        process=process,
        command=context.command,
        working_dir=context.working_dir,
        message="Nexus UI Web helper is running.",
        control_anchor_fd=control_anchor_fd,
        windows_job=windows_job,
    )


def launch_helper(config: HelperLaunchConfig, *, ready_timeout_seconds: float) -> HelperLaunchResult:
    """Start the helper and wait briefly for an early crash."""

    context = _prepare_helper_launch(config)
    cleanup_stale_helper_state(config.helper_paths)
    try:
        control_anchor_fd = _initialize_control_channel(config)
    except OSError as exc:
        return _launch_failure(context, f"Nexus UI Web helper control channel failed to initialize: {exc}")
    try:
        process = _spawn_helper(config, context)
    except (OSError, ValueError) as exc:
        _restore_windows_launch_handles(config)
        return _launch_failure(
            context,
            f"Nexus UI Web helper failed to start: {exc}",
            control_anchor_fd=control_anchor_fd,
        )
    return _wait_for_helper_startup(config, context, process, control_anchor_fd, ready_timeout_seconds)


def _initialize_control_channel(config: HelperLaunchConfig) -> int | None:
    if os.name == "posix":
        reset_helper_control_fifo(config.helper_paths)
        return open_helper_control_anchor(config.helper_paths)
    config.helper_paths.control_dir.mkdir(parents=True, exist_ok=True)
    return None


def _launched_helper_identity(
    config: HelperLaunchConfig,
    *,
    helper_pid: int,
    helper_process_group: int | None,
) -> HelperStateIdentity:
    return HelperStateIdentity(
        runtime_id=config.runtime_id,
        process_token=config.process_token,
        helper_pid=helper_pid,
        helper_process_group=helper_process_group,
        host_pid=config.host_process_id,
        executable=config.executable,
    )


def terminate_helper(process: subprocess.Popen[bytes], *, shutdown_timeout_seconds: float) -> int | None:
    """Request helper shutdown and force-kill it only after the timeout."""

    exit_code = process.poll()
    if exit_code is not None:
        return exit_code
    try:
        return process.wait(timeout=max(0.0, shutdown_timeout_seconds))
    except subprocess.TimeoutExpired:
        pass
    try:
        if not terminate_process_group(process, signal_number=signal.SIGTERM):
            process.terminate()
        return process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        force_signal = posix_sigkill_signal()
        try:
            if force_signal is None or not terminate_process_group(process, signal_number=force_signal):
                process.kill()
            return process.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            return process.poll()
    except OSError:
        return process.poll()


def _process_group_id(process: subprocess.Popen[bytes]) -> int | None:
    if not is_posix() or process.pid <= 0:
        return None
    # POSIX helpers are spawned with start_new_session=True, so the process ID
    # is the group ID even if the root exits before rollback records ownership.
    return process.pid


def _pass_fds(*fds: int | None) -> tuple[int, ...]:
    return tuple(fd for fd in fds if fd is not None)


def _windows_launch_handles(config: HelperLaunchConfig) -> list[int]:
    handles: list[int] = []
    if config.host_watchdog_handle is not None:
        handles.append(config.host_watchdog_handle)
    if config.key_section_handle is not None:
        handles.append(config.key_section_handle)
    if config.control_event_handle is not None:
        handles.append(config.control_event_handle)
    if config.control_pipe_read_handle is not None:
        handles.append(config.control_pipe_read_handle)
    if config.upstream_handle is not None:
        handles.append(config.upstream_handle)
    return handles


def _windows_startupinfo(config: HelperLaunchConfig) -> _WindowsStartupInfo | None:
    handles = _windows_launch_handles(config)
    if os.name != "nt" or not handles:
        return None
    startupinfo_factory = getattr(subprocess, "STARTUPINFO", None)
    if not callable(startupinfo_factory):
        return None
    startupinfo = cast(_WindowsStartupInfoFactory, startupinfo_factory)()
    # Explicit handle list: only these handles are inherited by the direct
    # child, so the key section is not exposed to CEF grandchild processes.
    startupinfo.lpAttributeList = {"handle_list": handles}
    return startupinfo


def _mark_windows_launch_handles_inheritable(config: HelperLaunchConfig) -> None:
    if os.name != "nt":
        return
    for handle in _windows_launch_handles(config):
        set_windows_handle_inheritable(handle, True)


def _restore_windows_launch_handles(config: HelperLaunchConfig) -> None:
    if os.name != "nt":
        return
    for handle in _windows_launch_handles(config):
        try:
            set_windows_handle_inheritable(handle, False)
        except OSError:
            continue


def _open_helper_log(config: HelperLaunchConfig) -> IO[bytes] | None:
    try:
        config.helper_paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return (config.helper_paths.logs_dir / "helper.log").open("ab")
    except OSError:
        return None


def _write_launch_diagnostics(
    handle: IO[bytes],
    *,
    command: tuple[str, ...],
    working_dir: str,
    environment: dict[str, str],
) -> None:
    interesting_env = (
        "NEXUS_WEB_UI_CEF_CACHE_PATH",
        "NEXUS_WEB_UI_CEF_ROOT_DIR",
        "NEXUS_WEB_UI_CONTROL_DIR",
        "NEXUS_WEB_UI_CRASH_DUMPS_DIR",
        "NEXUS_WEB_UI_DATA_ROOT",
        "NEXUS_WEB_UI_LOG_DIR",
        "NEXUS_WEB_UI_PACKAGE_PATH",
        "NEXUS_WEB_UI_RUNTIME_ID",
        "NEXUS_WEB_UI_STATE_DIR",
        "PATH",
    )
    lines = [
        "Nexus UI Web Runtime helper launch",
        f"time_utc={datetime.now(timezone.utc).isoformat()}",
        f"working_dir={working_dir}",
        "command:",
        *[f"  argv[{index}]={_redact_command_argument(argument)}" for index, argument in enumerate(command)],
        "environment:",
    ]
    lines.extend(f"  {key}={environment.get(key, '')}" for key in interesting_env)
    lines.append("")
    try:
        handle.write(("\n".join(lines) + "\n").encode("utf-8", errors="replace"))
        handle.flush()
    except OSError:
        return


def _redact_command_argument(argument: str) -> str:
    for prefix in _SENSITIVE_COMMAND_PREFIXES:
        if argument.startswith(prefix):
            return f"{prefix}<redacted>"
    return argument


__all__ = [
    "HelperLaunchResult",
    "launch_helper",
    "terminate_helper",
]
