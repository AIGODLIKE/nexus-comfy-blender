"""Host composition for the runtime downloader controller."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from ..backend.runtime_downloader.blender import blender_online_state, blender_python_launch
from ..contracts.availability import WebHelperStatus
from ..contracts.errors import report_exception
from ..identity.paths import runtime_cache_root
from ..runtime.availability.checks.lightweight import probe_lightweight_availability
from ..runtime_downloader.controller import (
    DownloaderController,
    DownloaderOnlineState,
    DownloaderTrigger,
    SubprocessWorkerLauncher,
)
from ..runtime_downloader.job_runtime import DownloaderPanelFrame, DownloaderStoragePaths
from ..runtime_downloader.model import default_jobs_root
from ..runtime_downloader.platform_identity import current_compatibility_identity, current_runtime_package_info
from ..runtime_downloader.transfer import resolve_manifest_url

_WEB_ROOT = Path(__file__).resolve().parent.parent


if TYPE_CHECKING:
    from .update_confirmation import UpdateConfirmation


class WebHostRuntimeDownloaderServices:
    """RuntimeServiceGateway composed by the active Web Host."""

    def __init__(self) -> None:
        self._confirmation: UpdateConfirmation | None = None

    def poll_update_confirmation(self, job_id: str, pid: int) -> bool:
        from .update_confirmation import UpdateConfirmation

        if self._confirmation is None:
            self._confirmation = UpdateConfirmation(job_id, pid)
        if (self._confirmation.job_id, self._confirmation.pid) != (job_id, pid):
            raise RuntimeError("Runtime process changed during confirmation")
        return self._confirmation.poll(self.preferred_panel_trigger())

    def close_update_confirmation(self) -> None:
        if self._confirmation is not None:
            self._confirmation.close()
            self._confirmation = None

    def has_active_web_sessions(self) -> bool:
        from ..runtime.gateway.sessions import list_active_sessions

        try:
            return bool(list_active_sessions())
        except RuntimeError:
            return True

    def public_runtime_available(self) -> bool:
        return probe_lightweight_availability(_WEB_ROOT).available

    def runtime_package_in_use(self) -> bool:
        from ..runtime.availability.package.install import public_runtime_layout
        from ..runtime.availability.package.usage import legacy_helper_state_in_use, runtime_package_in_use

        identity = current_compatibility_identity()
        return (
            runtime_package_in_use(public_runtime_layout(identity.platform, identity.arch))
            or legacy_helper_state_in_use()
        )

    def stop_helper(self) -> None:
        from ..runtime.gateway.helper import stop_helper

        stop_helper()

    def stop_frame_broker(self) -> bool:
        from ..runtime.gateway.helper import stop_frame_broker

        return stop_frame_broker()

    def activate_frame_broker(self) -> bool:
        from ..runtime.gateway.helper import activate_frame_broker

        package = current_runtime_package_info(_WEB_ROOT)
        if package is None:
            return True
        if package.package_path is None:
            return False
        return activate_frame_broker(package)

    def invalidate_availability_cache(self) -> None:
        from ..runtime.gateway.helper import invalidate_availability_cache

        invalidate_availability_cache()

    def start_helper(self) -> bool:
        from ..runtime.gateway.helper import start_helper

        return start_helper().status is WebHelperStatus.RUNNING

    def macos_execution_denied(self, app: Path) -> bool:
        # Query only after an explicit retry failed for a marked, still-pending installation.
        try:
            verdict = subprocess.run(
                ("/usr/sbin/spctl", "--assess", "--type", "execute", str(app)),
                capture_output=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return verdict.returncode == 3

    def helper_process_identity(self) -> tuple[int | None, str | None]:
        from ..runtime.gateway.helper import get_helper_status

        helper = get_helper_status()
        return helper.pid, helper.executable

    def snapshot_frame_broker(self, transaction_id: str) -> None:
        from ..runtime.availability.package.install import public_runtime_layout
        from ..runtime.availability.package.public_runtime import validate_runtime_install_id
        from ..runtime.helper.frame_broker_service import snapshot_frame_broker_service
        from ..runtime_downloader.compatible_update import rollback_transaction_path

        transaction_id = validate_runtime_install_id(transaction_id)
        layout = public_runtime_layout("macos", "arm64")
        snapshot_frame_broker_service(rollback_transaction_path(layout, transaction_id))

    def restore_frame_broker(self, transaction_id: str) -> None:
        import shutil

        from ..runtime.availability.package.file_lock import SystemFileLock
        from ..runtime.availability.package.install import public_runtime_layout
        from ..runtime.availability.package.public_runtime import validate_runtime_install_id
        from ..runtime.helper.frame_broker_service import restore_frame_broker_service
        from ..runtime_downloader.compatible_update import read_compatible_update_marker, rollback_transaction_path

        layout = public_runtime_layout("macos", "arm64")
        root = rollback_transaction_path(layout, validate_runtime_install_id(transaction_id))
        with SystemFileLock(layout.lock_path):
            if not (root / "frame_broker_state.json").is_file():
                return
            if read_compatible_update_marker(layout) is not None:
                return
            snapshots = {"frame_broker_state.json", "frame_broker.plist", "pointer-state.json", "current-pointer.json"}
            if any(path.name not in snapshots for path in root.iterdir()):
                raise RuntimeError("Mac pre-commit recovery contains unexpected transaction data.")
            restore_frame_broker_service(root)
            shutil.rmtree(root)

    def runtime_package_blocker_codes(self) -> tuple[str, ...]:
        availability = probe_lightweight_availability(_WEB_ROOT)
        return tuple(blocker.code.value for blocker in availability.blockers)

    def has_active_plugin_bindings(self) -> bool:
        from ..sharing import list_client_leases

        try:
            return any(lease.state == "active" for lease in list_client_leases())
        except RuntimeError:
            return True

    def preferred_panel_trigger(self) -> DownloaderTrigger | None:
        from ..backend.runtime_downloader.panel import panel_candidate_fits
        from ..backend.viewport.area import list_area_candidates

        candidates = tuple(candidate for candidate in list_area_candidates() if panel_candidate_fits(candidate))
        if not candidates:
            return None
        current = next((candidate for candidate in candidates if candidate.is_current), None)
        selected = current or max(candidates, key=lambda item: item.window_region.width * item.window_region.height)
        return DownloaderTrigger(selected.window_pointer, selected.area_pointer)

    def ensure_panel_interaction(self, window_pointer: int) -> bool:
        from .input.events.activation import ensure_web_host_event_bridge_for_window
        from .window.layer_coordination import ensure_web_layer_on_top

        if not ensure_web_host_event_bridge_for_window(window_pointer):
            return False
        return ensure_web_layer_on_top().success

    def panel_frame(self, window_pointer: int, area_pointer: int) -> DownloaderPanelFrame | None:
        from ..backend.runtime_downloader.panel import panel_frame_for_downloader

        return panel_frame_for_downloader(window_pointer, area_pointer)

    def panel_uses_chinese(self) -> bool:
        from ..backend.runtime_downloader.panel import _panel_font

        _font_id, chinese = _panel_font()
        return chinese

    def measure_panel_text(self, text: str, size: int) -> float:
        from ..backend.runtime_downloader.panel import _measure_text_width, _panel_font

        font_id, _chinese = _panel_font()
        return _measure_text_width(font_id, text, size)

    def online_state(self) -> DownloaderOnlineState:
        return blender_online_state()

    def manifest_url(self) -> str | None:
        return resolve_manifest_url(os.environ)

    def provider_generation(self) -> tuple[str, int]:
        from ..provider import require_current_provider

        provider = require_current_provider()
        return provider.owner_id, provider.service_epoch

    def report_error(self, message: str) -> None:
        report_exception("WebRuntimeDownloader", RuntimeError(message), "runtime downloader operation failed")


def new_runtime_downloader_controller() -> DownloaderController:
    return DownloaderController(
        storage=DownloaderStoragePaths(jobs_root=default_jobs_root(), cache_root=runtime_cache_root()),
        identity=current_compatibility_identity(),
        python_launch=blender_python_launch(),
        launcher=SubprocessWorkerLauncher(),
        services=WebHostRuntimeDownloaderServices(),
    )


__all__ = ["WebHostRuntimeDownloaderServices", "new_runtime_downloader_controller"]
