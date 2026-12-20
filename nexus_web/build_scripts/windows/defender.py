"""Fail-closed Microsoft Defender checks for Windows resolver publication."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError


def _windows_defender_executable() -> Path:
    candidates: list[Path] = []
    program_data = os.environ.get("ProgramData", "").strip()
    if program_data:
        platform_root = Path(program_data) / "Microsoft" / "Windows Defender" / "Platform"
        if platform_root.is_dir():
            candidates.extend(
                version / "MpCmdRun.exe"
                for version in sorted(platform_root.iterdir(), key=_platform_version_key, reverse=True)
                if version.is_dir()
            )
    program_files = os.environ.get("ProgramFiles", "").strip()
    if program_files:
        candidates.append(Path(program_files) / "Windows Defender" / "MpCmdRun.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve(strict=True)
    raise PublicRuntimeInstallError("Microsoft Defender command-line scanner is unavailable.")


def _platform_version_key(path: Path) -> tuple[tuple[int, ...], str]:
    """Sort Defender platform directories by numeric version, not text."""

    return tuple(int(part) for part in re.findall(r"\d+", path.name)), path.name


def _run_windows_defender(*args: str, timeout_seconds: int) -> None:
    scanner = _windows_defender_executable()
    try:
        completed = subprocess.run(
            (str(scanner), *args),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PublicRuntimeInstallError(f"Microsoft Defender validation could not complete: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or f"exit code {completed.returncode}"
        raise PublicRuntimeInstallError(f"Microsoft Defender validation failed: {detail[-2000:]}")


def update_windows_defender_signatures() -> None:
    """Require current Defender security intelligence before publication."""

    _run_windows_defender("-SignatureUpdate", timeout_seconds=600)


def scan_resolver_with_windows_defender(path: Path) -> None:
    """Scan one candidate without remediation so a detection fails the transaction."""

    try:
        target = path.resolve(strict=True)
    except OSError as exc:
        raise PublicRuntimeInstallError(f"Microsoft Defender scan target is missing: {path}") from exc
    if not target.is_file():
        raise PublicRuntimeInstallError(f"Microsoft Defender scan target is missing: {path}")
    _run_windows_defender(
        "-Scan",
        "-ScanType",
        "3",
        "-File",
        str(target),
        "-DisableRemediation",
        timeout_seconds=600,
    )


__all__ = ["scan_resolver_with_windows_defender", "update_windows_defender_signatures"]
