"""Low-level helper process ownership."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ...cef.args import HelperLaunchConfig
from ...cef.control import close_helper_control_writer
from ...cef.helper_state import clear_helper_state
from ...cef.launcher import HelperLaunchResult, launch_helper, terminate_helper
from ...cef.process_control import posix_sigkill_signal, terminate_process_group
from ...cef.secret_keys import (
    HelperSecretKeys,
    generate_control_key,
    helper_secret_blob,
    host_frame_master_key,
)
from ...contracts.availability import WebHelperProcessInfo, WebHelperStatus, WebRuntimePackageInfo
from ...identity.paths import (
    WebBrowserStateDataPaths,
    WebDataScope,
    WebHelperDataPaths,
    ensure_runtime_browser_state_data_paths_for_scope,
    ensure_runtime_helper_data_paths_for_scope,
    timing_log_path_for_scope,
)
from ..timing import TimingDetail, WebTimingEvent, write_timing_event
from ..webui.resource.ledger import resource_cache_root
from .compatibility import effective_data_scope
from .lifecycle_policy import HelperLifecyclePolicy
from .process_handles import HelperProcessHandles
from .state import HelperProcessState
from .upstream import HostUpstreamChannel, create_host_upstream_channel

_LaunchHelper = Callable[..., HelperLaunchResult]
_TerminateHelper = Callable[..., int | None]
_Clock = Callable[[], float]
_QuitRequest = Callable[[HelperLaunchConfig], str]
_ResetReadback = Callable[[], None]


@dataclass(frozen=True, slots=True)
class _HelperSecretChannel:
    """Per-launch secret material handed to a helper launch config.

    On non-Windows platforms this is the empty channel (no key section, no
    control event); on Windows it carries the inherited shared-memory handles.
    """

    control_key: bytes
    key_section_handle: int | None
    control_event_handle: int | None


@dataclass(frozen=True, slots=True)
class _HelperPackageLaunchPaths:
    """Resolved launch paths from an available runtime package."""

    executable: Path
    package_path: Path


@dataclass(frozen=True, slots=True)
class _PreparedHelperLaunch:
    scope: WebDataScope
    helper_paths: WebHelperDataPaths
    browser_state_paths: WebBrowserStateDataPaths
    upstream_channel: HostUpstreamChannel
    timing_path: Path
    started_at_monotonic: float


@dataclass(frozen=True, slots=True)
class _HelperLaunchHandles:
    watchdog_read_fd: int | None
    watchdog_handle: int | None
    secret_channel: _HelperSecretChannel
    control_pipe_read_handle: int | None


class HelperProcessOwner:
    """Own helper subprocess resources while writing into HelperProcessState."""

    __slots__ = (
        "_clock",
        "_handles",
        "_launcher",
        "_policy",
        "_state",
        "_stop_pending_since",
        "_stop_stage",
        "_terminator",
    )

    def __init__(
        self,
        *,
        state: HelperProcessState,
        policy: HelperLifecyclePolicy,
        launcher: _LaunchHelper = launch_helper,
        terminator: _TerminateHelper = terminate_helper,
        clock: _Clock = time.monotonic,
    ) -> None:
        self._state = state
        self._policy = policy
        self._launcher = launcher
        self._terminator = terminator
        self._clock = clock
        self._handles = HelperProcessHandles()
        self._stop_pending_since: float | None = None
        self._stop_stage = 0

    def start_new_process(
        self,
        package: WebRuntimePackageInfo,
        *,
        data_scope: WebDataScope | None,
        reset_readback: _ResetReadback,
    ) -> WebHelperProcessInfo:
        """Start a helper subprocess and update the shared process state."""

        self._finish_stop_for_relaunch()
        paths = self._resolve_package_launch_paths(package)
        if paths is None:
            return self._state.info()

        prepared = self._prepare_launch(package, paths, data_scope)
        if prepared is None:
            return self._state.info()

        self._begin_warmup(prepared, reset_readback)
        handles = self._open_launch_handles(prepared.helper_paths)
        if handles is None:
            self.clear_process_handles()
            self._record_warmup_end(
                prepared.timing_path,
                prepared.scope,
                started_at_monotonic=prepared.started_at_monotonic,
                detail={"message": self._state.message, "status": self._state.status.value},
            )
            return self._state.info()

        config = self._build_launch_config(package, paths, prepared, handles)
        self._state.launch_config = config
        result = self._launch_and_release_transfer_handles(config, handles)
        return self._apply_launch_result(result, prepared)

    def _resolve_package_launch_paths(self, package: WebRuntimePackageInfo) -> _HelperPackageLaunchPaths | None:
        executable = Path(package.helper_executable).expanduser() if package.helper_executable else None
        package_path = Path(package.package_path).expanduser() if package.package_path else None
        availability_data_root = Path(package.data_root).expanduser() if package.data_root else None
        if executable is None or package_path is None or availability_data_root is None:
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = "Nexus UI Web helper package is missing launch paths."
            return None
        return _HelperPackageLaunchPaths(
            executable=executable,
            package_path=package_path,
        )

    def _prepare_launch(
        self,
        package: WebRuntimePackageInfo,
        paths: _HelperPackageLaunchPaths,
        data_scope: WebDataScope | None,
    ) -> _PreparedHelperLaunch | None:
        self._state.status = WebHelperStatus.STARTING
        self._state.executable = paths.executable
        self._state.working_dir = paths.package_path
        self._state.helper_paths = None
        self._state.browser_state_paths = None
        provisioned = self._provision_data_paths(data_scope, paths.package_path)
        if provisioned is None:
            return None
        effective_scope, helper_paths, browser_state_paths, upstream_channel = provisioned
        self._state.helper_protocol = package.web_protocol
        return _PreparedHelperLaunch(
            scope=effective_scope,
            helper_paths=helper_paths,
            browser_state_paths=browser_state_paths,
            upstream_channel=upstream_channel,
            timing_path=timing_log_path_for_scope(effective_scope),
            started_at_monotonic=self._clock(),
        )

    def _begin_warmup(self, prepared: _PreparedHelperLaunch, reset_readback: _ResetReadback) -> None:
        write_timing_event(
            prepared.timing_path,
            WebTimingEvent(
                event="helper_warmup_begin",
                runtime_id=self._state.runtime_id,
                helper_key=prepared.scope.helper_key,
                browser_state_key=prepared.scope.browser_state_key,
                detail={"reused": False},
            ),
        )
        reset_readback()
        self.reset_helper_event_logs()

    def _open_launch_handles(self, helper_paths: WebHelperDataPaths) -> _HelperLaunchHandles | None:
        watchdog_read_fd = self._handles.open_host_watchdog()
        watchdog_handle = self._handles.open_windows_host_watchdog()
        secret_channel = self._create_windows_secret_channel(watchdog_read_fd)
        if secret_channel is None:
            return None
        try:
            control_pipe_read_handle = self._handles.open_control_pipe(helper_paths)
        except OSError as exc:
            self._handles.close_fd(watchdog_read_fd)
            self._handles.close_windows_host_watchdog()
            self._handles.close_key_section()
            self._handles.close_control_event()
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = f"Nexus UI Web helper control pipe could not be created: {exc}"
            return None
        if os.name == "nt" and control_pipe_read_handle is None:
            self._handles.close_fd(watchdog_read_fd)
            self._handles.close_windows_host_watchdog()
            self._handles.close_key_section()
            self._handles.close_control_event()
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = "Nexus UI Web helper control pipe could not be created."
            return None
        return _HelperLaunchHandles(
            watchdog_read_fd=watchdog_read_fd,
            watchdog_handle=watchdog_handle,
            secret_channel=secret_channel,
            control_pipe_read_handle=control_pipe_read_handle,
        )

    def _build_launch_config(
        self,
        package: WebRuntimePackageInfo,
        paths: _HelperPackageLaunchPaths,
        prepared: _PreparedHelperLaunch,
        handles: _HelperLaunchHandles,
    ) -> HelperLaunchConfig:
        return HelperLaunchConfig(
            runtime_id=self._state.runtime_id,
            executable=paths.executable,
            package_path=paths.package_path,
            helper_paths=prepared.helper_paths,
            browser_state_paths=prepared.browser_state_paths,
            resource_cache_dir=resource_cache_root(),
            host_process_id=os.getpid(),
            host_watchdog_fd=handles.watchdog_read_fd,
            host_watchdog_handle=handles.watchdog_handle,
            helper_key=prepared.scope.helper_key,
            process_token=prepared.scope.process_token,
            helper_protocol=package.web_protocol,
            # Gates whether the *host* blocks waiting on a control ack, not whether
            # the helper writes one: macOS helpers also emit ack lines, but only the
            # Windows host treats them as a required handshake.
            requires_control_ack=package.platform == "windows",
            control_key=handles.secret_channel.control_key,
            key_section_handle=handles.secret_channel.key_section_handle,
            control_event_handle=handles.secret_channel.control_event_handle,
            control_pipe_read_handle=handles.control_pipe_read_handle,
            upstream_fd=prepared.upstream_channel.transfer_fd,
            upstream_handle=prepared.upstream_channel.transfer_handle,
            upstream_slot_count=prepared.upstream_channel.slot_count,
            upstream_payload_capacity=prepared.upstream_channel.payload_capacity,
            upstream_epoch=prepared.upstream_channel.epoch,
        )

    def _launch_and_release_transfer_handles(
        self,
        config: HelperLaunchConfig,
        handles: _HelperLaunchHandles,
    ) -> HelperLaunchResult:
        try:
            return self._launcher(config, ready_timeout_seconds=self._policy.ready_timeout_seconds)
        finally:
            self._handles.close_fd(handles.watchdog_read_fd)
            self._handles.close_windows_host_watchdog()
            self._handles.close_key_section()
            self._handles.close_control_pipe_read()
            config_upstream = self._state.upstream_channel
            if config_upstream is not None:
                config_upstream.release_transfer_handle()

    def _apply_launch_result(
        self,
        result: HelperLaunchResult,
        prepared: _PreparedHelperLaunch,
    ) -> WebHelperProcessInfo:
        if result.process is None:
            self._handles.close_host_watchdog()
            self.clear_persisted_state()
            self.clear_process_handles()
            self._state.last_exit_code = result.exit_code
            self._state.started_at_monotonic = None
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = result.message
            self._record_warmup_end(
                prepared.timing_path,
                prepared.scope,
                started_at_monotonic=prepared.started_at_monotonic,
                detail={
                    "exit_code": result.exit_code,
                    "message": result.message,
                    "status": self._state.status.value,
                },
            )
            return self._state.info()

        self._state.process = result.process
        self._handles.windows_job = result.windows_job
        self._handles.control_anchor_fd = result.control_anchor_fd
        self._state.last_exit_code = None
        self._state.started_at_monotonic = self._clock()
        self._state.status = WebHelperStatus.RUNNING
        self._state.message = result.message
        self._record_warmup_end(
            prepared.timing_path,
            prepared.scope,
            started_at_monotonic=prepared.started_at_monotonic,
            detail={"pid": result.process.pid, "status": self._state.status.value},
        )
        return self._state.info()

    def _provision_data_paths(
        self, data_scope: WebDataScope | None, package_path: Path
    ) -> tuple[WebDataScope, WebHelperDataPaths, WebBrowserStateDataPaths, HostUpstreamChannel] | None:
        """Resolve helper/browser-state data directories and upstream channel."""

        try:
            effective_scope = effective_data_scope(self._state.runtime_id, data_scope)
            helper_paths = ensure_runtime_helper_data_paths_for_scope(effective_scope, package_path=package_path)
            browser_state_paths = ensure_runtime_browser_state_data_paths_for_scope(
                helper_paths,
                browser_state_key=effective_scope.browser_state_key,
            )
        except (OSError, ValueError) as exc:
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = f"Web runtime data directory is not writable: {exc}"
            return None
        try:
            upstream_channel = create_host_upstream_channel()
        except (OSError, ValueError) as exc:
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = f"Web runtime upstream channel could not be initialized: {exc}"
            return None
        self._state.helper_paths = helper_paths
        self._state.browser_state_paths = browser_state_paths
        self._state.upstream_channel = upstream_channel
        return effective_scope, helper_paths, browser_state_paths, upstream_channel

    def _create_windows_secret_channel(self, watchdog_read_fd: int | None) -> _HelperSecretChannel | None:
        """Create the Windows shared-memory secret channel for the launch.

        Delivers the per-launch control/frame keys to the Windows helper through
        an inherited shared-memory section. Fail closed: if the secure channel
        cannot be created we close the already-opened watchdog handles, set
        ``START_FAILED`` state and return ``None`` so the host refuses to launch
        an unauthenticated helper. control_key also stays in the launch config for
        in-process control signing; the native slot derives its frame key
        separately from the same process-global master (see
        runtime/session/surface/frame_channel.py). On non-Windows platforms this is a no-op
        empty channel.
        """

        if os.name != "nt":
            return _HelperSecretChannel(control_key=b"", key_section_handle=None, control_event_handle=None)
        secret_keys = HelperSecretKeys(
            control_key=generate_control_key(),
            frame_master_key=host_frame_master_key(),
        )
        key_section_handle = self._handles.open_key_section(helper_secret_blob(secret_keys))
        if key_section_handle is None:
            self._handles.close_fd(watchdog_read_fd)
            self._handles.close_windows_host_watchdog()
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = "Nexus UI Web helper secure key channel could not be created."
            return None
        # Optional instant-wakeup channel for the control reader. Perf-only:
        # a failure here is non-fatal -- the helper falls back to polling, so
        # we fail open (unlike the key channel above, which fails closed).
        control_event_handle = self._handles.open_control_event()
        return _HelperSecretChannel(
            control_key=secret_keys.control_key,
            key_section_handle=key_section_handle,
            control_event_handle=control_event_handle,
        )

    def _record_warmup_end(
        self,
        timing_path: Path,
        scope: WebDataScope,
        *,
        started_at_monotonic: float,
        detail: TimingDetail,
    ) -> None:
        write_timing_event(
            timing_path,
            WebTimingEvent(
                event="helper_warmup_end",
                runtime_id=self._state.runtime_id,
                helper_key=scope.helper_key,
                browser_state_key=scope.browser_state_key,
                started_at_monotonic=started_at_monotonic,
                detail=detail,
            ),
        )

    def poll_process(self) -> bool:
        """Poll the helper and return whether a running process exited."""

        process = self._state.process
        if process is None:
            return False
        exit_code = process.poll()
        if exit_code is None:
            if self._state.status != WebHelperStatus.STOPPING:
                self._state.status = WebHelperStatus.RUNNING
            self._reset_restart_count_if_stable()
            return False
        # Same reset on the exit/crash path, before started_at is cleared below:
        # a helper that ran past the stabilization window opens a fresh restart
        # burst even if nothing polled it while healthy (idle keep-alive), so
        # widely separated crashes never accumulate into a permanent latch.
        self._reset_restart_count_if_stable()
        self._handles.close_host_watchdog()
        self.clear_persisted_state()
        self.clear_process_handles()
        self._state.last_exit_code = exit_code
        self._state.started_at_monotonic = None
        if self._state.status == WebHelperStatus.STOPPING:
            self._state.status = WebHelperStatus.STOPPED
            self._state.message = "Nexus UI Web helper stopped."
        elif exit_code == 0:
            self._state.status = WebHelperStatus.EXITED
            self._state.message = "Nexus UI Web helper exited."
        else:
            self._state.status = WebHelperStatus.CRASHED
            self._state.message = f"Nexus UI Web helper exited unexpectedly with code {exit_code}."
        return True

    def _reset_restart_count_if_stable(self) -> None:
        """Refill the restart budget once the helper has proven healthy.

        restart_count is a recent-burst budget, not a lifetime tally. It is
        cleared once the helper has stayed up past the policy's stabilization
        window -- checked both while RUNNING and on the exit/crash path (before
        started_at is cleared), so the reset still fires when a long-lived helper
        exits without anything having polled it while healthy. This mirrors a
        supervisor resetting its restart count after a stable period (cf. kubelet
        resetting backoff after a successful run) and stops two crashes separated
        by long healthy runs from permanently tripping RESTART_LIMITED.
        """

        if self._state.restart_count == 0:
            return
        started_at = self._state.started_at_monotonic
        if started_at is None:
            return
        if self._clock() - started_at >= self._policy.restart_count_reset_after_seconds:
            self._state.restart_count = 0

    def begin_stop(self, *, quit_request: _QuitRequest) -> WebHelperProcessInfo:
        """Request controlled shutdown without blocking; poll_stop() finishes it."""

        self.poll_process()
        process = self._state.process
        if process is None or process.poll() is not None:
            self._handles.close_host_watchdog()
            self.clear_persisted_state()
            self.clear_process_handles()
            self._stop_pending_since = None
            self._stop_stage = 0
            self._state.status = WebHelperStatus.STOPPED
            self._state.message = "Nexus UI Web helper is stopped."
            return self._state.info()
        self._state.status = WebHelperStatus.STOPPING
        if self._state.launch_config is not None:
            self._state.message = quit_request(self._state.launch_config)
        self._handles.close_host_watchdog()
        self._stop_pending_since = self._clock()
        self._stop_stage = 0
        return self._state.info()

    def poll_stop(self) -> bool:
        """Advance one non-blocking stop; return True once fully stopped."""

        if self._state.status != WebHelperStatus.STOPPING:
            return True
        process = self._state.process
        if process is None:
            self._state.status = WebHelperStatus.STOPPED
            self._state.message = "Nexus UI Web helper stopped."
            return True
        exit_code = process.poll()
        if exit_code is not None:
            self._finalize_stopped(exit_code)
            return True
        since = self._stop_pending_since
        if since is None:
            self._stop_pending_since = self._clock()
            return False
        return self._escalate_stop(process, elapsed=self._clock() - since)

    def _finalize_stopped(self, exit_code: int) -> None:
        self._reset_restart_count_if_stable()
        self._handles.close_host_watchdog()
        self.clear_persisted_state()
        self.clear_process_handles()
        self._state.last_exit_code = exit_code
        self._state.started_at_monotonic = None
        self._stop_pending_since = None
        self._stop_stage = 0
        self._state.status = WebHelperStatus.STOPPED
        self._state.message = "Nexus UI Web helper stopped."

    def _escalate_stop(self, process: subprocess.Popen[bytes], *, elapsed: float) -> bool:
        timeout = self._policy.shutdown_timeout_seconds
        if self._stop_stage == 0 and elapsed >= timeout:
            if not terminate_process_group(process, signal_number=signal.SIGTERM):
                try:
                    process.terminate()
                except OSError:
                    pass
            self._stop_stage = 1
            return False
        if self._stop_stage == 1 and elapsed >= timeout + 1.0:
            force_signal = posix_sigkill_signal()
            try:
                if force_signal is None or not terminate_process_group(process, signal_number=force_signal):
                    process.kill()
            except OSError:
                pass
            self._stop_stage = 2
            return False
        if self._stop_stage == 2 and elapsed >= timeout + 2.0:
            # Escalation is exhausted; release host-side resources rather than wait forever.
            self._handles.close_host_watchdog()
            self.clear_persisted_state()
            self.clear_process_handles()
            self._stop_pending_since = None
            self._state.status = WebHelperStatus.STOPPED
            self._state.message = "Nexus UI Web helper did not exit cleanly; released its resources."
            return True
        return False

    def _finish_stop_for_relaunch(self) -> None:
        """Complete one in-flight non-blocking stop before this owner launches again."""

        if self._state.status != WebHelperStatus.STOPPING:
            return
        process = self._state.process
        if process is not None and process.poll() is None:
            self._terminator(process, shutdown_timeout_seconds=self._policy.shutdown_timeout_seconds)
        self._handles.close_host_watchdog()
        self.clear_persisted_state()
        self.clear_process_handles()
        self._stop_pending_since = None
        self._stop_stage = 0
        self._state.status = WebHelperStatus.STOPPED
        self._state.message = "Nexus UI Web helper stopped."
        self._state.started_at_monotonic = None

    def stop(self, *, quit_request: _QuitRequest) -> WebHelperProcessInfo:
        """Request controlled helper shutdown and release process resources."""

        self.poll_process()
        process = self._state.process
        if process is None:
            self._handles.close_host_watchdog()
            self.clear_persisted_state()
            self.clear_process_handles()
            self._state.status = WebHelperStatus.STOPPED
            self._state.message = "Nexus UI Web helper is stopped."
            return self._state.info()

        self._state.status = WebHelperStatus.STOPPING
        self._state.message = "Stopping Nexus UI Web helper."
        if self._state.launch_config is not None:
            self._state.message = quit_request(self._state.launch_config)
        self._handles.close_host_watchdog()
        exit_code = self._terminator(process, shutdown_timeout_seconds=self._policy.shutdown_timeout_seconds)
        self.clear_persisted_state()
        self.clear_process_handles()
        self._state.last_exit_code = exit_code
        self._state.started_at_monotonic = None
        self._state.status = WebHelperStatus.STOPPED
        self._state.message = "Nexus UI Web helper stopped."
        return self._state.info()

    def clear_persisted_state(self) -> None:
        if self._state.helper_paths is None:
            return
        close_helper_control_writer(self._state.helper_paths)
        clear_helper_state(self._state.helper_paths)

    def reset_helper_event_logs(self) -> None:
        if self._state.helper_paths is None:
            return
        for path in (self._state.helper_paths.control_ack_log_path,):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue

    def clear_process_handles(self) -> None:
        self._handles.close_control_pipe(self._state.helper_paths)
        upstream_channel = self._state.upstream_channel
        if upstream_channel is not None:
            upstream_channel.close()
        self._handles.close_windows_job()
        self._handles.close_control_anchor()
        self._handles.close_control_event()
        self._state.process = None
        self._state.clear_launch_identity()


__all__ = ["HelperProcessHandles", "HelperProcessOwner"]
