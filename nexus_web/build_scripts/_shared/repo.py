"""Shared helpers for Web build scripts run from any working directory."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

BUILD_SCRIPTS_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = BUILD_SCRIPTS_ROOT.parent
REPO_ROOT = WEB_ROOT.parent


def ensure_repo_root_on_path() -> Path:
    """Put the repository root on ``sys.path`` before importing ``web``."""

    repo_root_text = str(REPO_ROOT)
    if repo_root_text not in sys.path:
        sys.path.insert(0, repo_root_text)
    return REPO_ROOT


def write_line(message: str) -> None:
    """Write ``message`` to stdout, appending a trailing newline if absent."""

    sys.stdout.write(message)
    if not message.endswith("\n"):
        sys.stdout.write("\n")


def repo_relative_path(value: str) -> Path:
    """Resolve ``value`` relative to the repository root unless it is absolute."""

    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return REPO_ROOT / path


def optional_path(value: str, default: Path) -> Path:
    """Return the repo-relative path for ``value`` or ``default`` when empty."""

    if not value:
        return default
    return repo_relative_path(value)


def powershell_tool_name() -> str:
    """Prefer PowerShell 7 (``pwsh``) and fall back to Windows PowerShell."""

    if shutil.which("pwsh") is not None:
        return "pwsh"
    return "powershell"


def powershell_command_prefix() -> tuple[str, ...]:
    """Return the PowerShell argv prefix for invoking a script file."""

    return (powershell_tool_name(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File")


__all__ = [
    "BUILD_SCRIPTS_ROOT",
    "REPO_ROOT",
    "WEB_ROOT",
    "ensure_repo_root_on_path",
    "optional_path",
    "powershell_command_prefix",
    "powershell_tool_name",
    "repo_relative_path",
    "write_line",
]
