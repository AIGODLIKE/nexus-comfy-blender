"""Frame transport channel construction for visible Web sessions."""

from __future__ import annotations

from ....cef.args import HelperFrameChannel, HelperSurfaceLaunch
from ....cef.secret_keys import derive_surface_frame_key_hex, host_frame_master_key
from ....contracts.native_surface import (
    NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC,
    NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY,
    WebFrameChannelConfig,
)
from ....contracts.platform import is_windows
from ....contracts.session import WebSessionInfo
from ....identity.runtime import MACOS_FRAME_BROKER_SERVICE_NAME
from ....native.bridge_contract import (
    WINDOWS_FRAME_SLOT_FALLBACK,
    WINDOWS_SHARED_FRAME_CHANNEL_PREFIX,
)
from ...geometry import WebSessionGeometry
from ...source.resource_resolver import resource_root_path_for_session


def _macos_frame_channel_id(*, runtime_id: str, session_id: str, slot_id: int) -> str:
    suffix = runtime_id.removeprefix("web_runtime_").replace("_", ".")
    # Keep the identity compact because it is copied through XPC and diagnostics.
    session_suffix = session_id.removeprefix("ses_")[:12]
    return f"runtime.{suffix}.{session_suffix}.slot{slot_id}"


def _frame_channel_config(
    *,
    runtime_id: str,
    process_token: str | None,
    helper_key: str,
    session_id: str,
    slot_id: int,
    surface_id: str,
    epoch: str,
) -> WebFrameChannelConfig:
    if not is_windows():
        # auth_token below is a routing/identity label, NOT an authenticator: it
        # is process_token (a non-secret process_<pid>_<uuid4> string that also
        # travels in plaintext) and must never be mistaken for a key. The macOS
        # broker enforces the actual trust boundary by combining same-euid,
        # host-pid/channel binding for register_slot, and code-signing identity
        # checks for resolver peers.
        return WebFrameChannelConfig.macos_xpc(
            channel_id=_macos_frame_channel_id(runtime_id=runtime_id, session_id=session_id, slot_id=slot_id),
            auth_token=process_token or runtime_id,
            broker_service=MACOS_FRAME_BROKER_SERVICE_NAME,
            runtime_id=runtime_id,
            helper_key=helper_key,
            session_id=session_id,
            slot_index=slot_id,
        )
    raw = f"{session_id}_slot{slot_id}"
    suffix = "".join(char if char.isalnum() else "_" for char in raw).strip("_") or WINDOWS_FRAME_SLOT_FALLBACK
    # The per-slot-session epoch (fresh on create/rebuild, stable across a plain
    # resize) is folded into the frame key so a frame authenticated for an
    # earlier slot session no longer verifies. The epoch is non-secret and
    # travels to the helper inside the frame channel id; the helper derives the
    # same key from the master + surface id + epoch, and both helper/native
    # derive their shared-memory object names from the channel id's slot suffix.
    # The derived key reaches only the native slot in process memory -- never the
    # command line or a control command.
    frame_key_hex = derive_surface_frame_key_hex(host_frame_master_key(), surface_id, epoch)
    return WebFrameChannelConfig.windows_shared_memory(
        channel_id=f"{WINDOWS_SHARED_FRAME_CHANNEL_PREFIX}{suffix}:{epoch}",
        runtime_id=runtime_id,
        helper_key=helper_key,
        session_id=session_id,
        slot_index=slot_id,
        auth_token=frame_key_hex,
    )


def _helper_frame_channel(frame_channel: WebFrameChannelConfig) -> HelperFrameChannel:
    if frame_channel.transport == NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC:
        transport = "macos_xpc"
    elif frame_channel.transport == NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY:
        transport = "windows_shared_memory"
    else:
        transport = "none"
    # On Windows the frame_channel auth_token is the per-surface frame key, which
    # must reach only the native slot in process memory. The helper derives its
    # own copy from the master key it receives over the secret channel, so the
    # helper channel carries no token -- never put the key on the command line or
    # in a control command. macOS still passes its broker token through.
    helper_auth_token = (
        "" if frame_channel.transport == NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY else frame_channel.auth_token
    )
    # On Windows the helper self-generates the frame descriptor channel from the
    # channel id's slot suffix, so it is handed no host path to trust. macOS
    # keeps its broker-backed values.
    helper_frame_file = (
        "" if frame_channel.transport == NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY else frame_channel.frame_file
    )
    return HelperFrameChannel(
        transport=transport,
        channel_id=frame_channel.channel_id,
        auth_token=helper_auth_token,
        broker_service=frame_channel.broker_service,
        frame_file=helper_frame_file,
    )


def _surface_launch(session: WebSessionInfo, *, frame_channel: WebFrameChannelConfig) -> HelperSurfaceLaunch:
    return HelperSurfaceLaunch(
        surface_id=session.surface_id,
        url=session.source.value,
        frame_channel=_helper_frame_channel(frame_channel),
        width=session.css_viewport_size.width,
        height=session.css_viewport_size.height,
        scale_factor=session.scale_factor,
        cef_target_fps=session.cef_target_fps,
        transparent=session.interaction.transparent,
        resource_root_path=resource_root_path_for_session(session),
    )


def _geometry_requires_new_frame(
    *,
    session: WebSessionInfo,
    geometry: WebSessionGeometry,
) -> bool:
    return (
        session.css_viewport_size.width != geometry.css_viewport_size.width
        or session.css_viewport_size.height != geometry.css_viewport_size.height
        or session.pixel_size.width != geometry.pixel_size.width
        or session.pixel_size.height != geometry.pixel_size.height
        # 0.001 tolerance: float equality on scale_factor is unreliable across
        # Blender DPI recomputation paths; sub-millipercent drift doesn't warrant a resize.
        or abs(session.scale_factor - geometry.scale_factor) >= 0.001
    )


__all__ = [
    "_frame_channel_config",
    "_geometry_requires_new_frame",
    "_helper_frame_channel",
    "_surface_launch",
]
