"""Runtime calls for importing and drawing external Web frames."""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from pathlib import Path

from ..contracts.errors import ignore_exception
from ..contracts.native_surface import WebFrameChannelConfig, WebSlotStartResult
from ..contracts.session import WebFrameDrawResult
from .abi import (
    NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
    NativeTeardownStatus,
    NexusWebBridgeFrameResult,
    NexusWebBridgeSlotStartConfig,
)
from .bridge_load_types import NativeBridgeLibrary
from .loader import load_native_bridge_library, resolve_native_bridge_candidate


def _decode_c_message(raw: object) -> str:
    if isinstance(raw, bytes):
        return raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
    return ""


def _optional_utf8(value: str) -> bytes | None:
    return value.encode("utf-8") if value else None


class NativeSurfaceBridge:
    """Thin Python owner for Route A slot operations."""

    def __init__(self, library: NativeBridgeLibrary) -> None:
        self.request_cleanup_draw: Callable[[Callable[[], None]], Callable[[], None]] | None = None
        self._remove_cleanup_draw: Callable[[], None] | None = None
        self._library = library.library
        self.symbol_pdb_guid = library.symbol_pdb_guid
        self.symbol_pdb_age = library.symbol_pdb_age
        self.symbol_target_set = library.symbol_target_set
        self.symbol_required_set_hash = library.symbol_required_set_hash

    @classmethod
    def load(cls, bundle_root: Path) -> NativeSurfaceBridge:
        """Load the native bridge once for visible Web operations."""

        candidate = resolve_native_bridge_candidate(bundle_root)
        return cls(load_native_bridge_library(candidate))

    def start_slot(self, *, slot_id: int, frame_channel: WebFrameChannelConfig) -> WebSlotStartResult:
        """Create the native receive endpoint for one Route A slot."""

        start_config = NexusWebBridgeSlotStartConfig(
            ctypes.sizeof(NexusWebBridgeSlotStartConfig),
            frame_channel.transport,
            frame_channel.channel_id.encode("utf-8"),
            _optional_utf8(frame_channel.auth_token),
            _optional_utf8(frame_channel.broker_service),
            _optional_utf8(frame_channel.frame_file),
            frame_channel.runtime_id.encode("utf-8"),
            frame_channel.helper_key.encode("utf-8"),
            frame_channel.session_id.encode("utf-8"),
            frame_channel.slot_index,
            0,
        )
        message = ctypes.create_string_buffer(NEXUS_WEB_BRIDGE_MESSAGE_SIZE)
        raw_status = self._library.nexus_web_bridge_slot_start(
            ctypes.c_uint32(slot_id),
            ctypes.byref(start_config),
            message,
            ctypes.c_uint32(len(message)),
        )
        status = int(raw_status)
        return WebSlotStartResult(
            ok=status == 0,
            status=status,
            message=_decode_c_message(message.raw),
        )

    def draw_slot(
        self,
        *,
        slot_id: int,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> WebFrameDrawResult:
        """Pump pending helper frames and draw the latest texture."""

        result = NexusWebBridgeFrameResult()
        raw_status = self._library.nexus_web_bridge_slot_draw(
            ctypes.c_uint32(slot_id),
            ctypes.c_int32(x),
            ctypes.c_int32(y),
            ctypes.c_int32(width),
            ctypes.c_int32(height),
            ctypes.byref(result),
        )
        status = int(raw_status)
        return WebFrameDrawResult(
            ok=status == 0 and int(result.draw_status) == 0,
            status=status,
            receive_status=int(result.receive_status),
            import_status=int(result.import_status),
            draw_status=int(result.draw_status),
            native_surface_id=int(result.native_surface_id),
            surface_width=int(result.surface_width),
            surface_height=int(result.surface_height),
            texture_ptr=int(result.texture_ptr),
            metal_texture_ptr=int(result.metal_texture_ptr),
            viewport=(
                int(result.viewport[0]),
                int(result.viewport[1]),
                int(result.viewport[2]),
                int(result.viewport[3]),
            ),
            message=_decode_c_message(bytes(result.message)),
            bytes_per_row=int(result.bytes_per_row),
            pixel_format=int(result.pixel_format),
            fresh_frame=bool(result.fresh_frame),
            frame_sequence=int(result.frame_sequence),
            paint_count=int(result.paint_count),
            queue_depth_at_start=int(result.queue_depth_at_start),
            received_frame_count=int(result.received_frame_count),
            old_scissor=(
                int(result.old_scissor[0]),
                int(result.old_scissor[1]),
                int(result.old_scissor[2]),
                int(result.old_scissor[3]),
            ),
            draw_rect=(
                int(result.draw_rect[0]),
                int(result.draw_rect[1]),
                int(result.draw_rect[2]),
                int(result.draw_rect[3]),
            ),
            texture_size=(
                int(result.texture_size[0]),
                int(result.texture_size[1]),
            ),
        )

    def stop_slot(self, *, slot_id: int) -> NativeTeardownStatus:
        """Release the native Route A slot endpoint and current texture."""

        raw_status = self._library.nexus_web_bridge_slot_stop(ctypes.c_uint32(slot_id))
        return NativeTeardownStatus(int(raw_status))

    def shutdown(self) -> NativeTeardownStatus:
        """Release every native Route A endpoint owned by the bridge."""

        status = NativeTeardownStatus(int(self._library.nexus_web_bridge_shutdown()))
        if status is NativeTeardownStatus.PENDING:
            if self.request_cleanup_draw is not None and self._remove_cleanup_draw is None:
                drain = getattr(self._library, "nexus_web_bridge_windows_gl_shutdown_draw", None)
                if drain is not None:
                    drain.argtypes = []
                    drain.restype = None
                    try:
                        self._remove_cleanup_draw = self.request_cleanup_draw(drain)
                    except (ReferenceError, RuntimeError, TypeError) as exc:
                        self.request_cleanup_draw = None
                        ignore_exception(
                            "WebBridge",
                            exc,
                            "viewport unavailable during native teardown",
                            throttle_key="WebBridge:shutdown_draw",
                        )
        elif self._remove_cleanup_draw is not None:
            self._remove_cleanup_draw()
            self._remove_cleanup_draw = None
        return status


__all__ = [
    "NativeSurfaceBridge",
]
