"""Typed helper control command layer."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from json import JSONDecodeError
from typing import cast

from ...cef.args import HelperLaunchConfig, HelperSurfaceLaunch
from ...cef.commands import (
    HelperCommandWriteResult,
    request_helper_browser_command,
    request_helper_browser_navigate,
    request_helper_close_surface,
    request_helper_ime_input,
    request_helper_javascript,
    request_helper_keyboard_input,
    request_helper_page_data,
    request_helper_pointer_input,
    request_helper_quit,
    request_helper_reset_surfaces,
    request_helper_resize,
    request_helper_status,
    request_helper_surface_frame_rate,
    request_helper_translation,
)
from ...cef.page_data import PageDataMessage, PageDataTarget
from ...cef.protocol import HelperControlAck, HelperControlCommandKind, HelperPointerCommand, global_target
from ...contracts.json import is_object_mapping
from ...identity.paths import WebHelperDataPaths
from ..input.ime.commands import WebIMECommand
from ..input.keyboard import WebKeyboardCommand
from ..input.protocol import WebPointerInputCommand
from .control_channel import HelperAckTiming, HelperControlChannel
from .control_results import HelperControlResult, HelperStatusPayloadResult, helper_control_write_failed_result
from .lifecycle_policy import HelperLifecyclePolicy

_ControlCommandRequest = Callable[[HelperLaunchConfig, int], HelperCommandWriteResult]


@dataclass(frozen=True, slots=True)
class _AckTimingSpec:
    event: str
    timeout_event: str
    surface_id: str
    browser_state_key: str | None

    def record(
        self,
        *,
        runtime_id: str,
        event: str,
        sequence: int,
        detail: Mapping[str, str | int | float | bool | None],
    ) -> HelperAckTiming:
        return HelperAckTiming(
            runtime_id=runtime_id,
            event=event,
            surface_id=self.surface_id,
            browser_state_key=self.browser_state_key,
            sequence=sequence,
            detail=detail,
        )


@dataclass(frozen=True, slots=True)
class _AckedControlSpec:
    kind: HelperControlCommandKind
    target: str
    accepted_targets: tuple[str, ...]
    request: _ControlCommandRequest
    timeout_message: str
    failure_message_prefix: str | None
    require_ack: bool = False
    timeout_seconds: float | None = None
    timing: _AckTimingSpec | None = None


class HelperControlClient:
    """Translate low-level command writes and ACKs into typed helper results."""

    __slots__ = ("_channel", "_policy")

    def __init__(self, *, channel: HelperControlChannel, policy: HelperLifecyclePolicy) -> None:
        self._channel = channel
        self._policy = policy

    def request_quit(self, config: HelperLaunchConfig) -> str:
        result = request_helper_quit(config, sequence=self._channel.next_sequence())
        return result.message

    def resize_surface(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface: HelperSurfaceLaunch,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        return self._send_acked_control(
            config=config,
            runtime_id=runtime_id,
            spec=_AckedControlSpec(
                kind=HelperControlCommandKind.RESIZE_SURFACE,
                target=surface.surface_id,
                accepted_targets=(surface.surface_id,),
                request=lambda item, sequence: request_helper_resize(item, sequence=sequence, surface=surface),
                timeout_message=f"Nexus UI Web helper resize ack timed out for {surface.surface_id}.",
                failure_message_prefix="Nexus UI Web helper resize failed",
                timing=_AckTimingSpec(
                    event="resize_surface_ack",
                    timeout_event="resize_surface_ack_timeout",
                    surface_id=surface.surface_id,
                    browser_state_key=browser_state_key,
                ),
            ),
        )

    def update_surface_frame_rate(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface_id: str,
        cef_target_fps: int,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        return self._send_acked_control(
            config=config,
            runtime_id=runtime_id,
            spec=_AckedControlSpec(
                kind=HelperControlCommandKind.SURFACE_FRAME_RATE,
                target=surface_id,
                accepted_targets=(surface_id,),
                request=lambda item, sequence: request_helper_surface_frame_rate(
                    item,
                    sequence=sequence,
                    surface_id=surface_id,
                    cef_target_fps=cef_target_fps,
                ),
                timeout_message=f"Nexus UI Web helper surface_frame_rate ack timed out for {surface_id}.",
                failure_message_prefix="Nexus UI Web helper surface_frame_rate failed",
                timing=_AckTimingSpec(
                    event="surface_frame_rate_ack",
                    timeout_event="surface_frame_rate_ack_timeout",
                    surface_id=surface_id,
                    browser_state_key=browser_state_key,
                ),
            ),
        )

    def close_surface(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface_id: str,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        return self._send_acked_control(
            config=config,
            runtime_id=runtime_id,
            spec=_AckedControlSpec(
                kind=HelperControlCommandKind.CLOSE_SURFACE,
                target=surface_id,
                accepted_targets=(surface_id,),
                request=lambda item, sequence: request_helper_close_surface(
                    item,
                    sequence=sequence,
                    surface_id=surface_id,
                ),
                timeout_message=f"Nexus UI Web helper close_surface ack timed out for {surface_id}.",
                failure_message_prefix=None,
                timing=_AckTimingSpec(
                    event="close_surface_ack",
                    timeout_event="close_surface_ack_timeout",
                    surface_id=surface_id,
                    browser_state_key=browser_state_key,
                ),
                require_ack=True,
            ),
        )

    def reset_surfaces(self, *, config: HelperLaunchConfig) -> HelperControlResult:
        return self._send_acked_control(
            config=config,
            runtime_id=config.runtime_id,
            spec=_AckedControlSpec(
                kind=HelperControlCommandKind.RESET_SURFACES,
                target=global_target(),
                accepted_targets=(global_target(),),
                request=lambda item, sequence: request_helper_reset_surfaces(item, sequence=sequence),
                timeout_message="Nexus UI Web helper reset_surfaces ack timed out.",
                failure_message_prefix="Nexus UI Web helper reset_surfaces failed",
                require_ack=True,
                timeout_seconds=self._policy.reset_ack_timeout_seconds,
            ),
        )

    def status_payload(self, *, config: HelperLaunchConfig) -> HelperStatusPayloadResult:
        sequence = self._channel.next_sequence()
        write = request_helper_status(config, sequence=sequence)
        if not write.ok:
            return HelperStatusPayloadResult(payload=None, message=write.message)
        ack = self._channel.wait_for_ack(
            helper_paths=config.helper_paths,
            launch_config=config,
            sequence=sequence,
            kind=HelperControlCommandKind.STATUS,
            accepted_targets=(global_target(),),
            require_ack=True,
        )
        if ack is None:
            return HelperStatusPayloadResult(
                payload=None,
                message="Nexus UI Web helper status ack timed out.",
            )
        if not ack.ok:
            return HelperStatusPayloadResult(payload=None, message=ack.message)
        try:
            raw_payload: object = json.loads(ack.message)
        except JSONDecodeError:
            return HelperStatusPayloadResult(payload=None, message=ack.message)
        if not is_object_mapping(raw_payload):
            return HelperStatusPayloadResult(payload=None, message=ack.message)
        return HelperStatusPayloadResult(payload=cast(Mapping[str, object], raw_payload), message=ack.message)

    def send_pointer_input(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        command: WebPointerInputCommand,
    ) -> HelperControlResult:
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=HelperControlCommandKind(command.helper_kind),
            request=lambda item, sequence: request_helper_pointer_input(
                item,
                HelperPointerCommand(
                    sequence=sequence,
                    surface_id=surface_id,
                    kind=command.helper_kind,
                    x=command.helper_x,
                    y=command.helper_y,
                    delta_x=command.delta_x,
                    delta_y=command.delta_y,
                    button=command.button,
                    buttons=command.buttons,
                    modifiers=command.modifiers,
                    click_count=command.click_count,
                ),
                transient_backpressure=(
                    command.helper_kind == HelperControlCommandKind.POINTER_MOVE.value and not command.delivery_barrier
                ),
            ),
        )

    def send_keyboard_input(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        command: WebKeyboardCommand,
    ) -> HelperControlResult:
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=HelperControlCommandKind(command.helper_kind),
            request=lambda item, sequence: request_helper_keyboard_input(
                item,
                sequence=sequence,
                surface_id=surface_id,
                kind=command.helper_kind,
                payload=command.helper_payload,
                modifiers=command.modifiers,
            ),
        )

    def send_ime_input(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        command: WebIMECommand,
    ) -> HelperControlResult:
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=HelperControlCommandKind(command.helper_kind),
            request=lambda item, sequence: request_helper_ime_input(
                item,
                sequence=sequence,
                surface_id=surface_id,
                kind=command.helper_kind,
                payload=command.helper_payload,
                selection_from=command.selection_from,
                selection_to=command.selection_to,
            ),
        )

    def request_ime_viewport_rect_probe(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        script: str,
    ) -> HelperControlResult:
        return self.send_javascript(config=config, surface_id=surface_id, script=script)

    def send_page_data(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        target: PageDataTarget,
        creation_sequence: int,
        messages: tuple[PageDataMessage, ...],
        delivery_end: int,
        deadline_ms: int,
    ) -> HelperControlResult:
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=HelperControlCommandKind.PAGE_DATA,
            request=lambda item, sequence: request_helper_page_data(
                item,
                sequence=sequence,
                surface_id=surface_id,
                target=target,
                creation_sequence=creation_sequence,
                messages=messages,
                delivery_end=delivery_end,
                deadline_ms=deadline_ms,
            ),
        )

    def send_javascript(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        script: str,
    ) -> HelperControlResult:
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=HelperControlCommandKind.JAVASCRIPT_BASE64,
            request=lambda item, sequence: request_helper_javascript(
                item,
                sequence=sequence,
                surface_id=surface_id,
                script=script,
            ),
        )

    def translate_page(self, *, config: HelperLaunchConfig, surface_id: str, payload: str) -> HelperControlResult:
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=HelperControlCommandKind.PAGE_TRANSLATION,
            request=lambda item, sequence: request_helper_translation(
                item, sequence=sequence, surface_id=surface_id, payload=payload
            ),
        )

    def navigate_browser(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        url: str,
    ) -> HelperControlResult:
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=HelperControlCommandKind.BROWSER_NAVIGATE,
            request=lambda item, sequence: request_helper_browser_navigate(
                item,
                sequence=sequence,
                surface_id=surface_id,
                url=url,
            ),
        )

    def browser_command(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        kind: HelperControlCommandKind,
    ) -> HelperControlResult:
        if kind == HelperControlCommandKind.BROWSER_RELOAD_IGNORE_CACHE:
            return self._send_acked_control(
                config=config,
                runtime_id=config.runtime_id,
                spec=_AckedControlSpec(
                    kind=kind,
                    target=surface_id,
                    accepted_targets=(surface_id,),
                    request=lambda item, sequence: request_helper_browser_command(
                        item,
                        sequence=sequence,
                        surface_id=surface_id,
                        kind=kind,
                    ),
                    timeout_message=f"Nexus UI Web helper {kind.value} ack timed out for {surface_id}.",
                    failure_message_prefix=f"Nexus UI Web helper {kind.value} failed",
                    require_ack=True,
                ),
            )
        return self.send_surface_command(
            config=config,
            surface_id=surface_id,
            kind=kind,
            request=lambda item, sequence: request_helper_browser_command(
                item,
                sequence=sequence,
                surface_id=surface_id,
                kind=kind,
            ),
        )

    def send_surface_command(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        kind: HelperControlCommandKind,
        request: _ControlCommandRequest,
    ) -> HelperControlResult:
        sequence = self._channel.next_sequence()
        write = request(config, sequence)
        if not write.ok:
            return helper_control_write_failed_result(write, sequence=sequence, kind=kind, target=surface_id)
        return HelperControlResult(
            ok=True,
            message=write.message,
            sequence=sequence,
            kind=kind,
            target=surface_id,
        )

    def _send_acked_control(
        self, *, config: HelperLaunchConfig, runtime_id: str, spec: _AckedControlSpec
    ) -> HelperControlResult:
        sequence = self._channel.next_sequence()
        write = spec.request(config, sequence)
        if not write.ok:
            return helper_control_write_failed_result(write, sequence=sequence, kind=spec.kind, target=spec.target)
        ack = self._channel.wait_for_ack(
            helper_paths=config.helper_paths,
            launch_config=config,
            sequence=sequence,
            kind=spec.kind,
            accepted_targets=spec.accepted_targets,
            require_ack=spec.require_ack,
            timeout_seconds=spec.timeout_seconds,
        )
        if ack is None:
            return self._missing_ack_result(config, runtime_id, spec, write, sequence)
        self._record_received_ack_timing(config, runtime_id, spec, ack, sequence)
        return self._received_ack_result(spec, ack, sequence)

    def _missing_ack_result(
        self,
        config: HelperLaunchConfig,
        runtime_id: str,
        spec: _AckedControlSpec,
        write: HelperCommandWriteResult,
        sequence: int,
    ) -> HelperControlResult:
        if spec.timing is not None:
            self._write_ack_timing(
                config=config,
                timing=spec.timing.record(
                    runtime_id=runtime_id,
                    event=spec.timing.timeout_event,
                    sequence=sequence,
                    detail={"message": spec.timeout_message},
                ),
            )
        return HelperControlResult(
            ok=False,
            message=spec.timeout_message,
            sequence=sequence,
            kind=spec.kind,
            target=spec.target,
            failure_code="ack_timeout",
        )

    def _record_received_ack_timing(
        self,
        config: HelperLaunchConfig,
        runtime_id: str,
        spec: _AckedControlSpec,
        ack: HelperControlAck,
        sequence: int,
    ) -> None:
        if spec.timing is None:
            return
        self._write_ack_timing(
            config=config,
            timing=spec.timing.record(
                runtime_id=runtime_id,
                event=spec.timing.event,
                sequence=sequence,
                detail={"code": ack.code, "message": ack.message, "target": ack.target},
            ),
        )

    def _received_ack_result(
        self,
        spec: _AckedControlSpec,
        ack: HelperControlAck,
        sequence: int,
    ) -> HelperControlResult:
        if not ack.ok:
            message = (
                ack.message if spec.failure_message_prefix is None else f"{spec.failure_message_prefix}: {ack.message}"
            )
            return HelperControlResult(
                ok=False,
                message=message,
                sequence=sequence,
                kind=spec.kind,
                target=spec.target,
                failure_code="ack_failed",
            )
        return HelperControlResult(
            ok=True,
            message=ack.message,
            sequence=sequence,
            kind=spec.kind,
            target=ack.target,
        )

    def read_acks(
        self,
        helper_paths: WebHelperDataPaths,
        *,
        after_sequence: int = 0,
        surface_id: str | None = None,
        kind: str | None = None,
    ) -> tuple[HelperControlAck, ...]:
        return self._channel.read_acks(
            helper_paths,
            after_sequence=after_sequence,
            surface_id=surface_id,
            kind=kind,
        )

    def _write_ack_timing(
        self,
        *,
        config: HelperLaunchConfig,
        timing: HelperAckTiming,
    ) -> None:
        self._channel.write_ack_timing(
            helper_paths=config.helper_paths,
            launch_config=config,
            timing=timing,
        )


__all__ = ["HelperControlClient", "HelperControlResult", "HelperStatusPayloadResult"]
