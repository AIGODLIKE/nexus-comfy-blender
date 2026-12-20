"""Neutral contracts for one native visible-surface channel."""

from __future__ import annotations

from dataclasses import dataclass

NEXUS_WEB_FRAME_TRANSPORT_NONE = 0
NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC = 1
NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY = 3


@dataclass(frozen=True, slots=True)
class WebSlotStartResult:
    """Result from creating the native receive endpoint for one slot.

    An unsuccessful result must not retain native resources in the target slot.
    """

    ok: bool
    status: int
    message: str


@dataclass(frozen=True, slots=True)
class WebFrameChannelConfig:
    """Host/helper/native identity for one visible frame channel."""

    transport: int
    channel_id: str
    auth_token: str
    runtime_id: str
    helper_key: str
    session_id: str
    slot_index: int
    broker_service: str = ""
    frame_file: str = ""

    @classmethod
    def macos_xpc(
        cls,
        *,
        channel_id: str,
        auth_token: str,
        broker_service: str,
        runtime_id: str,
        helper_key: str,
        session_id: str,
        slot_index: int,
    ) -> WebFrameChannelConfig:
        """Build the macOS broker-backed frame channel config."""

        return cls(
            transport=NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC,
            channel_id=channel_id,
            auth_token=auth_token,
            broker_service=broker_service,
            runtime_id=runtime_id,
            helper_key=helper_key,
            session_id=session_id,
            slot_index=slot_index,
        )

    @classmethod
    def windows_shared_memory(
        cls,
        *,
        channel_id: str,
        runtime_id: str,
        helper_key: str,
        session_id: str,
        slot_index: int,
        auth_token: str,
    ) -> WebFrameChannelConfig:
        """Build the Windows shared-memory frame descriptor channel config."""

        return cls(
            transport=NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY,
            channel_id=channel_id,
            auth_token=auth_token,
            runtime_id=runtime_id,
            helper_key=helper_key,
            session_id=session_id,
            slot_index=slot_index,
        )


__all__ = [
    "NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC",
    "NEXUS_WEB_FRAME_TRANSPORT_NONE",
    "NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY",
    "WebFrameChannelConfig",
    "WebSlotStartResult",
]
