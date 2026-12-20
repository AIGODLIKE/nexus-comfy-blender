"""Helper control channel sequence and acknowledgement coordination."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from ...cef.args import HelperLaunchConfig
from ...cef.protocol import HelperControlAck, HelperControlCommandKind
from ...contracts.thread_affinity import assert_main_thread
from ...identity.paths import WebHelperDataPaths
from ..timing import WebTimingEvent, write_timing_event
from .control_ack_log import (
    HelperControlAckLogCursor,
    compact_helper_control_ack_log,
    read_helper_control_acks,
    read_helper_control_acks_incremental,
)

_AckTimingDetail = Mapping[str, str | int | float | bool | None]


@dataclass(frozen=True, slots=True)
class HelperAckTiming:
    """Context for one helper acknowledgement timing record."""

    runtime_id: str
    event: str
    surface_id: str
    browser_state_key: str | None
    sequence: int
    detail: _AckTimingDetail


class _ControlAckPolicy(Protocol):
    @property
    def control_ack_timeout_seconds(self) -> float: ...


class HelperControlChannel:
    """Own helper control command sequence and acknowledgement helpers."""

    __slots__ = ("_policy", "_sequence")

    def __init__(self, *, policy: _ControlAckPolicy) -> None:
        self._policy = policy
        self._sequence = 0

    def next_sequence(self) -> int:
        assert_main_thread("HelperControlChannel", "next_sequence")
        self._sequence += 1
        return self._sequence

    def wait_for_ack(
        self,
        *,
        helper_paths: WebHelperDataPaths | None,
        launch_config: HelperLaunchConfig | None,
        sequence: int,
        kind: HelperControlCommandKind,
        accepted_targets: tuple[str, ...],
        require_ack: bool = False,
        timeout_seconds: float | None = None,
    ) -> HelperControlAck | None:
        if helper_paths is None:
            return None
        if kind == HelperControlCommandKind.CLOSE_SURFACE:
            require_ack = True
        # Fast path: synthesize an ok ack when this command needs no ack handshake.
        # requires_control_ack only gates whether the *host* blocks on an ack
        # (Windows); macOS helpers also write ack lines. Keying this on the ack
        # file's presence made the first create_surface skip the wait while later
        # ones polled -- decide purely on the required-ack capability instead.
        if not require_ack and not self.requires_ack(launch_config):
            return HelperControlAck(
                sequence=sequence,
                target=accepted_targets[0],
                kind=kind.value,
                code="ok",
                message=_control_ack_fallback_message(kind),
            )
        timeout = max(
            0.0,
            self._policy.control_ack_timeout_seconds if timeout_seconds is None else timeout_seconds,
        )
        deadline = time.monotonic() + timeout
        ack_path = helper_paths.control_ack_log_path
        while True:
            acks = read_helper_control_acks(
                ack_path,
                after_sequence=sequence - 1,
                kind=kind.value,
            )
            for ack in acks:
                if ack.sequence == sequence and ack.target in accepted_targets:
                    return ack
            if time.monotonic() >= deadline:
                return None
            # 10ms poll interval: tight enough to keep ack latency low
            # (typical round-trip is < 50ms), cheap enough to leave the GIL free.
            time.sleep(0.01)

    def requires_ack(self, launch_config: HelperLaunchConfig | None) -> bool:
        return launch_config is not None and launch_config.requires_control_ack

    def write_ack_timing(
        self,
        *,
        helper_paths: WebHelperDataPaths | None,
        launch_config: HelperLaunchConfig | None,
        timing: HelperAckTiming,
    ) -> None:
        if helper_paths is None:
            return
        effective_browser_state = timing.browser_state_key or "runtime/default"
        detail_with_sequence = {**timing.detail, "sequence": timing.sequence}
        write_timing_event(
            helper_paths.timing_log_path,
            WebTimingEvent(
                event=timing.event,
                runtime_id=timing.runtime_id,
                helper_key=launch_config.helper_key if launch_config is not None else "shared",
                session_id=timing.surface_id,
                browser_state_key=effective_browser_state,
                detail=detail_with_sequence,
            ),
        )

    def read_acks(
        self,
        helper_paths: WebHelperDataPaths,
        *,
        after_sequence: int = 0,
        surface_id: str | None = None,
        kind: str | None = None,
    ) -> tuple[HelperControlAck, ...]:
        return read_helper_control_acks(
            helper_paths.control_ack_log_path,
            after_sequence=after_sequence,
            target=surface_id,
            kind=kind,
        )

    def read_acks_incremental(
        self,
        helper_paths: WebHelperDataPaths,
        *,
        cursor: HelperControlAckLogCursor,
    ) -> tuple[tuple[HelperControlAck, ...], HelperControlAckLogCursor]:
        return read_helper_control_acks_incremental(
            helper_paths.control_ack_log_path,
            cursor=cursor,
        )

    def compact_acks(
        self,
        helper_paths: WebHelperDataPaths,
        *,
        cursor: HelperControlAckLogCursor,
    ) -> HelperControlAckLogCursor:
        return compact_helper_control_ack_log(
            helper_paths.control_ack_log_path,
            cursor=cursor,
        )


def _control_ack_fallback_message(kind: HelperControlCommandKind) -> str:
    if kind == HelperControlCommandKind.CREATE_SURFACE:
        return "Nexus UI Web helper create_surface requested."
    if kind == HelperControlCommandKind.RESIZE_SURFACE:
        return "Nexus UI Web helper resize requested."
    if kind == HelperControlCommandKind.STATUS:
        return "Nexus UI Web helper status requested."
    if kind == HelperControlCommandKind.RESET_SURFACES:
        return "Nexus UI Web helper reset_surfaces requested."
    return f"Nexus UI Web helper {kind.value} requested."


__all__ = ["HelperAckTiming", "HelperControlChannel"]
