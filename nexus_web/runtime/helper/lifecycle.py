"""Shared helper lifecycle facade for Web."""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from pathlib import Path

from ...cef.args import HelperSurfaceLaunch
from ...cef.commands import request_helper_ack_page_fault, request_helper_upstream_consumed
from ...cef.control import helper_control_write_error
from ...cef.page_data import PageDataMessage, PageDataStatus, PageDataTarget, PageDataWrite
from ...cef.protocol import HelperControlCommandKind
from ...contracts.availability import WebHelperProcessInfo, WebHelperStatus, WebRuntimePackageInfo
from ...contracts.types import WebSurfaceScreenGeometry
from ...identity.paths import WebDataScope, timing_log_path_for_scope
from ..availability.package.install import native_layout_for_public_runtime
from ..availability.package.install_model import PublicRuntimeInstallError
from ..availability.package.public_runtime import runtime_package_layout_for_platform
from ..availability.package.usage import (
    RuntimePackageUsageLease,
    UsagePackageConflictError,
    acquire_runtime_package_usage,
)
from ..input.cursor import WebCursorIntent
from ..input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
from ..input.keyboard import WebKeyboardCommand
from ..input.protocol import WebPointerInputCommand
from ..timing import WebTimingEvent, write_timing_event
from ..webui.helper_event import WebUIHelperEvent
from .compatibility import (
    data_paths_match,
    effective_data_scope,
    helper_binary_protocol_mismatch,
    helper_upstream_status_mismatch,
    package_matches,
)
from .control_channel import HelperControlChannel
from .control_client import HelperControlClient, HelperStatusPayloadResult
from .control_dispatcher import HelperControlAckCompletion, HelperControlDispatcher
from .event_readback import HelperEventReadback
from .frame_ready import HelperFrameReady
from .lifecycle_policy import HelperLifecyclePolicy
from .page_faults import PageFault
from .process_owner import HelperProcessOwner
from .state import HelperProcessState
from .surface_controller import HelperSurfaceController
from .upstream_pending import UpstreamReceipt

_HELPER_STATUS_ACK_TIMEOUT_MESSAGE = "Nexus UI Web helper status ack timed out."


class HelperLifecycle:
    """Thin facade that coordinates one helper process and its subcomponents."""

    def __init__(self, *, runtime_id: str, policy: HelperLifecyclePolicy | None = None) -> None:
        self._policy = HelperLifecyclePolicy() if policy is None else policy
        self._state = HelperProcessState(runtime_id=runtime_id)
        self._lease_token = secrets.token_hex(8)
        self._usage_lease: RuntimePackageUsageLease | None = None
        self._control_channel = HelperControlChannel(policy=self._policy)
        self._control_client = HelperControlClient(channel=self._control_channel, policy=self._policy)
        self._control = HelperControlDispatcher(
            channel=self._control_channel,
            client=self._control_client,
            policy=self._policy,
        )
        self._readback = HelperEventReadback(
            submit=self._consume_upstream,
            failed=self._upstream_failed,
            known_surface=self._known_surface,
            delivery_progress=self._consume_page_data_progress,
            admit_context=self._admit_page_context,
        )
        self._process = HelperProcessOwner(state=self._state, policy=self._policy)
        self._surfaces = HelperSurfaceController(
            state=self._state,
            control=self._control,
            readback=self._readback,
            describe=self.describe,
            policy=self._policy,
        )

    @property
    def policy(self) -> HelperLifecyclePolicy:
        return self._policy

    def describe(self) -> WebHelperProcessInfo:
        failure = (
            helper_control_write_error(self._state.helper_paths)
            if self._state.process is not None and self._state.helper_paths is not None
            else None
        )
        stopped = (
            self._process.poll_stop()
            if self._state.status == WebHelperStatus.STOPPING
            else self._process.poll_process()
        )
        if not stopped and failure is not None:
            if self._state.status != WebHelperStatus.STOPPING:
                self._process.begin_stop(quit_request=self._control.request_quit)
            stopped = self._process.poll_stop()
        if stopped:
            self._release_usage_lease()
            self._surfaces.clear_bindings()
            self._control.clear_pending_acks()
        elif failure is None and self._state.launch_config is not None:
            self._control.pump_acks(
                helper_paths=self._state.helper_paths,
                launch_config=self._state.launch_config,
            )
            self._surfaces.reap_close_completions()
            self._surfaces.advance_creates()
            self._readback.maintain(self._state.upstream_channel)
            self._pump_page_data()
        if failure is not None:
            self._state.message = f"Nexus UI Web helper control write failed: {failure}"
        return self._state.info()

    def read_page_faults(self) -> tuple[PageFault, ...]:
        channel = self._state.upstream_channel
        if channel is None:
            return ()
        self._readback.maintain(channel)

        try:
            return channel.read_page_faults()
        except ValueError as exc:
            if self._state.status != WebHelperStatus.STOPPING:
                self.begin_stop()
            self._state.message = f"Invalid retained page failure: {exc}"
            return ()

    def _consume_upstream(self, receipts: tuple[UpstreamReceipt, ...]) -> bool:
        config = self._state.launch_config
        if config is None or self._state.status == WebHelperStatus.STOPPING:
            return False
        result = request_helper_upstream_consumed(
            config,
            sequence=self._control_channel.next_sequence(),
            epoch=config.upstream_epoch,
            receipts=tuple((receipt.sequence, receipt.status) for receipt in receipts),
        )
        if not result.ok and result.failure_code != "would_block":
            self._upstream_failed(result.message)
        return result.ok

    def _upstream_failed(self, message: str) -> None:
        if self._state.status != WebHelperStatus.STOPPING:
            self.begin_stop()
        self._state.message = message

    def owns_page_fault(self, fault: PageFault) -> bool:
        config = self._state.launch_config
        return (
            config is not None
            and config.upstream_epoch == fault.epoch
            and self._surfaces.surface_creation_sequence(fault.surface_id) == fault.surface_sequence
        )

    def acknowledge_page_fault(self, fault: PageFault) -> None:
        config = self._state.launch_config
        if config is None or config.upstream_epoch != fault.epoch or self._state.status == WebHelperStatus.STOPPING:
            return
        result = request_helper_ack_page_fault(
            config,
            sequence=self._control_channel.next_sequence(),
            epoch=fault.epoch,
            surface_id=fault.surface_id,
            document_id=fault.document_id,
            fault_sequence=fault.sequence,
        )
        if not result.ok and result.failure_code != "would_block":
            self.begin_stop()
            self._state.message = result.message

    def surface_creation_result(self, surface_id: str) -> HelperControlAckCompletion | None:
        return self._surfaces.surface_creation_result(surface_id)

    def ensure_running(
        self,
        package: WebRuntimePackageInfo,
        *,
        data_scope: WebDataScope | None = None,
    ) -> WebHelperProcessInfo:
        current = self.describe()
        if current.status == WebHelperStatus.STOPPING:
            return current
        if (
            current.status == WebHelperStatus.RUNNING
            and data_paths_match(
                runtime_id=self._state.runtime_id,
                current_helper_paths=self._state.helper_paths,
                package_path=package.package_path,
                data_scope=data_scope,
            )
            and package_matches(
                current_helper_protocol=self._state.helper_protocol,
                package=package,
            )
        ):
            self._write_reuse_timing(current, data_scope=data_scope)
            return current
        if current.status == WebHelperStatus.RUNNING:
            self.stop()
        if current.status == WebHelperStatus.CRASHED and self._state.restart_count >= self._policy.max_restart_attempts:
            self._state.status = WebHelperStatus.RESTART_LIMITED
            self._state.message = "Nexus UI Web helper restart limit reached."
            return self._state.info()
        if current.status in {WebHelperStatus.CRASHED, WebHelperStatus.START_FAILED}:
            self._state.restart_count += 1
        self._control.clear_pending_acks()
        if not self._acquire_usage_lease(package, data_scope):
            return self._state.info()
        started = self._process.start_new_process(
            package,
            data_scope=data_scope,
            reset_readback=self._surfaces.clear_bindings,
        )
        if started.status != WebHelperStatus.RUNNING:
            self._release_usage_lease()
            return started
        mismatch = self._helper_binary_protocol_mismatch(package)
        if mismatch is None:
            return self._state.info()
        self.stop()
        self._state.status = WebHelperStatus.START_FAILED
        self._state.message = mismatch
        return self._state.info()

    def add_surface(
        self,
        *,
        surface: HelperSurfaceLaunch,
        browser_state_key: str,
    ) -> WebHelperProcessInfo:
        current = self.describe()
        if current.status != WebHelperStatus.RUNNING:
            return current
        new = not self._surfaces.has_surface(surface.surface_id)
        if new and surface.resource_root_path and not self._surfaces.page_delivery.reserve(surface.surface_id):
            return self._state.info_with_status(WebHelperStatus.START_FAILED, "Page communication admission exhausted.")
        result = self._surfaces.add_surface(surface=surface, browser_state_key=browser_state_key)
        if new and (result.status != WebHelperStatus.RUNNING or not self._surfaces.has_surface(surface.surface_id)):
            self._surfaces.page_delivery.forget(surface.surface_id)
        return result

    def _admit_page_context(self, event: WebUIHelperEvent) -> bool:
        if event.surface_id in self._surfaces.pending_surface_ids():
            return False
        creation = self._surfaces.surface_creation_sequence(event.surface_id or "")
        return self._surfaces.page_delivery.admit_context(event, creation)

    def resize_surface(self, surface_id: str, surface: HelperSurfaceLaunch) -> WebHelperProcessInfo:
        return self._surfaces.resize_surface(surface_id, surface)

    def request_visible_resize(self, surface: HelperSurfaceLaunch) -> WebHelperProcessInfo:
        return self._surfaces.request_visible_resize(surface)

    def take_visible_resize(self, surface: HelperSurfaceLaunch) -> HelperControlAckCompletion | None:
        return self._surfaces.take_visible_resize(surface)

    def forget_visible_resize(self, surface_id: str) -> None:
        self._surfaces.forget_visible_resize(surface_id)

    def update_surface_frame_rate(self, surface_id: str, cef_target_fps: int) -> WebHelperProcessInfo:
        return self._surfaces.update_surface_frame_rate(surface_id, cef_target_fps)

    def update_surface_geometry(
        self,
        surface_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo:
        return self._surfaces.update_surface_geometry(surface_id, geometry)

    def remove_surface(self, surface_id: str) -> WebHelperProcessInfo:
        return self._surfaces.remove_surface(surface_id)

    def begin_stop(self) -> WebHelperProcessInfo:
        info = self._process.begin_stop(quit_request=self._control.request_quit)
        self._release_usage_lease()
        self._surfaces.clear_bindings()
        self._control.clear_pending_acks()
        return info

    def poll_stop(self) -> bool:
        return self._process.poll_stop()

    def stop(self) -> WebHelperProcessInfo:
        info = self._process.stop(quit_request=self._control.request_quit)
        self._release_usage_lease()
        self._surfaces.clear_bindings()
        self._control.clear_pending_acks()
        return info

    def _acquire_usage_lease(self, package: WebRuntimePackageInfo, data_scope: WebDataScope | None) -> bool:
        lease = self._usage_lease
        if lease is not None and lease.held:
            return True
        if package.package_path is None or package.platform is None or package.arch is None:
            return True
        try:
            layout = runtime_package_layout_for_platform(
                native_layout_for_public_runtime(package.platform, package.arch)
            )
        except PublicRuntimeInstallError:
            layout = None
        if layout is None:
            return True
        try:
            acquired = acquire_runtime_package_usage(
                layout=layout,
                package_root=Path(package.package_path),
                lease_token=self._lease_token,
                blender_pid=os.getpid(),
                process_token=None if data_scope is None else data_scope.process_token,
                runtime_id=self._state.runtime_id,
            )
        except UsagePackageConflictError as exc:
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = f"Nexus UI Web runtime package changed before helper start: {exc}"
            return False
        if acquired is None:
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = "Nexus UI Web runtime package is being installed; please retry."
            return False
        self._usage_lease = acquired
        return True

    def _release_usage_lease(self) -> None:
        lease = self._usage_lease
        if lease is None:
            return
        lease.release()
        self._usage_lease = None

    def reset_surfaces(self) -> WebHelperProcessInfo:
        return self._surfaces.reset_surfaces()

    def status_payload(self) -> Mapping[str, object] | None:
        current = self.describe()
        if current.status != WebHelperStatus.RUNNING or self._state.launch_config is None:
            return None
        result = self._control.status_payload(config=self._state.launch_config)
        if result.message is not None:
            self._state.message = result.message
        return result.payload

    def has_pending_surfaces(self) -> bool:
        return self._surfaces.has_pending_surfaces()

    def surface_close_exhausted(self, surface_id: str) -> bool:
        return self._surfaces.surface_close_exhausted(surface_id)

    def _helper_binary_protocol_mismatch(self, package: WebRuntimePackageInfo) -> str | None:
        if self._state.launch_config is None:
            return None
        result = self._control.status_payload(config=self._state.launch_config)
        if _status_ack_timed_out(result):
            result = self._control.status_payload(config=self._state.launch_config)
        if result.message is not None:
            self._state.message = result.message
        if result.payload is None and result.message is not None:
            return f"Nexus UI Web helper binary protocol could not be verified: {result.message}"
        mismatch = helper_binary_protocol_mismatch(result.payload, package=package)
        if mismatch is not None:
            return mismatch
        return helper_upstream_status_mismatch(result.payload)

    def send_pointer_input(self, surface_id: str, command: WebPointerInputCommand) -> WebHelperProcessInfo:
        return self._surfaces.send_pointer_input(surface_id, command)

    def send_keyboard_input(self, surface_id: str, command: WebKeyboardCommand) -> WebHelperProcessInfo:
        return self._surfaces.send_keyboard_input(surface_id, command)

    def send_ime_input(self, surface_id: str, command: WebIMECommand) -> WebHelperProcessInfo:
        return self._surfaces.send_ime_input(surface_id, command)

    def read_ime_viewport_rect(
        self,
        surface_id: str,
        *,
        source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    ) -> WebIMEViewportRect | None:
        return self._surfaces.read_ime_viewport_rect(surface_id, source_preference=source_preference)

    def request_ime_viewport_rect_probe(self, surface_id: str) -> WebHelperProcessInfo:
        return self._surfaces.request_ime_viewport_rect_probe(surface_id)

    def send_page_data(
        self, surface_id: str, *, target: PageDataTarget, messages: tuple[PageDataMessage, ...]
    ) -> PageDataWrite:
        return self._surfaces.send_page_data(surface_id, target=target, messages=messages)

    def _pump_page_data(self) -> None:
        if self._state.status == WebHelperStatus.RUNNING and not self._readback.feedback_pending():
            self._surfaces.page_delivery.pump_control(self._state, self._control)

    def _known_surface(self, surface: str) -> bool:
        return self._surfaces.has_surface(surface)

    def _consume_page_data_progress(self, surface: str, payload: bytes, epoch: int) -> bool:
        return self._surfaces.page_delivery.progress(surface, payload, epoch)

    def page_data_checkpoint(self, surface: str, target: PageDataTarget) -> int:
        return self._surfaces.page_delivery.checkpoint(surface, target)

    def page_data_status(self, surface: str, target: PageDataTarget, end: int = 0) -> PageDataStatus:
        return self._surfaces.page_delivery.status(surface, target, end)

    def mark_control_channel_failed(self, message: str) -> WebHelperProcessInfo:
        self._surfaces.mark_control_channel_failed(message)
        return self.stop()

    def translate_page(self, surface_id: str, payload: str) -> WebHelperProcessInfo:
        return self._surfaces.translate_page(surface_id, payload)

    def navigate_browser(self, surface_id: str, url: str) -> WebHelperProcessInfo:
        return self._surfaces.navigate_browser(surface_id, url)

    def back_browser(self, surface_id: str) -> WebHelperProcessInfo:
        return self._surfaces.browser_command(surface_id, HelperControlCommandKind.BROWSER_BACK)

    def forward_browser(self, surface_id: str) -> WebHelperProcessInfo:
        return self._surfaces.browser_command(surface_id, HelperControlCommandKind.BROWSER_FORWARD)

    def reload_browser(self, surface_id: str) -> WebHelperProcessInfo:
        return self._surfaces.browser_command(surface_id, HelperControlCommandKind.BROWSER_RELOAD)

    def reload_browser_ignore_cache(self, surface_id: str) -> WebHelperProcessInfo:
        return self._surfaces.browser_command(surface_id, HelperControlCommandKind.BROWSER_RELOAD_IGNORE_CACHE)

    def stop_browser(self, surface_id: str) -> WebHelperProcessInfo:
        return self._surfaces.browser_command(surface_id, HelperControlCommandKind.BROWSER_STOP)

    def read_webui_events(self, surface_id: str) -> tuple[WebUIHelperEvent, ...]:
        return self._surfaces.read_webui_events(surface_id)

    def take_frame_ready(self, surface_id: str) -> HelperFrameReady | None:
        return self._surfaces.take_frame_ready(surface_id)

    def read_cursor_intent(self, surface_id: str) -> WebCursorIntent | None:
        return self._surfaces.read_cursor_intent(surface_id)

    def has_surface(self, surface_id: str) -> bool:
        return self._surfaces.has_surface(surface_id)

    def _write_reuse_timing(
        self,
        current: WebHelperProcessInfo,
        *,
        data_scope: WebDataScope | None,
    ) -> None:
        effective_scope = effective_data_scope(self._state.runtime_id, data_scope)
        write_timing_event(
            timing_log_path_for_scope(effective_scope),
            WebTimingEvent(
                event="helper_warmup_end",
                runtime_id=self._state.runtime_id,
                helper_key=effective_scope.helper_key,
                browser_state_key=effective_scope.browser_state_key,
                detail={"pid": current.pid, "reused": True, "status": current.status.value},
            ),
        )


__all__ = ["HelperLifecycle", "HelperLifecyclePolicy"]


def _status_ack_timed_out(result: HelperStatusPayloadResult) -> bool:
    return result.payload is None and result.message == _HELPER_STATUS_ACK_TIMEOUT_MESSAGE
