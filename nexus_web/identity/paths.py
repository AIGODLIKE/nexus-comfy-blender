"""User-level paths and helper data layout for Nexus UI Web."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from ..contracts.platform import is_macos, is_windows
from .runtime import (
    CACHE_DIR_ENV_NAME,
    CONFIG_DIR_ENV_NAME,
    DATA_DIR_ENV_NAME,
    HOME_ENV_NAME,
    USER_DIRECTORY_NAME,
)

_SAFE_NAMESPACE_RE = re.compile(r"[^A-Za-z0-9_.-]+")

# Helper log file names shared by the writer (CLI arg construction) and the
# readers/cleaners so both ends address the same file without drifting.
CONTROL_ACK_LOG_NAME = "control-acks.log"
TIMING_LOG_NAME = "timing.jsonl"

# Helper sub-directory names shared by the forward layout builder here and the
# reverse path reconstruction in orphan cleanup, so both stay byte-identical.
HELPER_CONTROL_DIR_NAME = "control"
HELPER_STATE_DIR_NAME = "state"
HELPER_LOGS_DIR_NAME = "logs"
HELPER_CRASH_DUMPS_DIR_NAME = "crash_dumps"
HELPER_CEF_ROOT_DIR_NAME = "cef_root"


@dataclass(frozen=True, slots=True)
class WebHelperDataPaths:
    """Writable helper-level Web runtime data paths."""

    root: Path
    control_dir: Path
    state_dir: Path
    logs_dir: Path
    crash_dumps_dir: Path
    cef_root_dir: Path

    @property
    def control_ack_log_path(self) -> Path:
        """Return the helper control acknowledgement log path."""

        return self.logs_dir / CONTROL_ACK_LOG_NAME

    @property
    def timing_log_path(self) -> Path:
        """Return the helper timing JSONL log path."""

        return self.logs_dir / TIMING_LOG_NAME


@dataclass(frozen=True, slots=True)
class WebBrowserStateDataPaths:
    """Writable browser-state Web cache paths under one helper root."""

    browser_state_key: str
    cef_cache_path: Path


@dataclass(frozen=True, slots=True)
class WebDataScope:
    """Stable scope used to derive helper and CEF browser-state paths."""

    runtime_id: str
    helper_key: str = "shared"
    browser_state_key: str = "runtime/default"
    process_token: str | None = None


def user_web_runtime_root() -> Path:
    """Return the user-level Web root outside the Extension install tree."""

    override = os.environ.get(HOME_ENV_NAME)
    if override:
        return Path(override).expanduser()
    if is_macos():
        return Path.home() / "Library" / "Application Support" / USER_DIRECTORY_NAME
    if is_windows():
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            return Path(local_appdata) / USER_DIRECTORY_NAME
        return Path.home() / "AppData" / "Local" / USER_DIRECTORY_NAME
    return Path.home() / ".local" / "share" / USER_DIRECTORY_NAME


def runtime_config_dir() -> Path:
    """Return the user-level Web configuration directory."""

    override = os.environ.get(CONFIG_DIR_ENV_NAME)
    if override:
        return Path(override).expanduser()
    home_override = os.environ.get(HOME_ENV_NAME)
    if home_override:
        return Path(home_override).expanduser() / "config"
    if is_macos():
        return Path.home() / "Library" / "Application Support" / USER_DIRECTORY_NAME / "config"
    if is_windows():
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / USER_DIRECTORY_NAME / "config"
        return Path.home() / "AppData" / "Roaming" / USER_DIRECTORY_NAME / "config"
    return user_web_runtime_root() / "config"


def runtime_data_root() -> Path:
    """Return the versioned Web runtime data root."""

    override = os.environ.get(DATA_DIR_ENV_NAME)
    root = Path(override).expanduser() if override else user_web_runtime_root()
    return root / "runtime_data" / "v1"


def runtime_cache_root() -> Path:
    """Return the versioned Web runtime cache root."""

    override = os.environ.get(CACHE_DIR_ENV_NAME)
    if override:
        return Path(override).expanduser() / "runtime_cache" / "v1"
    home_override = os.environ.get(HOME_ENV_NAME)
    if home_override:
        return Path(home_override).expanduser() / "cache" / "runtime_cache" / "v1"
    if is_macos():
        return Path.home() / "Library" / "Caches" / USER_DIRECTORY_NAME / "runtime_cache" / "v1"
    if is_windows():
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            return Path(local_appdata) / USER_DIRECTORY_NAME / "cache" / "runtime_cache" / "v1"
        return Path.home() / "AppData" / "Local" / USER_DIRECTORY_NAME / "cache" / "runtime_cache" / "v1"
    return Path.home() / ".cache" / USER_DIRECTORY_NAME / "runtime_cache" / "v1"


def ensure_runtime_data_root() -> Path:
    """Create and return the versioned Web runtime data root."""

    root = runtime_data_root()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_path_parts(value: str, *, label: str) -> tuple[str, ...]:
    raw_parts = tuple(part.strip() for part in value.split("/"))
    if not raw_parts or any(not part for part in raw_parts):
        raise ValueError(f"Web {label} must be non-empty.")
    parts = tuple(_SAFE_NAMESPACE_RE.sub("_", part).strip("._") for part in raw_parts)
    if any(not part for part in parts):
        raise ValueError(f"Web {label} contains no usable path segment.")
    return parts


def runtime_helper_data_paths_for_scope(scope: WebDataScope, *, package_path: Path | None = None) -> WebHelperDataPaths:
    """Return helper-level paths for one scoped helper launch."""

    helper_parts = _safe_path_parts(scope.helper_key, label="helper_key")
    if scope.process_token is None:
        runtime_parts = _safe_path_parts(scope.runtime_id, label="runtime_id")
        root = runtime_data_root().joinpath("runtimes", *runtime_parts, "helpers", *helper_parts)
        cef_root_dir = runtime_cache_root().joinpath(
            "runtimes", *runtime_parts, "helpers", *helper_parts, HELPER_CEF_ROOT_DIR_NAME
        )
    else:
        process_parts = _safe_path_parts(scope.process_token, label="process_token")
        root = runtime_data_root().joinpath("processes", *process_parts, "helpers", *helper_parts)
        cef_root_dir = runtime_cache_root().joinpath("processes", *process_parts, HELPER_CEF_ROOT_DIR_NAME)
    if package_path is not None:
        # The selected installation directory is immutable for this package. Keep a failed
        # candidate from upgrading a Chromium profile that the rollback process will reopen.
        scope_bytes = os.fsencode(os.path.normcase(cef_root_dir))
        package_bytes = os.fsencode(os.path.normcase(package_path))
        profile = hashlib.sha256(scope_bytes + b"\0" + package_bytes).hexdigest()[:32]
        # Chromium on Windows uses legacy path limits for some per-profile files.
        cef_root_dir = runtime_cache_root() / "profiles" / profile
    return WebHelperDataPaths(
        root=root,
        control_dir=root / HELPER_CONTROL_DIR_NAME,
        state_dir=root / HELPER_STATE_DIR_NAME,
        logs_dir=root / HELPER_LOGS_DIR_NAME,
        crash_dumps_dir=root / HELPER_CRASH_DUMPS_DIR_NAME,
        cef_root_dir=cef_root_dir,
    )


def runtime_browser_state_data_paths_for_scope(
    helper_paths: WebHelperDataPaths,
    *,
    browser_state_key: str,
) -> WebBrowserStateDataPaths:
    """Return browser-state cache paths below the helper CEF root."""

    browser_state_parts = _safe_path_parts(browser_state_key, label="browser_state_key")
    return WebBrowserStateDataPaths(
        browser_state_key=browser_state_key,
        cef_cache_path=helper_paths.cef_root_dir.joinpath("browser_state", *browser_state_parts),
    )


def timing_log_path_for_scope(scope: WebDataScope) -> Path:
    """Return the timing log path for one helper scope."""

    return runtime_helper_data_paths_for_scope(scope).timing_log_path


def ensure_runtime_helper_data_paths_for_scope(
    scope: WebDataScope, *, package_path: Path | None = None
) -> WebHelperDataPaths:
    """Create and return writable helper-level Web directories."""

    paths = runtime_helper_data_paths_for_scope(scope, package_path=package_path)
    for directory in (
        paths.root,
        paths.control_dir,
        paths.state_dir,
        paths.logs_dir,
        paths.crash_dumps_dir,
        paths.cef_root_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    return paths


def ensure_runtime_browser_state_data_paths_for_scope(
    helper_paths: WebHelperDataPaths,
    *,
    browser_state_key: str,
) -> WebBrowserStateDataPaths:
    """Create and return writable browser-state Web cache directories."""

    paths = runtime_browser_state_data_paths_for_scope(
        helper_paths,
        browser_state_key=browser_state_key,
    )
    paths.cef_cache_path.mkdir(parents=True, exist_ok=True)
    return paths


__all__ = [
    "CONTROL_ACK_LOG_NAME",
    "HELPER_CEF_ROOT_DIR_NAME",
    "HELPER_CONTROL_DIR_NAME",
    "HELPER_CRASH_DUMPS_DIR_NAME",
    "HELPER_LOGS_DIR_NAME",
    "HELPER_STATE_DIR_NAME",
    "TIMING_LOG_NAME",
    "WebBrowserStateDataPaths",
    "WebDataScope",
    "WebHelperDataPaths",
    "ensure_runtime_browser_state_data_paths_for_scope",
    "ensure_runtime_helper_data_paths_for_scope",
    "ensure_runtime_data_root",
    "runtime_config_dir",
    "runtime_browser_state_data_paths_for_scope",
    "runtime_cache_root",
    "runtime_helper_data_paths_for_scope",
    "runtime_data_root",
    "timing_log_path_for_scope",
    "user_web_runtime_root",
]
