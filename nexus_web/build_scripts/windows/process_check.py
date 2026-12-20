"""Read-only Windows process checks before native runtime maintenance."""

from __future__ import annotations

import subprocess

from nexus_web.identity.runtime import WINDOWS_RUNTIME_EXE_NAME
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError

_ACTIVE_PROCESS_NAMES = frozenset({"blender.exe", WINDOWS_RUNTIME_EXE_NAME.lower()})


def assert_windows_runtime_processes_stopped() -> None:
    """Fail closed while Blender or the Windows Helper can hold active files open."""

    completed = subprocess.run(
        ("tasklist.exe", "/FO", "CSV", "/NH"),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or f"tasklist exited {completed.returncode}"
        raise PublicRuntimeInstallError(f"Cannot verify Windows runtime processes are stopped: {detail}")
    active: set[str] = set()
    for line in completed.stdout.splitlines():
        image_name = line.split(",", maxsplit=1)[0].strip().strip('"').lower()
        if image_name in _ACTIVE_PROCESS_NAMES:
            active.add(image_name)
    if active:
        names = ", ".join(sorted(active))
        raise PublicRuntimeInstallError(
            f"Close Blender and NexusWebUIRuntime before publishing Windows artifacts: {names}"
        )
