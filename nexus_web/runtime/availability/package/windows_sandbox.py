"""Grant the CEF restricted app containers read access to an installed payload."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .install_model import PublicRuntimeInstallError


def prepare_windows_runtime_sandbox(package_root: Path) -> None:
    """Apply CEF's LPAC read/execute ACL before publishing the ready marker."""
    if sys.platform != "win32":
        return
    try:
        result = subprocess.run(
            ("icacls.exe", str(package_root), "/grant", "*S-1-15-2-2:(OI)(CI)(RX)"),
            capture_output=True,
            check=False,
            timeout=30,
            creationflags=0x08000000,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PublicRuntimeInstallError("Cannot prepare Windows runtime sandbox access.") from exc
    if result.returncode:
        raise PublicRuntimeInstallError("Cannot grant Windows runtime sandbox read access.")
