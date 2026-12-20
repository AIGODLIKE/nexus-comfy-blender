"""CEF helper command-line and environment construction."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..contracts.types import WebSurfaceScreenGeometry
from ..identity.paths import WebBrowserStateDataPaths, WebHelperDataPaths
from ..identity.runtime import (
    CEF_CACHE_PATH_ENV_NAME,
    CEF_ROOT_DIR_ENV_NAME,
    CONTROL_DIR_ENV_NAME,
    CRASH_DUMPS_DIR_ENV_NAME,
    DATA_ROOT_ENV_NAME,
    HELPER_PROTOCOL_ENV_NAME,
    LOG_DIR_ENV_NAME,
    PACKAGE_PATH_ENV_NAME,
    PROCESS_TOKEN_ENV_NAME,
    RUNTIME_ID_ENV_NAME,
    STATE_DIR_ENV_NAME,
    cli_name,
)
from .control import helper_control_fifo


@dataclass(frozen=True, slots=True)
class HelperFrameChannel:
    """Per-surface frame handoff identity passed to the helper."""

    transport: str
    channel_id: str
    auth_token: str = ""
    broker_service: str = ""
    frame_file: str = ""


@dataclass(frozen=True, slots=True)
class HelperSurfaceLaunch:
    """Per-session browser surface configuration passed to the helper."""

    surface_id: str
    url: str
    frame_channel: HelperFrameChannel
    width: int
    height: int
    scale_factor: float = 1.0
    cef_target_fps: int = 120
    transparent: bool = False
    screen_geometry: WebSurfaceScreenGeometry | None = None
    # Normalized local resource root for virtual-localhost surfaces; empty
    # for remote pages and file/legacy surfaces. Internal control-channel data
    # only -- never part of the page URL, command line, or public contracts.
    resource_root_path: str = ""


@dataclass(frozen=True, slots=True)
class HelperLaunchConfig:
    """Stable launch metadata passed to the local CEF helper."""

    runtime_id: str
    executable: Path
    package_path: Path
    helper_paths: WebHelperDataPaths
    browser_state_paths: WebBrowserStateDataPaths
    host_process_id: int
    resource_cache_dir: Path | None = None
    host_watchdog_fd: int | None = None
    host_watchdog_handle: int | None = None
    helper_key: str = "shared"
    process_token: str | None = None
    helper_protocol: int | None = None
    requires_control_ack: bool = False
    # control_key signs helper control commands in-process; the helper receives
    # the key bytes only through the inherited key_section_handle, never on the
    # command line or in the environment.
    control_key: bytes = b""
    key_section_handle: int | None = None
    # control_event_handle is a non-secret auto-reset event the host signals after
    # writing a control command so the helper reads it immediately instead of
    # waiting out its polling interval. Inherited like the watchdog handle; the
    # bare handle value is fine on the command line because it carries no secret.
    control_event_handle: int | None = None
    # Windows-only inherited anonymous-pipe read handle for host -> helper
    # control commands. POSIX keeps using control-fifo.
    control_pipe_read_handle: int | None = None
    upstream_fd: int | None = None
    upstream_handle: int | None = None
    upstream_slot_count: int = 0
    upstream_payload_capacity: int = 0
    upstream_epoch: int = 0


def helper_command(config: HelperLaunchConfig) -> tuple[str, ...]:
    """Return helper command-line arguments without starting the process."""

    helper_paths = config.helper_paths
    browser_state_paths = config.browser_state_paths
    command = [
        str(config.executable),
        f"{cli_name('runtime-id')}={config.runtime_id}",
        f"{cli_name('cef-root-dir')}={helper_paths.cef_root_dir}",
        f"{cli_name('cache-dir')}={browser_state_paths.cef_cache_path}",
        f"{cli_name('log-dir')}={helper_paths.logs_dir}",
        f"{cli_name('crash-dumps-dir')}={helper_paths.crash_dumps_dir}",
        "--lang=en-US",
        f"{cli_name('control-ack-file')}={helper_paths.control_ack_log_path}",
        f"{cli_name('timing-file')}={helper_paths.timing_log_path}",
        f"{cli_name('helper-key')}={config.helper_key}",
        f"{cli_name('host-pid')}={config.host_process_id}",
    ]
    _append_optional_process_args(command, config)
    _append_control_command_args(command, config, helper_paths)
    _append_upstream_command_args(command, config)
    return tuple(command)


def _append_optional_process_args(command: list[str], config: HelperLaunchConfig) -> None:
    if config.process_token is not None:
        command.append(f"{cli_name('process-token')}={config.process_token}")
    if config.resource_cache_dir is not None:
        command.append(f"{cli_name('resource-cache-dir')}={config.resource_cache_dir}")
    if config.helper_protocol is not None:
        command.append(f"{cli_name('helper-protocol')}={config.helper_protocol}")


def _append_control_command_args(
    command: list[str],
    config: HelperLaunchConfig,
    helper_paths: WebHelperDataPaths,
) -> None:
    if config.host_watchdog_fd is not None:
        command.append(f"{cli_name('host-watchdog-fd')}={config.host_watchdog_fd}")
    if config.host_watchdog_handle is not None:
        command.append(f"{cli_name('host-watchdog-handle')}={config.host_watchdog_handle}")
    if config.key_section_handle is not None:
        # Only the inheritable handle value travels here; the key bytes live in
        # the shared section the helper maps, never on the command line.
        command.append(f"{cli_name('key-handle')}={config.key_section_handle}")
    if config.control_event_handle is not None:
        # Non-secret synchronization handle: signaling it cannot inject a command
        # (commands stay mac/sequence checked), only wake the reader sooner.
        command.append(f"{cli_name('control-event-handle')}={config.control_event_handle}")
    if config.control_pipe_read_handle is not None:
        # Non-secret inherited pipe read handle. The write side stays in the
        # host and is never inherited by the helper.
        command.append(f"{cli_name('control-handle')}={config.control_pipe_read_handle}")
    elif os.name != "nt":
        command.append(f"{cli_name('control-fifo')}={helper_control_fifo(helper_paths)}")


def _append_upstream_command_args(command: list[str], config: HelperLaunchConfig) -> None:
    if config.upstream_fd is not None:
        command.append(f"{cli_name('upstream-fd')}={config.upstream_fd}")
    if config.upstream_handle is not None:
        command.append(f"{cli_name('upstream-handle')}={config.upstream_handle}")
    if config.upstream_slot_count > 0:
        command.append(f"{cli_name('upstream-slot-count')}={config.upstream_slot_count}")
    if config.upstream_payload_capacity > 0:
        command.append(f"{cli_name('upstream-payload-capacity')}={config.upstream_payload_capacity}")
    if config.upstream_epoch > 0:
        command.append(f"{cli_name('upstream-epoch')}={config.upstream_epoch}")


def helper_environment(config: HelperLaunchConfig, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return helper environment variables merged with the caller environment."""

    env = dict(os.environ if base is None else base)
    helper_paths = config.helper_paths
    browser_state_paths = config.browser_state_paths
    env[RUNTIME_ID_ENV_NAME] = config.runtime_id
    env[PACKAGE_PATH_ENV_NAME] = str(config.package_path)
    env[DATA_ROOT_ENV_NAME] = str(helper_paths.root)
    env[CONTROL_DIR_ENV_NAME] = str(helper_paths.control_dir)
    env[STATE_DIR_ENV_NAME] = str(helper_paths.state_dir)
    env[LOG_DIR_ENV_NAME] = str(helper_paths.logs_dir)
    env[CRASH_DUMPS_DIR_ENV_NAME] = str(helper_paths.crash_dumps_dir)
    env[CEF_ROOT_DIR_ENV_NAME] = str(helper_paths.cef_root_dir)
    env[CEF_CACHE_PATH_ENV_NAME] = str(browser_state_paths.cef_cache_path)
    if config.process_token is not None:
        env[PROCESS_TOKEN_ENV_NAME] = config.process_token
    if config.helper_protocol is not None:
        env[HELPER_PROTOCOL_ENV_NAME] = str(config.helper_protocol)
    # disable macOS's nano malloc zone -- it clashes with chromium's own
    # allocator. standard env tweak when embedding CEF.
    env.setdefault("MallocNanoZone", "0")
    return env


__all__ = [
    "HelperFrameChannel",
    "HelperLaunchConfig",
    "HelperSurfaceLaunch",
    "helper_command",
    "helper_environment",
]
