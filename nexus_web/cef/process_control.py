"""Process liveness, signalling, and identity checks for CEF helpers."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import time
from collections.abc import Callable
from typing import cast

from ..contracts.platform import is_posix, is_windows
from ..identity.paths import WebHelperDataPaths
from ..identity.runtime import cli_name
from .control import write_helper_control_line
from .helper_state import PersistedHelperIdentity
from .protocol import format_quit_command
from .windows_lifecycle import windows_process_is_alive

_STALE_QUIT_SEQUENCE = 4_000_000_000
_WINDOWS_PROCESS_COMMAND_TIMEOUT_SECONDS = 2.0
_WINDOWS_PROCESS_TREE_KILL_TIMEOUT_SECONDS = 3.0

_KillProcessGroup = Callable[[int, int], None]


def terminate_process_group(process: subprocess.Popen[bytes], *, signal_number: int) -> bool:
    """Signal a helper process group when the helper was launched as a session leader."""

    return signal_process_group(process.pid, signal_number=signal_number)


def signal_process_group(process_group_id: int, *, signal_number: int) -> bool:
    """Signal one known POSIX process group, returning whether delivery succeeded."""

    if not is_posix() or process_group_id <= 0:
        return False
    try:
        _posix_killpg(process_group_id, signal_number)
    except OSError:
        return False
    return True


def process_group_is_alive(process_group_id: int) -> bool:
    """Conservatively report whether a known POSIX process group still exists."""

    if not is_posix() or process_group_id <= 0:
        return False
    try:
        _posix_killpg(process_group_id, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # Permission and unknown query failures do not prove the group exited.
        return True
    return True


def pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if is_windows():
        return windows_process_is_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # EPERM: pid exists but we can't signal it -- still alive.
        # only ESRCH (ProcessLookupError) means the process is gone.
        return True
    return True


def _request_stale_quit(helper_paths: WebHelperDataPaths) -> None:
    if is_windows():
        return
    try:
        write_helper_control_line(helper_paths, format_quit_command(sequence=_STALE_QUIT_SEQUENCE))
    except (OSError, ValueError):
        return


def _wait_for_exit(pid: int, *, timeout_seconds: float) -> None:
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while time.monotonic() < deadline:
        if not pid_is_alive(pid):
            return
        time.sleep(0.05)  # 20 polls/sec -- cheap enough, no waitpid available here


def stop_state_process(helper_paths: WebHelperDataPaths, state: PersistedHelperIdentity, *, dry_run: bool) -> bool:
    if dry_run:
        return True
    if not pid_is_alive(state.helper_pid):
        return True
    if not _state_process_has_matching_identity(state):
        return False
    if not is_windows():
        _request_stale_quit(helper_paths)
        _wait_for_exit(state.helper_pid, timeout_seconds=0.8)
    return _escalate_state_termination(state)


def _escalate_state_termination(state: PersistedHelperIdentity) -> bool:
    """Run the SIGTERM-then-SIGKILL ladder, returning whether the helper is gone.

    Bails out (returning ``False``) when the live pid no longer carries the
    recorded helper identity, so a reused pid is never signalled.
    """

    if pid_is_alive(state.helper_pid) and not _state_process_has_matching_identity(state):
        return False
    if pid_is_alive(state.helper_pid):
        _terminate_state_process(state, signal.SIGTERM)
        _wait_for_exit(state.helper_pid, timeout_seconds=0.8)
    if pid_is_alive(state.helper_pid):
        if not _state_process_has_matching_identity(state):
            return False
        force_signal = posix_sigkill_signal()
        if force_signal is None:
            force_terminate_windows_process_tree(state.helper_pid)
        else:
            _terminate_state_process(state, force_signal)
        _wait_for_exit(state.helper_pid, timeout_seconds=0.8)
    return not pid_is_alive(state.helper_pid)


def _terminate_state_process(state: PersistedHelperIdentity, signal_number: int) -> None:
    if is_posix() and state.helper_process_group is not None and state.helper_process_group > 0:
        try:
            _posix_killpg(state.helper_process_group, signal_number)
            return
        except OSError:
            pass
    try:
        os.kill(state.helper_pid, signal_number)
    except OSError:
        return


def posix_sigkill_signal() -> int | None:
    if not is_posix():
        return None
    signal_number = getattr(signal, "SIGKILL", None)
    return signal_number if isinstance(signal_number, int) else None


def force_terminate_windows_process_tree(pid: int) -> bool:
    """Force-stop one Windows process tree with the platform command."""

    if not is_windows() or pid <= 0:
        return False
    try:
        completed = subprocess.run(
            ("taskkill", "/PID", str(pid), "/T", "/F"),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_WINDOWS_PROCESS_TREE_KILL_TIMEOUT_SECONDS,
            creationflags=_windows_process_command_creationflags(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def state_is_protected(
    state: PersistedHelperIdentity,
    *,
    protected_process_token: str | None,
    protected_helper_pid: int | None,
) -> bool:
    return (protected_process_token is not None and state.process_token == protected_process_token) or (
        protected_helper_pid is not None and state.helper_pid == protected_helper_pid
    )


def state_process_is_alive(state: PersistedHelperIdentity, *, assume_alive_if_unreadable: bool = False) -> bool:
    """Installation can wait on uncertainty; signalling always requires positive identification."""

    return pid_is_alive(state.helper_pid) and _state_process_has_matching_identity(
        state, if_unreadable=assume_alive_if_unreadable
    )


def _state_process_has_matching_identity(state: PersistedHelperIdentity, *, if_unreadable: bool = False) -> bool:
    process_token = state.process_token
    if not process_token and not if_unreadable:
        return False
    command = _process_command_line(state.helper_pid)
    if command is None:
        return if_unreadable
    if not _command_starts_with_executable(command, state.executable):
        return False
    if not process_token:
        return if_unreadable
    return _command_has_exact_argument(command, f"{cli_name('process-token')}={process_token}")


def _posix_killpg(process_group: int, signal_number: int) -> None:
    killpg = getattr(os, "killpg", None)
    if not callable(killpg):
        raise OSError("POSIX process groups are unavailable on this platform")
    cast(_KillProcessGroup, killpg)(process_group, signal_number)


def _command_starts_with_executable(command: str, executable: str) -> bool:
    command_text = command.lstrip()
    candidates: tuple[str, ...] = (executable, f'"{executable}"', f"'{executable}'")
    if is_windows():
        command_text = command_text.casefold()
        candidates = tuple(candidate.casefold() for candidate in candidates)
    return any(
        command_text == candidate
        or (command_text.startswith(candidate) and command_text[len(candidate) : len(candidate) + 1].isspace())
        for candidate in candidates
    )


def _command_has_exact_argument(command: str, argument: str) -> bool:
    return re.search(rf"(?<!\S){re.escape(argument)}(?!\S)", command) is not None


def _process_command_line(pid: int) -> str | None:
    if is_windows():
        return _windows_process_command_line(pid)
    return _posix_process_command_line(pid)


def _posix_process_command_line(pid: int) -> str | None:
    try:
        completed = subprocess.run(
            ("ps", "-ww", "-p", str(pid), "-o", "command="),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=0.5,
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    command = completed.stdout.strip()
    return command or None


def _windows_process_command_line(pid: int) -> str | None:
    try:
        completed = subprocess.run(
            (
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
                f'(Get-CimInstance Win32_Process -Filter "ProcessId = {pid}").CommandLine',
            ),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_WINDOWS_PROCESS_COMMAND_TIMEOUT_SECONDS,
            creationflags=_windows_process_command_creationflags(),
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    command = completed.stdout.strip()
    return command or None


def _windows_process_command_creationflags() -> int:
    value = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return value if isinstance(value, int) else 0


__all__ = [
    "force_terminate_windows_process_tree",
    "pid_is_alive",
    "posix_sigkill_signal",
    "process_group_is_alive",
    "signal_process_group",
    "state_is_protected",
    "state_process_is_alive",
    "stop_state_process",
    "terminate_process_group",
]


def macos_process_executable(pid: int) -> str | None:
    """Read the actual executable path from the macOS kernel for startup confirmation."""
    import ctypes

    if pid <= 0:
        return None
    library = ctypes.CDLL("/usr/lib/libproc.dylib")
    query = library.proc_pidpath
    query.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
    query.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(4096)
    if query(pid, buffer, len(buffer)) <= 0:
        return None
    return os.fsdecode(buffer.value)
