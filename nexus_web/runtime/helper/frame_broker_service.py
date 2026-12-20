"""macOS frame broker LaunchAgent preparation."""

from __future__ import annotations

import os
import plistlib
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ...contracts.availability import WebRuntimePackageInfo
from ...contracts.errors import WebSessionErrorCode
from ...contracts.json import JSONScalarObject, is_object_mapping
from ...contracts.platform import current_posix_user_id as _current_user_id
from ...contracts.platform import is_macos
from ...identity.runtime import MACOS_FRAME_BROKER_EXECUTABLE_NAME, MACOS_FRAME_BROKER_SERVICE_NAME, PRODUCT_NAME

_LAUNCH_AGENT_DIR = Path.home() / "Library" / "LaunchAgents"
_LAUNCH_AGENT_FILENAME = f"{MACOS_FRAME_BROKER_SERVICE_NAME}.plist"
_SERVICE_STOP_TIMEOUT_SECONDS = 5.0
_SERVICE_STOP_POLL_INTERVAL_SECONDS = 0.05
FrameBrokerLaunchAgentSuccessStatus = Literal[
    "not_required",
    "plist_unchanged",
    "plist_written",
    "plist_ready",
    "loaded",
    "reloaded",
    "stopped",
    "not_loaded",
]
FrameBrokerLaunchAgentStatus = WebSessionErrorCode | FrameBrokerLaunchAgentSuccessStatus


@dataclass(frozen=True, slots=True)
class FrameBrokerLaunchAgentResult:
    """Result of preparing the macOS frame broker LaunchAgent."""

    ok: bool
    status: FrameBrokerLaunchAgentStatus
    message: str
    plist_path: Path | None = None
    broker_executable: Path | None = None


def frame_broker_executable_for_package(package: WebRuntimePackageInfo) -> Path | None:
    """Return the expected broker executable path inside a macOS runtime app."""

    if package.package_path is None:
        return None
    return Path(package.package_path) / "Contents" / "MacOS" / MACOS_FRAME_BROKER_EXECUTABLE_NAME


def frame_broker_launch_agent_plist_path() -> Path:
    """Return the user LaunchAgent plist path for the broker service."""

    return _LAUNCH_AGENT_DIR / _LAUNCH_AGENT_FILENAME


def build_frame_broker_launch_agent_plist(broker_executable: Path) -> dict[str, object]:
    """Build the stable LaunchAgent payload for the broker service."""

    return {
        "Label": MACOS_FRAME_BROKER_SERVICE_NAME,
        "MachServices": {MACOS_FRAME_BROKER_SERVICE_NAME: True},
        "ProgramArguments": [str(broker_executable)],
        "RunAtLoad": False,
        "KeepAlive": False,
    }


def ensure_frame_broker_launch_agent(
    package: WebRuntimePackageInfo,
    *,
    load: bool = True,
) -> FrameBrokerLaunchAgentResult:
    """Write and optionally bootstrap the macOS frame broker LaunchAgent."""

    if not is_macos():
        return FrameBrokerLaunchAgentResult(ok=True, status="not_required", message="Frame broker is macOS-only.")

    broker_executable = frame_broker_executable_for_package(package)
    if broker_executable is None:
        return FrameBrokerLaunchAgentResult(
            ok=False,
            status=WebSessionErrorCode.PACKAGE_PATH_MISSING,
            message=f"{PRODUCT_NAME} runtime package path is missing; cannot locate the frame broker.",
        )
    if not broker_executable.is_file():
        return FrameBrokerLaunchAgentResult(
            ok=False,
            status=WebSessionErrorCode.BROKER_MISSING,
            message=f"{PRODUCT_NAME} frame broker does not exist: {broker_executable}",
            broker_executable=broker_executable,
        )
    if not os.access(broker_executable, os.X_OK):
        return FrameBrokerLaunchAgentResult(
            ok=False,
            status=WebSessionErrorCode.BROKER_NOT_EXECUTABLE,
            message=f"{PRODUCT_NAME} frame broker is not executable: {broker_executable}",
            broker_executable=broker_executable,
        )

    plist_path = frame_broker_launch_agent_plist_path()
    payload = build_frame_broker_launch_agent_plist(broker_executable)
    write_result = _write_plist_if_needed(plist_path, payload)
    if not write_result.ok:
        return FrameBrokerLaunchAgentResult(
            ok=False,
            status=write_result.status,
            message=write_result.message,
            plist_path=plist_path,
            broker_executable=broker_executable,
        )
    if not load:
        return FrameBrokerLaunchAgentResult(
            ok=True,
            status="plist_ready",
            message=f"{PRODUCT_NAME} frame broker LaunchAgent is ready.",
            plist_path=plist_path,
            broker_executable=broker_executable,
        )
    load_result = _bootstrap_launch_agent(plist_path, reload_loaded=write_result.status == "plist_written")
    return FrameBrokerLaunchAgentResult(
        ok=load_result.ok,
        status=load_result.status,
        message=load_result.message,
        plist_path=plist_path,
        broker_executable=broker_executable,
    )


def _write_plist_if_needed(plist_path: Path, payload: dict[str, object]) -> FrameBrokerLaunchAgentResult:
    try:
        existing: object | None = None
        if plist_path.exists():
            with plist_path.open("rb") as handle:
                existing = plistlib.load(handle)
        if existing == payload:
            return FrameBrokerLaunchAgentResult(
                ok=True, status="plist_unchanged", message="LaunchAgent plist unchanged."
            )
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with plist_path.open("wb") as handle:
            plistlib.dump(payload, handle, sort_keys=True)
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        return FrameBrokerLaunchAgentResult(ok=False, status=WebSessionErrorCode.PLIST_WRITE_FAILED, message=str(exc))
    return FrameBrokerLaunchAgentResult(ok=True, status="plist_written", message="LaunchAgent plist written.")


def _bootstrap_launch_agent(plist_path: Path, *, reload_loaded: bool = False) -> FrameBrokerLaunchAgentResult:
    uid = _current_user_id()
    if uid is None:
        return FrameBrokerLaunchAgentResult(
            ok=False,
            status=WebSessionErrorCode.LAUNCHCTL_USER_UNAVAILABLE,
            message="Frame broker LaunchAgent requires a POSIX user id.",
        )
    domain = f"gui/{uid}"
    service = f"{domain}/{MACOS_FRAME_BROKER_SERVICE_NAME}"
    service_loaded = _launchctl(("print", service)).returncode == 0
    if service_loaded and reload_loaded:
        reload_error = _bootout_loaded_service(service)
        if reload_error is not None:
            return reload_error
        service_loaded = False
    if service_loaded:
        return FrameBrokerLaunchAgentResult(ok=True, status="loaded", message="Frame broker LaunchAgent is loaded.")
    return _bootstrap_unloaded_service(domain, plist_path, reloaded=reload_loaded)


def _bootout_loaded_service(service: str) -> FrameBrokerLaunchAgentResult | None:
    completed = _launchctl(("bootout", service))
    if completed.returncode != 0:
        return _launchctl_failure(completed) if _launchctl(("print", service)).returncode == 0 else None
    # bootout can acknowledge a job that is still SIGTERMed. Wait for removal
    # so the following bootstrap cannot mistake that dying job for a loaded one.
    deadline = time.monotonic() + _SERVICE_STOP_TIMEOUT_SECONDS
    while _launchctl(("print", service)).returncode == 0:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return FrameBrokerLaunchAgentResult(
                ok=False,
                status=WebSessionErrorCode.LAUNCHCTL_FAILED,
                message="Frame broker LaunchAgent did not unload before its stop deadline.",
            )
        time.sleep(min(_SERVICE_STOP_POLL_INTERVAL_SECONDS, remaining))
    return None


def _bootstrap_unloaded_service(
    domain: str,
    plist_path: Path,
    *,
    reloaded: bool,
) -> FrameBrokerLaunchAgentResult:
    completed = _launchctl(("bootstrap", domain, str(plist_path)))
    if completed.returncode != 0:
        return _launchctl_failure(completed)
    status: FrameBrokerLaunchAgentSuccessStatus = "reloaded" if reloaded else "loaded"
    message = "Frame broker LaunchAgent reloaded." if reloaded else "Frame broker LaunchAgent loaded."
    return FrameBrokerLaunchAgentResult(ok=True, status=status, message=message)


def _launchctl_failure(completed: subprocess.CompletedProcess[str]) -> FrameBrokerLaunchAgentResult:
    error = completed.stderr.strip() or completed.stdout.strip() or f"launchctl exited {completed.returncode}"
    return FrameBrokerLaunchAgentResult(ok=False, status=WebSessionErrorCode.LAUNCHCTL_FAILED, message=error)


def stop_frame_broker_service() -> FrameBrokerLaunchAgentResult:
    """Bootout the user-level frame broker service when loaded (macOS only)."""

    if not is_macos():
        return FrameBrokerLaunchAgentResult(ok=True, status="not_required", message="Frame broker is macOS-only.")
    uid = _current_user_id()
    if uid is None:
        return FrameBrokerLaunchAgentResult(
            ok=False,
            status=WebSessionErrorCode.LAUNCHCTL_USER_UNAVAILABLE,
            message="Frame broker LaunchAgent requires a POSIX user id.",
        )
    domain = f"gui/{uid}"
    service = f"{domain}/{MACOS_FRAME_BROKER_SERVICE_NAME}"
    if _launchctl(("print", service)).returncode != 0:
        return FrameBrokerLaunchAgentResult(ok=True, status="not_loaded", message="Frame broker service is not loaded.")
    stop_error = _bootout_loaded_service(service)
    if stop_error is not None:
        return stop_error
    return FrameBrokerLaunchAgentResult(ok=True, status="stopped", message="Frame broker service is stopped.")


def _launchctl(args: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("/bin/launchctl", *args),
        check=False,
        capture_output=True,
        text=True,
    )


__all__ = [
    "FrameBrokerLaunchAgentResult",
    "build_frame_broker_launch_agent_plist",
    "ensure_frame_broker_launch_agent",
    "frame_broker_executable_for_package",
    "frame_broker_launch_agent_plist_path",
    "stop_frame_broker_service",
]


def snapshot_frame_broker_service(root: Path) -> None:
    """Persist the exact service file and loaded state before an install stops it."""
    from ..availability.package.public_runtime import atomic_write_json

    state_path = root / "frame_broker_state.json"
    if state_path.exists():
        raise RuntimeError("A frame broker recovery snapshot already exists.")
    plist = frame_broker_launch_agent_plist_path()
    root.mkdir(parents=True, exist_ok=True)
    existed = _snapshot_regular_file(plist, root / "frame_broker.plist")
    uid = _current_user_id()
    if uid is None:
        raise RuntimeError("Frame broker recovery requires a POSIX user id.")
    loaded = _launchctl(("print", f"gui/{uid}/{MACOS_FRAME_BROKER_SERVICE_NAME}")).returncode == 0
    if loaded and not existed:
        raise RuntimeError("Loaded frame broker configuration is missing; maintenance cannot restore it safely.")
    atomic_write_json(state_path, {"schema_version": 1, "existed": existed, "loaded": loaded})


def restore_frame_broker_service(root: Path) -> None:
    """Restore a pre-confirmation snapshot without changing the runtime bundle."""
    from ..availability.package.file_operations import fsync_directory

    state = _read_frame_broker_snapshot(root)
    if state is None:
        return
    stopped = stop_frame_broker_service()
    if not stopped.ok:
        raise RuntimeError(stopped.message)
    plist = frame_broker_launch_agent_plist_path()
    if state["existed"]:
        _replace_service_file(root / "frame_broker.plist", plist)
    else:
        plist.unlink(missing_ok=True)
        if plist.parent.exists():
            fsync_directory(plist.parent)
    if state["loaded"]:
        result = _bootstrap_launch_agent(plist)
        if not result.ok:
            raise RuntimeError(result.message)
    uid = _current_user_id()
    if uid is None:
        raise RuntimeError("Frame broker recovery requires a POSIX user id.")
    loaded = _launchctl(("print", f"gui/{uid}/{MACOS_FRAME_BROKER_SERVICE_NAME}")).returncode == 0
    if loaded != state["loaded"]:
        raise RuntimeError("Frame broker recovery did not restore its loaded state.")
    if state["existed"] and plist.read_bytes() != (root / "frame_broker.plist").read_bytes():
        raise RuntimeError("Frame broker recovery did not restore its configuration.")


def _read_frame_broker_snapshot(root: Path) -> dict[str, bool] | None:
    import json

    state_path = root / "frame_broker_state.json"
    if not state_path.is_file():
        return None
    state: object = json.loads(state_path.read_text(encoding="utf-8"))
    if not is_object_mapping(state) or set(state) != {"schema_version", "existed", "loaded"}:
        raise RuntimeError("Frame broker recovery snapshot is invalid.")
    if state["schema_version"] != 1 or type(state["existed"]) is not bool or type(state["loaded"]) is not bool:
        raise RuntimeError("Frame broker recovery snapshot fields are invalid.")
    return {"existed": state["existed"], "loaded": state["loaded"]}


def _replace_service_file(source: Path, target: Path) -> None:
    import shutil

    from ..availability.package.file_operations import fsync_directory
    from ..availability.package.macos import copy_macos_download_marker

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.install-{os.getpid()}")
    try:
        with source.open("rb") as original, temporary.open("wb") as stream:
            shutil.copyfileobj(original, stream)
            stream.flush()
            shutil.copystat(source, temporary)
            copy_macos_download_marker(source, temporary)
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        fsync_directory(target.parent)
    finally:
        temporary.unlink(missing_ok=True)


def snapshot_macos_bridge_files(root: Path, files: tuple[Path, ...]) -> None:
    """Add the bridge, manifest and portable proof to the existing rollback directory."""
    from ..availability.package.file_operations import sha256_file
    from ..availability.package.public_runtime import atomic_write_json

    payload: JSONScalarObject = {"schema_version": 2, "file_count": len(files)}
    root.mkdir(parents=True, exist_ok=True)
    for index, target in enumerate(files):
        backup = root / f"bridge-{index}"
        existed = _snapshot_regular_file(target, backup)
        payload[f"target_{index}"] = str(target.resolve())
        payload[f"existed_{index}"] = existed
        payload[f"sha256_{index}"] = sha256_file(backup) if existed else None
    atomic_write_json(root / "bridge-files.json", payload)


def restore_macos_bridge_files(root: Path) -> None:
    """Restore only the bridge files frozen by the maintainer transaction."""
    import json

    from ..availability.package.file_operations import fsync_directory, sha256_file

    marker = root / "bridge-files.json"
    if not marker.is_file():
        return
    payload: object = json.loads(marker.read_text())
    count = _bridge_snapshot_count(payload)
    if not is_object_mapping(payload):
        raise RuntimeError("Mac bridge recovery snapshot is invalid.")
    for index in range(count):
        target, existed = _bridge_recovery_target(payload[f"target_{index}"], payload[f"existed_{index}"])
        backup = root / f"bridge-{index}"
        if existed:
            if sha256_file(backup) != payload[f"sha256_{index}"]:
                raise RuntimeError("Mac bridge recovery snapshot was changed.")
            _replace_service_file(backup, target)
        else:
            target.unlink(missing_ok=True)
            if target.parent.exists():
                fsync_directory(target.parent)


def _bridge_snapshot_count(payload: object) -> int:
    if not is_object_mapping(payload):
        raise RuntimeError("Mac bridge recovery snapshot is invalid.")
    count = payload.get("file_count")
    if type(count) is not int or count not in (2, 3):
        raise RuntimeError("Mac bridge recovery snapshot count is invalid.")
    keys = {
        "schema_version",
        "file_count",
        *(f"{field}_{i}" for i in range(count) for field in ("target", "existed", "sha256")),
    }
    if set(payload) != keys or payload["schema_version"] != 2:
        raise RuntimeError("Mac bridge recovery snapshot is invalid.")
    return count


def _bridge_recovery_target(value: object, existed: object) -> tuple[Path, bool]:
    if not isinstance(value, str) or type(existed) is not bool:
        raise RuntimeError("Mac bridge recovery file is invalid.")
    target = Path(value)
    if not target.is_absolute() or target.is_symlink():
        raise RuntimeError("Mac bridge recovery target is unsafe.")
    return target, existed


def _snapshot_regular_file(source: Path, backup: Path) -> bool:
    if source.is_symlink() or (source.exists() and not source.is_file()):
        raise RuntimeError(f"Mac recovery cannot snapshot an unsafe original file: {source}")
    existed = source.is_file()
    if existed:
        _replace_service_file(source, backup)
    return existed
