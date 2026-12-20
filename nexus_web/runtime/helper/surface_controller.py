"""Helper surface bindings and pending-close reconciliation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from ...cef.args import HelperLaunchConfig, HelperSurfaceLaunch
from ...cef.page_data import PageDataMessage, PageDataTarget, PageDataWrite
from ...cef.protocol import HelperControlCommandKind
from ...contracts.availability import TERMINAL_HELPER_STATUSES, WebHelperProcessInfo, WebHelperStatus
from ...contracts.types import WebSurfaceScreenGeometry
from ...identity.build_validation import BuildIdentityError
from ...identity.preload import PreloadResourceError
from ..input.cursor import WebCursorIntent
from ..input.ime.commands import WebIMECommand, WebIMEViewportRect, WebIMEViewportRectSource
from ..input.ime.probe import WEB_IME_CARET_PROBE_SCRIPT
from ..input.keyboard import WebKeyboardCommand
from ..input.protocol import WebPointerInputCommand
from ..webui.helper_event import WebUIHelperEvent
from .control_client import HelperControlResult
from .control_dispatcher import HelperControlAckCompletion, HelperControlDispatcher
from .control_results import HelperControlBackpressure
from .event_readback import HelperEventReadback
from .frame_ready import HelperFrameReady
from .lifecycle_policy import HelperLifecyclePolicy
from .page_delivery import PageDataOutbox
from .preload import HelperPreloadPreparation
from .state import HelperProcessState, SurfaceBinding

_Describe = Callable[[], WebHelperProcessInfo]
_SurfaceCommand = Callable[[HelperLaunchConfig, str], HelperControlResult]
_CONTROL_CHANNEL_UNAVAILABLE = "Nexus UI Web helper control channel is unavailable."


class HelperSurfaceController:
    """Own active and pending-close surface cleanup responsibilities."""

    __slots__ = ("_bindings", "_control", "_delivery", "_describe", "_policy", "_preload", "_readback", "_state")

    def __init__(
        self,
        *,
        state: HelperProcessState,
        control: HelperControlDispatcher,
        readback: HelperEventReadback,
        describe: _Describe,
        policy: HelperLifecyclePolicy | None = None,
    ) -> None:
        self._state = state
        self._control = control
        self._readback = readback
        self._describe = describe
        self._policy = HelperLifecyclePolicy() if policy is None else policy
        self._bindings: dict[str, SurfaceBinding] = {}
        self._preload = HelperPreloadPreparation(control)
        self._delivery = PageDataOutbox()

    def add_surface(self, *, surface: HelperSurfaceLaunch, browser_state_key: str) -> WebHelperProcessInfo:
        current = self._describe()
        if current.status != WebHelperStatus.RUNNING:
            return current
        existing = self._bindings.get(surface.surface_id)
        existing_result = self._existing_surface_add_result(
            existing=existing,
            surface=surface,
            browser_state_key=browser_state_key,
            current=current,
        )
        if existing_result is not None:
            return existing_result
        if self._can_resize_running_surface(surface):
            return self.resize_surface(surface.surface_id, surface)
        config = self._state.launch_config
        if config is None:
            return self._control_channel_unavailable()
        try:
            # Local sources already carry their resolved virtual-localhost URL here.
            fingerprint = self._preload.begin(config) if surface.resource_root_path else ""
        except (BuildIdentityError, PreloadResourceError) as exc:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, str(exc))
        self._bindings[surface.surface_id] = SurfaceBinding(
            launch=surface,
            browser_state_key=browser_state_key,
            state="creating",
            process_pid=current.pid,
            preload_fingerprint=fingerprint,
        )
        if not self._readback.activate_surface(surface.surface_id, self._state.upstream_channel):
            return self._state.info()
        if self._state.status == WebHelperStatus.STOPPING:
            return self._state.info()
        self._state.message = "Nexus UI Web surface is waiting for resource preparation and creation."
        return self._state.info()

    def advance_creates(self) -> None:
        config = self._state.launch_config
        if config is None or self._state.status != WebHelperStatus.RUNNING:
            return
        self._preload.advance()
        for binding in tuple(self._bindings.values()):
            if binding.state == "creating":
                self._advance_create(config, binding)
            if binding.state == "create_failed":
                self._delivery.forget(binding.launch.surface_id)

    def _advance_create(self, config: HelperLaunchConfig, binding: SurfaceBinding) -> None:
        if binding.create_sent:
            self._complete_create(config, binding)
            return
        if binding.preload_fingerprint:
            ready = self._preload.result
            if ready is None:
                return
            if not ready.ok:
                binding.state = "create_failed"
                binding.create_error = ready.message
                return
        sent = self._control.create_surface(
            runtime_id=self._state.runtime_id,
            config=config,
            surface=binding.launch,
            browser_state_key=binding.browser_state_key,
            preload_fingerprint=binding.preload_fingerprint,
        )
        binding.create_sent = sent.ok
        binding.create_sequence = sent.sequence
        binding.sent_launch = binding.launch
        if not sent.ok:
            binding.state = "create_failed"
            binding.create_error = sent.message

    def _complete_create(self, config: HelperLaunchConfig, binding: SurfaceBinding) -> None:
        surface_id = binding.launch.surface_id
        result = (
            self._advance_initial_updates(config, binding)
            if binding.create_confirmed
            else self._control.take_create_completion(surface_id)
        )
        if result is None:
            return
        if result.ok and not binding.create_confirmed:
            binding.create_confirmed = True
            result = self._advance_initial_updates(config, binding)
            if result is None:
                return
        binding.state = "active" if result.ok else "create_failed"
        binding.create_error = "" if result.ok else result.message
        if result.ok and binding.launch.screen_geometry is not None:
            geometry = self.update_surface_geometry(surface_id, binding.launch.screen_geometry)
            if geometry.status != WebHelperStatus.RUNNING:
                binding.state = "create_failed"
                binding.create_error = geometry.message

    def _advance_initial_updates(
        self, config: HelperLaunchConfig, binding: SurfaceBinding
    ) -> HelperControlAckCompletion | None:
        if binding.pending_update is not None:
            result = self._control.take_startup_update(binding.launch.surface_id, binding.pending_update)
            if result is None or not result.ok:
                return result
            binding.pending_update = None
        previous, current = binding.sent_launch, binding.launch
        if previous is None:
            return HelperControlAckCompletion(False, "Missing surface creation request.")
        if (previous.width, previous.height, previous.scale_factor) != (
            current.width,
            current.height,
            current.scale_factor,
        ):
            kind = HelperControlCommandKind.RESIZE_SURFACE
            binding.sent_launch = replace(
                previous, width=current.width, height=current.height, scale_factor=current.scale_factor
            )
        elif previous.cef_target_fps != current.cef_target_fps:
            kind = HelperControlCommandKind.SURFACE_FRAME_RATE
            binding.sent_launch = replace(previous, cef_target_fps=current.cef_target_fps)
        else:
            return HelperControlAckCompletion(True, "Surface created.")
        sent = self._control.update_starting_surface(config, current, kind=kind)
        binding.pending_update = kind
        return None if sent.ok else HelperControlAckCompletion(False, sent.message)

    def surface_creation_result(self, surface_id: str) -> HelperControlAckCompletion | None:
        binding = self._bindings.get(surface_id)
        if binding is None or binding.state in {"creating", "close_pending"}:
            return None
        return HelperControlAckCompletion(binding.state == "active", binding.create_error or "Surface created.")

    def resize_surface(self, surface_id: str, surface: HelperSurfaceLaunch) -> WebHelperProcessInfo:
        if surface.surface_id != surface_id:
            message = "Nexus UI Web helper resize target does not match the surface payload."
            self._state.message = message
            return self._state.info_with_status(WebHelperStatus.START_FAILED, message)
        current = self._describe()
        if current.status != WebHelperStatus.RUNNING:
            return current
        pending = self._bindings.get(surface_id)
        if pending is not None and pending.state == "creating":
            pending.launch = replace(
                pending.launch,
                width=surface.width,
                height=surface.height,
                scale_factor=surface.scale_factor,
                screen_geometry=surface.screen_geometry or pending.launch.screen_geometry,
            )
            return current
        binding = self._active_binding(surface_id)
        if binding is None:
            return self._missing_surface_result()
        return self._resize_running_surface(surface, binding=binding)

    def request_visible_resize(self, surface: HelperSurfaceLaunch) -> WebHelperProcessInfo:
        current = self._describe()
        if current.status != WebHelperStatus.RUNNING:
            return current
        if self._active_binding(surface.surface_id) is None:
            return self._missing_surface_result()
        config = self._state.launch_config
        if config is None:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, _CONTROL_CHANNEL_UNAVAILABLE)
        result = self._control.update_starting_surface(config, surface, kind=HelperControlCommandKind.RESIZE_SURFACE)
        if not result.ok:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, result.message)
        return current

    def take_visible_resize(self, surface: HelperSurfaceLaunch) -> HelperControlAckCompletion | None:
        result = self._control.take_startup_update(surface.surface_id, HelperControlCommandKind.RESIZE_SURFACE)
        binding = self._active_binding(surface.surface_id)
        if result is not None and result.ok and binding is not None:
            binding.launch = replace(
                binding.launch, width=surface.width, height=surface.height, scale_factor=surface.scale_factor
            )
        return result

    def forget_visible_resize(self, surface_id: str) -> None:
        self._control.forget_resize(surface_id)

    def remove_surface(self, surface_id: str) -> WebHelperProcessInfo:
        current = self._describe()
        binding = self._bindings.get(surface_id)
        if binding is None:
            return current
        self._delivery.forget(surface_id)
        self._control.forget_create(surface_id)
        if binding.state in {"creating", "create_failed"} and not binding.create_sent:
            self._forget_surface(surface_id)
            return current
        if self._binding_process_is_gone(binding, current):
            self._forget_surface(surface_id)
            return current
        if current.status != WebHelperStatus.RUNNING:
            binding.state = "close_pending"
            return current
        return self._request_close(binding)

    def update_surface_geometry(
        self,
        surface_id: str,
        geometry: WebSurfaceScreenGeometry,
    ) -> WebHelperProcessInfo:
        current = self._describe()
        if current.status != WebHelperStatus.RUNNING:
            return current
        pending = self._bindings.get(surface_id)
        if pending is not None and pending.state == "creating":
            pending.launch = replace(pending.launch, screen_geometry=geometry)
            return current
        binding = self._active_binding(surface_id)
        if binding is None:
            return self._missing_surface_result()
        config = self._state.launch_config
        if config is None:
            return self._control_channel_unavailable()
        result = self._control.update_surface_geometry(
            runtime_id=self._state.runtime_id,
            config=config,
            surface_id=surface_id,
            geometry=geometry,
            browser_state_key=binding.browser_state_key,
        )
        self._state.message = result.message
        if result.failure_code == "write_failed":
            self._state.status = WebHelperStatus.START_FAILED
            return self._state.info()
        if not result.ok:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, result.message)
        binding.launch = replace(binding.launch, screen_geometry=geometry)
        return self._state.info()

    def update_surface_frame_rate(self, surface_id: str, cef_target_fps: int) -> WebHelperProcessInfo:
        current = self._describe()
        if current.status != WebHelperStatus.RUNNING:
            return current
        pending = self._bindings.get(surface_id)
        if pending is not None and pending.state == "creating":
            pending.launch = replace(pending.launch, cef_target_fps=cef_target_fps)
            return current
        binding = self._active_binding(surface_id)
        if binding is None:
            return self._missing_surface_result()
        if binding.launch.cef_target_fps == cef_target_fps:
            return current
        config = self._state.launch_config
        if config is None:
            return self._control_channel_unavailable()
        result = self._control.update_surface_frame_rate(
            runtime_id=self._state.runtime_id,
            config=config,
            surface_id=surface_id,
            cef_target_fps=cef_target_fps,
            browser_state_key=binding.browser_state_key,
        )
        self._state.message = result.message
        if result.failure_code == "write_failed":
            self._state.status = WebHelperStatus.START_FAILED
            return self._state.info()
        if not result.ok:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, result.message)
        binding.launch = replace(binding.launch, cef_target_fps=cef_target_fps)
        return self._state.info()

    def reset_surfaces(self) -> WebHelperProcessInfo:
        """Clear bindings only after reset success or a proven process exit."""

        current = self._describe()
        if current.status != WebHelperStatus.RUNNING:
            if current.pid is None and current.status in TERMINAL_HELPER_STATUSES:
                self.clear_bindings()
            return current
        config = self._state.launch_config
        if config is None:
            return self._control_channel_unavailable()
        result = self._control.reset_surfaces(config=config)
        self._state.message = result.message
        if result.failure_code == "write_failed":
            self._state.status = WebHelperStatus.START_FAILED
            return self._state.info()
        if not result.ok:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, result.message)
        # Reset keeps the process/ring alive; retain transport ownership.
        for surface_id in tuple(self._bindings):
            self._forget_surface(surface_id)
        self._preload.clear()
        return self._state.info()

    def send_pointer_input(self, surface_id: str, command: WebPointerInputCommand) -> WebHelperProcessInfo:
        return self._request_surface_control(
            surface_id,
            lambda config, target: self._control.send_pointer_input(
                config=config,
                surface_id=target,
                command=command,
            ),
        )

    def send_keyboard_input(self, surface_id: str, command: WebKeyboardCommand) -> WebHelperProcessInfo:
        return self._request_surface_control(
            surface_id,
            lambda config, target: self._control.send_keyboard_input(
                config=config,
                surface_id=target,
                command=command,
            ),
        )

    def send_ime_input(self, surface_id: str, command: WebIMECommand) -> WebHelperProcessInfo:
        return self._request_surface_control(
            surface_id,
            lambda config, target: self._control.send_ime_input(
                config=config,
                surface_id=target,
                command=command,
            ),
        )

    def request_ime_viewport_rect_probe(self, surface_id: str) -> WebHelperProcessInfo:
        return self._request_surface_control(
            surface_id,
            lambda config, target: self._control.request_ime_viewport_rect_probe(
                config=config,
                surface_id=target,
                script=WEB_IME_CARET_PROBE_SCRIPT,
            ),
        )

    def surface_creation_sequence(self, surface_id: str) -> int | None:
        binding = self._bindings.get(surface_id)
        return binding.create_sequence if binding is not None else None

    def send_page_data(
        self, surface_id: str, *, target: PageDataTarget, messages: tuple[PageDataMessage, ...]
    ) -> PageDataWrite:
        config = self._state.launch_config
        binding = self._active_binding(surface_id)
        if self._state.status != WebHelperStatus.RUNNING or config is None or binding is None:
            return "write_failed"
        if target.helper_epoch != config.upstream_epoch or binding.create_sequence <= 0:
            return "stale"
        return self._delivery.enqueue(surface_id, target, binding.create_sequence, messages)

    @property
    def page_delivery(self) -> PageDataOutbox:
        return self._delivery

    def mark_control_channel_failed(self, message: str) -> WebHelperProcessInfo:
        self._state.status = WebHelperStatus.START_FAILED
        self._state.message = message
        return self._state.info()

    def translate_page(self, surface_id: str, payload: str) -> WebHelperProcessInfo:
        return self._request_surface_control(
            surface_id,
            lambda config, target: self._control.translate_page(config=config, surface_id=target, payload=payload),
            require_success=True,
        )

    def navigate_browser(self, surface_id: str, url: str) -> WebHelperProcessInfo:
        return self._request_surface_control(
            surface_id,
            lambda config, target: self._control.navigate_browser(config=config, surface_id=target, url=url),
        )

    def browser_command(self, surface_id: str, kind: HelperControlCommandKind) -> WebHelperProcessInfo:
        return self._request_surface_control(
            surface_id,
            lambda config, target: self._control.browser_command(config=config, surface_id=target, kind=kind),
            require_success=kind == HelperControlCommandKind.BROWSER_RELOAD_IGNORE_CACHE,
        )

    def read_ime_viewport_rect(
        self,
        surface_id: str,
        *,
        source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    ) -> WebIMEViewportRect | None:
        upstream_channel = self._state.upstream_channel
        if upstream_channel is None:
            return None
        return self._readback.read_ime_viewport_rect(upstream_channel, surface_id, source_preference=source_preference)

    def read_cursor_intent(self, surface_id: str) -> WebCursorIntent | None:
        upstream_channel = self._state.upstream_channel
        if upstream_channel is None:
            return None
        return self._readback.read_cursor_intent(upstream_channel, surface_id)

    def read_webui_events(self, surface_id: str) -> tuple[WebUIHelperEvent, ...]:
        upstream_channel = self._state.upstream_channel
        if upstream_channel is None:
            return ()
        return self._readback.read_webui_events(upstream_channel, surface_id)

    def take_frame_ready(self, surface_id: str) -> HelperFrameReady | None:
        return self._readback.take_frame_ready(self._state.upstream_channel, surface_id)

    def has_surface(self, surface_id: str) -> bool:
        return surface_id in self._bindings

    def has_pending_surfaces(self) -> bool:
        return any(binding.state == "close_pending" for binding in self._bindings.values())

    def reap_close_completions(self) -> None:
        """Consume OnBeforeClose ACKs without waiting in the caller's close stack."""

        for surface_id in self.pending_surface_ids():
            binding = self._bindings.get(surface_id)
            if binding is None:
                continue
            if binding.close_retry_due:
                if binding.close_retry_count >= self._policy.max_surface_close_retries:
                    binding.close_exhausted = True
                    continue
                binding.close_retry_count += 1
                binding.close_retry_due = False
                self._request_close(binding)
                continue
            completion = self._control.take_close_completion(surface_id)
            if completion is None:
                continue
            if completion.ok or completion.message == "surface not found":
                self._forget_surface(surface_id)
                continue
            if binding.close_retry_count >= self._policy.max_surface_close_retries:
                binding.close_exhausted = True
                continue
            binding.close_retry_count += 1
            self._request_close(binding)

    def surface_close_exhausted(self, surface_id: str) -> bool:
        binding = self._bindings.get(surface_id)
        return binding is not None and binding.state == "close_pending" and binding.close_exhausted

    def pending_surface_ids(self) -> tuple[str, ...]:
        return tuple(surface_id for surface_id, binding in self._bindings.items() if binding.state == "close_pending")

    def clear_bindings(self) -> None:
        self._bindings.clear()
        self._preload.clear()
        self._readback.reset()
        self._delivery.reset()

    def _resize_running_surface(
        self,
        surface: HelperSurfaceLaunch,
        *,
        binding: SurfaceBinding,
    ) -> WebHelperProcessInfo:
        config = self._state.launch_config
        if config is None:
            return self._control_channel_unavailable()
        result = self._control.resize_surface(
            runtime_id=self._state.runtime_id,
            config=config,
            surface=surface,
            browser_state_key=binding.browser_state_key,
        )
        self._state.message = result.message
        if result.failure_code == "write_failed":
            self._state.status = WebHelperStatus.START_FAILED
            return self._state.info()
        if not result.ok:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, result.message)
        binding.launch = surface
        if surface.screen_geometry is not None:
            return self.update_surface_geometry(surface.surface_id, surface.screen_geometry)
        return self._state.info()

    def _request_close(self, binding: SurfaceBinding) -> WebHelperProcessInfo:
        config = self._state.launch_config
        if config is None:
            binding.state = "close_pending"
            return self._control_channel_unavailable_without_state_change()
        surface_id = binding.launch.surface_id
        result = self._control.close_surface(
            runtime_id=self._state.runtime_id,
            config=config,
            surface_id=surface_id,
            browser_state_key=binding.browser_state_key,
        )
        self._state.message = result.message
        binding.state = "close_pending"
        if result.failure_code == "write_failed":
            binding.close_retry_due = True
        return self._state.info()

    def _can_resize_running_surface(self, surface: HelperSurfaceLaunch) -> bool:
        binding = self._active_binding(surface.surface_id)
        if binding is None:
            return False
        current = binding.launch
        return (
            current.url == surface.url
            and current.frame_channel == surface.frame_channel
            and current.transparent == surface.transparent
            and current.cef_target_fps == surface.cef_target_fps
        )

    def _existing_surface_add_result(
        self,
        *,
        existing: SurfaceBinding | None,
        surface: HelperSurfaceLaunch,
        browser_state_key: str,
        current: WebHelperProcessInfo,
    ) -> WebHelperProcessInfo | None:
        if existing is None:
            return None
        if existing.state == "close_pending":
            message = "Nexus UI Web helper surface is still pending close confirmation."
            self._state.message = message
            return self._state.info_with_status(WebHelperStatus.START_FAILED, message)
        if existing.browser_state_key != browser_state_key:
            message = "Nexus UI Web helper browser_state_key cannot change for a running surface."
            self._state.message = message
            return self._state.info_with_status(WebHelperStatus.START_FAILED, message)
        if (
            existing.launch.url != surface.url
            or existing.launch.resource_root_path != surface.resource_root_path
            or existing.launch.transparent != surface.transparent
        ):
            return self._state.info_with_status(
                WebHelperStatus.START_FAILED, "Surface source and policy cannot change."
            )
        if existing.state == "create_failed":
            return self._state.info_with_status(WebHelperStatus.START_FAILED, existing.create_error)
        if existing.state == "creating":
            return current
        return current if existing.launch == surface else None

    def _request_surface_control(
        self,
        surface_id: str,
        request: _SurfaceCommand,
        *,
        require_success: bool = False,
    ) -> WebHelperProcessInfo:
        current = self._describe()
        if current.status != WebHelperStatus.RUNNING:
            return current
        config = self._state.launch_config
        if config is None:
            return self._control_channel_unavailable()
        if self._active_binding(surface_id) is None:
            self._state.status = WebHelperStatus.START_FAILED
            self._state.message = "Nexus UI Web helper has no active surface target."
            return self._state.info()
        result = request(config, surface_id)
        self._state.message = result.message
        if result.failure_code == "would_block":
            raise HelperControlBackpressure(result.message)
        if result.failure_code == "write_failed":
            self._state.status = WebHelperStatus.START_FAILED
        elif require_success and not result.ok:
            return self._state.info_with_status(WebHelperStatus.START_FAILED, result.message)
        return self._state.info()

    def _active_binding(self, surface_id: str) -> SurfaceBinding | None:
        binding = self._bindings.get(surface_id)
        if binding is None or binding.state != "active":
            return None
        return binding

    def _missing_surface_result(self) -> WebHelperProcessInfo:
        self._state.message = "Nexus UI Web helper has no active surface target."
        return self._state.info_with_status(WebHelperStatus.START_FAILED, self._state.message)

    def _control_channel_unavailable(self) -> WebHelperProcessInfo:
        self._state.status = WebHelperStatus.START_FAILED
        self._state.message = _CONTROL_CHANNEL_UNAVAILABLE
        return self._state.info()

    def _control_channel_unavailable_without_state_change(self) -> WebHelperProcessInfo:
        self._state.message = _CONTROL_CHANNEL_UNAVAILABLE
        return self._state.info()

    def _binding_process_is_gone(self, binding: SurfaceBinding, current: WebHelperProcessInfo) -> bool:
        if binding.process_pid is not None and current.pid is not None and binding.process_pid != current.pid:
            return True
        return current.pid is None and current.status in TERMINAL_HELPER_STATUSES

    def _forget_surface(self, surface_id: str) -> None:
        self._bindings.pop(surface_id, None)
        self._readback.forget_surface(surface_id)
        self._delivery.forget(surface_id)


__all__ = ["HelperSurfaceController"]
