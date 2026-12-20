"""Cleanup of helper processes started by isolated Blender installation probes."""

from __future__ import annotations

from pathlib import Path

from nexus_web.cef import process_control
from nexus_web.cef.helper_state import HELPER_STATE_FILE, read_helper_state_file
from nexus_web.identity.paths import (
    HELPER_CEF_ROOT_DIR_NAME,
    HELPER_CONTROL_DIR_NAME,
    HELPER_CRASH_DUMPS_DIR_NAME,
    HELPER_LOGS_DIR_NAME,
    WebHelperDataPaths,
)
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError


def stop_probe_helpers(data_root: Path, blender_pid: int, executable: Path) -> None:
    """Stop only helpers belonging to the verified executable and probe host."""
    expected = executable.resolve()
    for path in data_root.rglob(HELPER_STATE_FILE):
        state = read_helper_state_file(path)
        if state is None or state.host_pid != blender_pid or Path(state.executable).resolve() != expected:
            raise PublicRuntimeInstallError("Installation probe helper identity could not be verified for cleanup.")
        root = path.parent.parent
        paths = WebHelperDataPaths(
            root=root,
            control_dir=root / HELPER_CONTROL_DIR_NAME,
            state_dir=path.parent,
            logs_dir=root / HELPER_LOGS_DIR_NAME,
            crash_dumps_dir=root / HELPER_CRASH_DUMPS_DIR_NAME,
            cef_root_dir=root / HELPER_CEF_ROOT_DIR_NAME,
        )
        if not process_control.stop_state_process(paths, state, dry_run=False):
            raise PublicRuntimeInstallError("Installation probe helper is still running; recovery must wait for it.")
