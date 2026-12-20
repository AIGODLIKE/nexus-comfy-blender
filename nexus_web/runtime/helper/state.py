"""Helper process state owned by one lifecycle facade, separate from installer state."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from ...cef.args import HelperLaunchConfig, HelperSurfaceLaunch
from ...cef.protocol import HelperControlCommandKind
from ...contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ...identity.paths import WebBrowserStateDataPaths, WebHelperDataPaths
from .upstream import HostUpstreamChannel


@dataclass(slots=True)
class HelperProcessState:
    """Single state source for helper process diagnostics and launch context."""

    runtime_id: str
    process: subprocess.Popen[bytes] | None = None
    status: WebHelperStatus = WebHelperStatus.STOPPED
    started_at_monotonic: float | None = None
    last_exit_code: int | None = None
    restart_count: int = 0
    executable: Path | None = None
    working_dir: Path | None = None
    helper_paths: WebHelperDataPaths | None = None
    browser_state_paths: WebBrowserStateDataPaths | None = None
    upstream_channel: HostUpstreamChannel | None = None
    launch_config: HelperLaunchConfig | None = None
    helper_protocol: int | None = None
    message: str = "Nexus UI Web helper is stopped."

    def info(self) -> WebHelperProcessInfo:
        """Return the stable public helper process diagnostics snapshot."""

        data_root = self.helper_paths.root if self.helper_paths is not None else None
        return WebHelperProcessInfo(
            status=self.status,
            pid=self.process.pid if self.process is not None else None,
            executable=str(self.executable) if self.executable is not None else None,
            working_dir=str(self.working_dir) if self.working_dir is not None else None,
            data_root=str(data_root) if data_root is not None else None,
            started_at_monotonic=self.started_at_monotonic,
            last_exit_code=self.last_exit_code,
            restart_count=self.restart_count,
            message=self.message,
        )

    def info_with_status(self, status: WebHelperStatus, message: str) -> WebHelperProcessInfo:
        """Return a one-off status view without mutating the underlying state."""

        return replace(self.info(), status=status, message=message)

    def clear_launch_identity(self) -> None:
        """Forget process-bound launch metadata while keeping diagnostic paths available."""

        self.launch_config = None
        self.upstream_channel = None
        self.helper_protocol = None


SurfaceBindingState = Literal["creating", "create_failed", "active", "close_pending"]


@dataclass(slots=True)
class SurfaceBinding:
    """One launch binding retained until its close ACK confirms removal."""

    launch: HelperSurfaceLaunch
    browser_state_key: str
    state: SurfaceBindingState
    process_pid: int | None
    preload_fingerprint: str = ""
    create_sent: bool = False
    create_sequence: int = 0
    create_confirmed: bool = False
    sent_launch: HelperSurfaceLaunch | None = None
    pending_update: HelperControlCommandKind | None = None
    create_error: str = ""
    close_retry_count: int = 0
    close_retry_due: bool = False
    close_exhausted: bool = False


__all__ = ["HelperProcessState", "SurfaceBinding"]
