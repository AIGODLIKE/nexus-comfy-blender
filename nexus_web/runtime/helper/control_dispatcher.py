"""Policy-aware helper control dispatch boundary."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from ...cef.args import HelperLaunchConfig, HelperSurfaceLaunch
from ...cef.commands import (
    HelperCommandWriteResult,
    request_helper_close_surface,
    request_helper_create_surface,
    request_helper_prepare_preload,
    request_helper_resize,
    request_helper_surface_frame_rate,
    request_helper_surface_geometry,
)
from ...cef.page_data import PageDataMessage, PageDataTarget
from ...cef.protocol import HelperControlAck, HelperControlCommandKind
from ...contracts.types import WebSurfaceScreenGeometry
from ...identity.paths import WebHelperDataPaths
from ..input.ime.commands import WebIMECommand
from ..input.keyboard import WebKeyboardCommand
from ..input.protocol import WebPointerInputCommand
from .control_ack_log import HelperControlAckLogCursor
from .control_channel import HelperAckTiming, HelperControlChannel
from .control_client import HelperControlClient
from .control_results import HelperControlResult, HelperStatusPayloadResult, helper_control_write_failed_result
from .lifecycle_policy import HelperLifecyclePolicy


@dataclass(frozen=True, slots=True)
class HelperPendingControlAck:
    """One non-blocking ACK the host may collect later."""

    sequence: int
    kind: HelperControlCommandKind
    target: str
    accepted_targets: tuple[str, ...]
    deadline_monotonic: float
    runtime_id: str
    browser_state_key: str | None
    ack_event: str
    timeout_event: str
    timeout_message: str


@dataclass(frozen=True, slots=True)
class HelperControlAckCompletion:
    """Final non-blocking ACK outcome consumed by the surface owner."""

    ok: bool
    message: str


class HelperControlAckPump:
    """Track optional helper ACKs without blocking Blender's main thread."""

    __slots__ = ("_ack_cursor", "_clock", "_completed", "_pending", "_pending_acks")

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._pending: dict[tuple[HelperControlCommandKind, str], HelperPendingControlAck] = {}
        self._completed: dict[tuple[HelperControlCommandKind, str], HelperControlAckCompletion] = {}
        self._ack_cursor = HelperControlAckLogCursor()
        self._pending_acks: list[HelperControlAck] = []

    def remember(self, ticket: HelperPendingControlAck) -> None:
        key = (ticket.kind, ticket.target)
        self._completed.pop(key, None)
        self._pending[key] = ticket

    def deadline_after(self, timeout_seconds: float) -> float:
        return self._clock() + max(0.0, timeout_seconds)

    def forget_target(self, *, kind: HelperControlCommandKind, target: str) -> None:
        self._pending.pop((kind, target), None)
        self._completed.pop((kind, target), None)
        self._pending_acks = [
            ack for ack in self._pending_acks if not (ack.kind == kind.value and ack.target == target)
        ]

    def clear(self) -> None:
        self._pending.clear()
        self._completed.clear()
        self._ack_cursor = HelperControlAckLogCursor()
        self._pending_acks.clear()

    def pump(
        self,
        channel: HelperControlChannel,
        helper_paths: WebHelperDataPaths | None,
        launch_config: HelperLaunchConfig | None,
    ) -> None:
        if helper_paths is None or not self._pending:
            return
        now = self._clock()
        new_acks, self._ack_cursor = channel.read_acks_incremental(
            helper_paths,
            cursor=self._ack_cursor,
        )
        if new_acks:
            self._pending_acks.extend(new_acks)
        for key, ticket in tuple(self._pending.items()):
            ack = self._pop_matching_ack(ticket)
            if ack is not None:
                self._pending.pop(key, None)
                _write_ack_timing(channel, helper_paths, launch_config, ticket, ack)
                self._completed[key] = HelperControlAckCompletion(
                    ok=ack.ok,
                    message=ack.message,
                )
            elif now >= ticket.deadline_monotonic:
                self._pending.pop(key, None)
                _write_timeout_timing(channel, helper_paths, launch_config, ticket)
                self._completed[key] = HelperControlAckCompletion(
                    ok=False,
                    message=ticket.timeout_message,
                )
        self._prune_pending_acks()
        if not self._pending:
            self._ack_cursor = channel.compact_acks(helper_paths, cursor=self._ack_cursor)

    def take_completion(
        self,
        *,
        kind: HelperControlCommandKind,
        target: str,
    ) -> HelperControlAckCompletion | None:
        return self._completed.pop((kind, target), None)

    def _pop_matching_ack(self, ticket: HelperPendingControlAck) -> HelperControlAck | None:
        for index, ack in enumerate(self._pending_acks):
            if (
                ack.sequence == ticket.sequence
                and ack.kind == ticket.kind.value
                and ack.target in ticket.accepted_targets
            ):
                return self._pending_acks.pop(index)
        return None

    def _prune_pending_acks(self) -> None:
        if not self._pending:
            self._pending_acks.clear()
            return
        sequences = {ticket.sequence for ticket in self._pending.values()}
        self._pending_acks = [ack for ack in self._pending_acks if ack.sequence in sequences]


class HelperControlDispatcher:
    """Dispatch helper commands through explicit hot-path and lifecycle policies."""

    __slots__ = ("_ack_pump", "_channel", "_client", "_policy")

    def __init__(
        self,
        *,
        channel: HelperControlChannel,
        client: HelperControlClient,
        policy: HelperLifecyclePolicy,
        ack_pump: HelperControlAckPump | None = None,
    ) -> None:
        self._channel = channel
        self._client = client
        self._policy = policy
        self._ack_pump = HelperControlAckPump() if ack_pump is None else ack_pump

    def request_quit(self, config: HelperLaunchConfig) -> str:
        return self._client.request_quit(config)

    def create_surface(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface: HelperSurfaceLaunch,
        browser_state_key: str,
        preload_fingerprint: str = "",
    ) -> HelperControlResult:
        sequence = self._channel.next_sequence()
        write = request_helper_create_surface(
            config,
            sequence=sequence,
            surface=surface,
            browser_state_key=browser_state_key,
            preload_fingerprint=preload_fingerprint,
        )
        return self._remember_startup(
            config,
            sequence,
            write,
            kind=HelperControlCommandKind.CREATE_SURFACE,
            target=surface.surface_id,
            timeout=self._policy.control_ack_timeout_seconds,
            browser_state_key=browser_state_key,
        )

    def prepare_preload(
        self, *, config: HelperLaunchConfig, payload: str, timeout_seconds: float
    ) -> HelperControlResult:
        sequence = self._channel.next_sequence()
        write = request_helper_prepare_preload(config, sequence=sequence, payload=payload)
        return self._remember_startup(
            config,
            sequence,
            write,
            kind=HelperControlCommandKind.PREPARE_PRELOAD,
            target="-",
            timeout=timeout_seconds,
            browser_state_key=None,
        )

    def _remember_startup(
        self,
        config: HelperLaunchConfig,
        sequence: int,
        write: HelperCommandWriteResult,
        *,
        kind: HelperControlCommandKind,
        target: str,
        timeout: float,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        if not write.ok:
            return helper_control_write_failed_result(write, sequence=sequence, kind=kind, target=target)
        self._ack_pump.remember(
            HelperPendingControlAck(
                sequence=sequence,
                kind=kind,
                target=target,
                accepted_targets=(target, "-"),
                deadline_monotonic=self._ack_pump.deadline_after(timeout),
                runtime_id=config.runtime_id,
                browser_state_key=browser_state_key,
                ack_event=f"{kind.value}_ack",
                timeout_event=f"{kind.value}_ack_timeout",
                timeout_message=f"Nexus UI Web helper {kind.value} ack timed out for {target}.",
            )
        )
        return HelperControlResult(True, write.message, sequence, kind, target)

    def take_preload_completion(self) -> HelperControlAckCompletion | None:
        return self._ack_pump.take_completion(kind=HelperControlCommandKind.PREPARE_PRELOAD, target="-")

    def take_create_completion(self, surface_id: str) -> HelperControlAckCompletion | None:
        return self._ack_pump.take_completion(kind=HelperControlCommandKind.CREATE_SURFACE, target=surface_id)

    def forget_create(self, surface_id: str) -> None:
        self._ack_pump.forget_target(kind=HelperControlCommandKind.CREATE_SURFACE, target=surface_id)
        self._ack_pump.forget_target(kind=HelperControlCommandKind.RESIZE_SURFACE, target=surface_id)
        self._ack_pump.forget_target(kind=HelperControlCommandKind.SURFACE_FRAME_RATE, target=surface_id)

    def update_starting_surface(
        self, config: HelperLaunchConfig, surface: HelperSurfaceLaunch, *, kind: HelperControlCommandKind
    ) -> HelperControlResult:
        sequence = self._channel.next_sequence()
        if kind == HelperControlCommandKind.RESIZE_SURFACE:
            write = request_helper_resize(config, sequence=sequence, surface=surface)
        else:
            write = request_helper_surface_frame_rate(
                config, sequence=sequence, surface_id=surface.surface_id, cef_target_fps=surface.cef_target_fps
            )
        return self._remember_startup(
            config,
            sequence,
            write,
            kind=kind,
            target=surface.surface_id,
            timeout=self._policy.control_ack_timeout_seconds,
            browser_state_key=None,
        )

    def take_startup_update(self, surface_id: str, kind: HelperControlCommandKind) -> HelperControlAckCompletion | None:
        return self._ack_pump.take_completion(kind=kind, target=surface_id)

    def forget_resize(self, surface_id: str) -> None:
        self._ack_pump.forget_target(kind=HelperControlCommandKind.RESIZE_SURFACE, target=surface_id)

    def resize_surface(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface: HelperSurfaceLaunch,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        return self._client.resize_surface(
            runtime_id=runtime_id,
            config=config,
            surface=surface,
            browser_state_key=browser_state_key,
        )

    def close_surface(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface_id: str,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        self._ack_pump.forget_target(kind=HelperControlCommandKind.SURFACE_GEOMETRY, target=surface_id)
        sequence = self._channel.next_sequence()
        write = request_helper_close_surface(
            config,
            sequence=sequence,
            surface_id=surface_id,
        )
        if not write.ok:
            return helper_control_write_failed_result(
                write,
                sequence=sequence,
                kind=HelperControlCommandKind.CLOSE_SURFACE,
                target=surface_id,
            )
        self._ack_pump.remember(
            HelperPendingControlAck(
                sequence=sequence,
                kind=HelperControlCommandKind.CLOSE_SURFACE,
                target=surface_id,
                accepted_targets=(surface_id,),
                deadline_monotonic=self._ack_pump.deadline_after(self._policy.control_ack_timeout_seconds),
                runtime_id=runtime_id,
                browser_state_key=browser_state_key,
                ack_event="close_surface_ack",
                timeout_event="close_surface_ack_timeout",
                timeout_message=f"Nexus UI Web helper close_surface ack timed out for {surface_id}.",
            )
        )
        return HelperControlResult(
            ok=True,
            message=write.message,
            sequence=sequence,
            kind=HelperControlCommandKind.CLOSE_SURFACE,
            target=surface_id,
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
        return self._client.update_surface_frame_rate(
            runtime_id=runtime_id,
            config=config,
            surface_id=surface_id,
            cef_target_fps=cef_target_fps,
            browser_state_key=browser_state_key,
        )

    def reset_surfaces(self, *, config: HelperLaunchConfig) -> HelperControlResult:
        self._ack_pump.clear()
        return self._client.reset_surfaces(config=config)

    def clear_pending_acks(self) -> None:
        self._ack_pump.clear()

    def update_surface_geometry(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface_id: str,
        geometry: WebSurfaceScreenGeometry,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        return self._send_latest_surface_geometry(
            runtime_id=runtime_id,
            config=config,
            surface_id=surface_id,
            geometry=geometry,
            browser_state_key=browser_state_key,
        )

    def status_payload(self, *, config: HelperLaunchConfig) -> HelperStatusPayloadResult:
        return self._client.status_payload(config=config)

    def send_pointer_input(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        command: WebPointerInputCommand,
    ) -> HelperControlResult:
        return self._client.send_pointer_input(config=config, surface_id=surface_id, command=command)

    def send_keyboard_input(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        command: WebKeyboardCommand,
    ) -> HelperControlResult:
        return self._client.send_keyboard_input(config=config, surface_id=surface_id, command=command)

    def send_ime_input(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        command: WebIMECommand,
    ) -> HelperControlResult:
        return self._client.send_ime_input(config=config, surface_id=surface_id, command=command)

    def request_ime_viewport_rect_probe(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        script: str,
    ) -> HelperControlResult:
        return self._client.request_ime_viewport_rect_probe(config=config, surface_id=surface_id, script=script)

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
        return self._client.send_page_data(
            config=config,
            surface_id=surface_id,
            target=target,
            creation_sequence=creation_sequence,
            messages=messages,
            delivery_end=delivery_end,
            deadline_ms=deadline_ms,
        )

    def translate_page(self, *, config: HelperLaunchConfig, surface_id: str, payload: str) -> HelperControlResult:
        return self._client.translate_page(config=config, surface_id=surface_id, payload=payload)

    def navigate_browser(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        url: str,
    ) -> HelperControlResult:
        return self._client.navigate_browser(config=config, surface_id=surface_id, url=url)

    def browser_command(
        self,
        *,
        config: HelperLaunchConfig,
        surface_id: str,
        kind: HelperControlCommandKind,
    ) -> HelperControlResult:
        return self._client.browser_command(config=config, surface_id=surface_id, kind=kind)

    def pump_acks(
        self,
        *,
        helper_paths: WebHelperDataPaths | None,
        launch_config: HelperLaunchConfig | None,
    ) -> None:
        self._ack_pump.pump(self._channel, helper_paths, launch_config)

    def take_close_completion(self, surface_id: str) -> HelperControlAckCompletion | None:
        return self._ack_pump.take_completion(
            kind=HelperControlCommandKind.CLOSE_SURFACE,
            target=surface_id,
        )

    def _send_latest_surface_geometry(
        self,
        *,
        runtime_id: str,
        config: HelperLaunchConfig,
        surface_id: str,
        geometry: WebSurfaceScreenGeometry,
        browser_state_key: str | None,
    ) -> HelperControlResult:
        sequence = self._channel.next_sequence()
        sequenced_geometry = replace(geometry, geometry_sequence=sequence)
        write = request_helper_surface_geometry(
            config,
            sequence=sequence,
            surface_id=surface_id,
            geometry=sequenced_geometry,
        )
        if not write.ok:
            return helper_control_write_failed_result(
                write,
                sequence=sequence,
                kind=HelperControlCommandKind.SURFACE_GEOMETRY,
                target=surface_id,
            )
        self._ack_pump.remember(
            HelperPendingControlAck(
                sequence=sequence,
                kind=HelperControlCommandKind.SURFACE_GEOMETRY,
                target=surface_id,
                accepted_targets=(surface_id,),
                deadline_monotonic=self._ack_pump.deadline_after(self._policy.control_ack_timeout_seconds),
                runtime_id=runtime_id,
                browser_state_key=browser_state_key,
                ack_event="surface_geometry_ack",
                timeout_event="surface_geometry_ack_timeout",
                timeout_message=f"Nexus UI Web helper surface_geometry ack timed out for {surface_id}.",
            )
        )
        return HelperControlResult(
            ok=True,
            message=write.message,
            sequence=sequence,
            kind=HelperControlCommandKind.SURFACE_GEOMETRY,
            target=surface_id,
        )


def _write_ack_timing(
    channel: HelperControlChannel,
    helper_paths: WebHelperDataPaths,
    launch_config: HelperLaunchConfig | None,
    ticket: HelperPendingControlAck,
    ack: HelperControlAck,
) -> None:
    channel.write_ack_timing(
        helper_paths=helper_paths,
        launch_config=launch_config,
        timing=HelperAckTiming(
            runtime_id=ticket.runtime_id,
            event=ticket.ack_event,
            surface_id=ticket.target,
            browser_state_key=ticket.browser_state_key,
            sequence=ticket.sequence,
            detail={"code": ack.code, "message": ack.message, "target": ack.target},
        ),
    )


def _write_timeout_timing(
    channel: HelperControlChannel,
    helper_paths: WebHelperDataPaths,
    launch_config: HelperLaunchConfig | None,
    ticket: HelperPendingControlAck,
) -> None:
    channel.write_ack_timing(
        helper_paths=helper_paths,
        launch_config=launch_config,
        timing=HelperAckTiming(
            runtime_id=ticket.runtime_id,
            event=ticket.timeout_event,
            surface_id=ticket.target,
            browser_state_key=ticket.browser_state_key,
            sequence=ticket.sequence,
            detail={"message": ticket.timeout_message},
        ),
    )


__all__ = [
    "HelperControlAckPump",
    "HelperControlAckCompletion",
    "HelperControlDispatcher",
    "HelperPendingControlAck",
]
