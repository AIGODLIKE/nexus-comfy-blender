"""Control command senders for the local CEF helper."""

from __future__ import annotations

import errno
from collections.abc import Callable
from dataclasses import dataclass

from ..contracts.codec import encode_base64_text
from ..contracts.types import WebSurfaceScreenGeometry
from .args import HelperLaunchConfig, HelperSurfaceLaunch
from .control import write_helper_control_line
from .page_data import PageDataMessage, PageDataTarget, format_page_data_command
from .protocol import (
    HelperControlCommandKind,
    HelperPointerCommand,
    format_browser_command,
    format_browser_navigate_command,
    format_close_surface_command,
    format_create_surface_command,
    format_ime_command,
    format_javascript_command,
    format_keyboard_command,
    format_page_translation_command,
    format_pointer_command,
    format_quit_command,
    format_reset_surfaces_command,
    format_resize_surface_command,
    format_status_command,
    format_surface_frame_rate_command,
    format_surface_geometry_command,
)
from .secret_keys import sign_control_line

_WINDOWS_PRIVATE_FRAME_TRANSPORTS = frozenset({"windows_shared_memory"})


@dataclass(frozen=True, slots=True)
class HelperCommandWriteResult:
    """Structured result for one helper control-line write."""

    ok: bool
    message: str
    failure_code: str | None = None
    error: str | None = None


def _write_helper_command(
    config: HelperLaunchConfig,
    line_factory: Callable[[], str],
    *,
    success_message: str,
    failure_prefix: str,
    transient_backpressure: bool | None = None,
) -> HelperCommandWriteResult:
    try:
        line = line_factory()
        # Sign every control command with the per-launch control key when one is
        # present (Windows). The helper recomputes the mac and rejects forged or
        # edited lines. When no key was delivered (probe/diagnostic or non-Windows
        # helpers) the line is sent unsigned, matching the helper's expectation.
        if config.control_key:
            base = line.removesuffix("\n")
            line = sign_control_line(config.control_key, base) + "\n"
        if transient_backpressure is None and config.control_event_handle is None:
            write_helper_control_line(config.helper_paths, line)
        elif config.control_event_handle is None:
            write_helper_control_line(config.helper_paths, line, coalescible=transient_backpressure)
        elif transient_backpressure is None:
            write_helper_control_line(
                config.helper_paths,
                line,
                wakeup_event_handle=config.control_event_handle,
            )
        else:
            write_helper_control_line(
                config.helper_paths,
                line,
                coalescible=transient_backpressure,
                wakeup_event_handle=config.control_event_handle,
            )
    except (OSError, ValueError) as exc:
        error = str(exc)
        failure_code = "write_failed"
        if bool(transient_backpressure) and isinstance(exc, OSError) and exc.errno in {errno.EAGAIN, errno.EWOULDBLOCK}:
            failure_code = "would_block"
        return HelperCommandWriteResult(
            ok=False,
            message=f"{failure_prefix}: {error}",
            failure_code=failure_code,
            error=error,
        )
    return HelperCommandWriteResult(ok=True, message=success_message)


def request_helper_create_surface(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface: HelperSurfaceLaunch,
    browser_state_key: str,
    preload_fingerprint: str = "",
) -> HelperCommandWriteResult:
    """Ask a running helper to create one visible surface."""

    is_windows_private = surface.frame_channel.transport in _WINDOWS_PRIVATE_FRAME_TRANSPORTS
    frame_auth_token = "" if is_windows_private else surface.frame_channel.auth_token
    frame_file = "" if is_windows_private else surface.frame_channel.frame_file

    return _write_helper_command(
        config,
        lambda: format_create_surface_command(
            sequence=sequence,
            surface=surface,
            frame_auth_token=frame_auth_token,
            frame_file=frame_file,
            browser_state_key=browser_state_key,
            preload_fingerprint=preload_fingerprint,
        ),
        success_message="Nexus UI Web helper create_surface requested.",
        failure_prefix="Nexus UI Web helper create_surface request failed",
    )


def request_helper_prepare_preload(
    config: HelperLaunchConfig, *, sequence: int, payload: str
) -> HelperCommandWriteResult:
    return _write_helper_command(
        config,
        lambda: f"v2 {sequence} - prepare_preload {payload}\n",
        success_message="Framework preload preparation requested.",
        failure_prefix="Framework preload preparation failed",
    )


def request_helper_ack_page_fault(
    config: HelperLaunchConfig, *, sequence: int, epoch: int, surface_id: str, document_id: str, fault_sequence: int
) -> HelperCommandWriteResult:
    return _write_helper_command(
        config,
        lambda: (
            f"v2 {sequence} {surface_id} ack_page_fault {epoch} {fault_sequence} {encode_base64_text(document_id)}\n"
        ),
        success_message="Page fault consumption acknowledged.",
        failure_prefix="Page fault acknowledgement failed",
        transient_backpressure=True,
    )


def request_helper_upstream_consumed(
    config: HelperLaunchConfig, *, sequence: int, epoch: int, receipts: tuple[tuple[int, int], ...]
) -> HelperCommandWriteResult:
    if not 0 < epoch <= 0xFFFFFFFFFFFFFFFF or not 0 < len(receipts) <= 16:
        raise ValueError("Invalid upstream receipt batch.")
    if any(not 0 < item <= 0xFFFFFFFFFFFFFFFF or status not in {0, 1, 2, 3} for item, status in receipts):
        raise ValueError("Invalid upstream receipt.")
    fields = " ".join(f"{item} {status}" for item, status in receipts)
    return _write_helper_command(
        config,
        lambda: f"v2 {sequence} - upstream_consumed {epoch} {len(receipts)} {fields}\n",
        success_message="Upstream consumption submitted.",
        failure_prefix="Upstream consumption failed",
        transient_backpressure=True,
    )


def request_helper_quit(config: HelperLaunchConfig, *, sequence: int) -> HelperCommandWriteResult:
    """Ask the helper to close through its local control channel."""

    return _write_helper_command(
        config,
        lambda: format_quit_command(sequence=sequence),
        success_message="Nexus UI Web helper quit requested.",
        failure_prefix="Nexus UI Web helper quit request failed",
    )


def request_helper_status(config: HelperLaunchConfig, *, sequence: int) -> HelperCommandWriteResult:
    """Ask the helper to publish process-level status."""

    return _write_helper_command(
        config,
        lambda: format_status_command(sequence=sequence),
        success_message="Nexus UI Web helper status requested.",
        failure_prefix="Nexus UI Web helper status request failed",
    )


def request_helper_reset_surfaces(config: HelperLaunchConfig, *, sequence: int) -> HelperCommandWriteResult:
    """Ask the helper to close all browser surfaces without quitting."""

    return _write_helper_command(
        config,
        lambda: format_reset_surfaces_command(sequence=sequence),
        success_message="Nexus UI Web helper reset_surfaces requested.",
        failure_prefix="Nexus UI Web helper reset_surfaces request failed",
    )


def request_helper_resize(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface: HelperSurfaceLaunch,
) -> HelperCommandWriteResult:
    """Ask a running helper to resize the active visible surface."""

    return _write_helper_command(
        config,
        lambda: format_resize_surface_command(
            sequence=sequence,
            surface_id=surface.surface_id,
            width=surface.width,
            height=surface.height,
            scale_factor=surface.scale_factor,
        ),
        success_message="Nexus UI Web helper resize requested.",
        failure_prefix="Nexus UI Web helper resize request failed",
    )


def request_helper_surface_geometry(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    geometry: WebSurfaceScreenGeometry,
) -> HelperCommandWriteResult:
    """Ask a running helper to update OSR screen geometry for one surface."""

    return _write_helper_command(
        config,
        lambda: format_surface_geometry_command(
            sequence=sequence,
            surface_id=surface_id,
            geometry_sequence=geometry.geometry_sequence,
            screen_left_px=geometry.screen_left_px,
            screen_top_px=geometry.screen_top_px,
            screen_right_px=geometry.screen_right_px,
            screen_bottom_px=geometry.screen_bottom_px,
            view_width_dip=geometry.view_width_dip,
            view_height_dip=geometry.view_height_dip,
            scale_factor=geometry.scale_factor,
        ),
        success_message="Nexus UI Web helper surface_geometry requested.",
        failure_prefix="Nexus UI Web helper surface_geometry request failed",
    )


def request_helper_surface_frame_rate(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    cef_target_fps: int,
) -> HelperCommandWriteResult:
    """Ask a running helper to update one surface's OSR frame-rate target."""

    return _write_helper_command(
        config,
        lambda: format_surface_frame_rate_command(
            sequence=sequence,
            surface_id=surface_id,
            cef_target_fps=cef_target_fps,
        ),
        success_message="Nexus UI Web helper surface_frame_rate requested.",
        failure_prefix="Nexus UI Web helper surface_frame_rate request failed",
    )


def request_helper_close_surface(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
) -> HelperCommandWriteResult:
    """Ask a running helper to close one visible surface."""

    return _write_helper_command(
        config,
        lambda: format_close_surface_command(sequence=sequence, surface_id=surface_id),
        success_message="Nexus UI Web helper close_surface requested.",
        failure_prefix="Nexus UI Web helper close_surface request failed",
    )


def request_helper_browser_navigate(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    url: str,
) -> HelperCommandWriteResult:
    """Ask a running helper to navigate one browser surface."""

    return _write_helper_command(
        config,
        lambda: format_browser_navigate_command(sequence=sequence, surface_id=surface_id, url=url),
        success_message="Nexus UI Web helper browser_navigate requested.",
        failure_prefix="Nexus UI Web helper browser_navigate request failed",
    )


def request_helper_translation(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    payload: str,
) -> HelperCommandWriteResult:
    return _write_helper_command(
        config,
        lambda: format_page_translation_command(sequence=sequence, surface_id=surface_id, payload=payload),
        success_message="Page translation command sent.",
        failure_prefix="Page translation send failed",
        transient_backpressure=True,
    )


def request_helper_browser_command(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    kind: HelperControlCommandKind,
) -> HelperCommandWriteResult:
    """Ask a running helper to apply one browser-history/load command."""

    return _write_helper_command(
        config,
        lambda: format_browser_command(sequence=sequence, surface_id=surface_id, kind=kind),
        success_message=f"Nexus UI Web helper {kind.value} requested.",
        failure_prefix=f"Nexus UI Web helper {kind.value} request failed",
    )


def request_helper_pointer_input(
    config: HelperLaunchConfig,
    command: HelperPointerCommand,
    *,
    transient_backpressure: bool | None = None,
) -> HelperCommandWriteResult:
    """Forward one pointer input command to the running helper."""

    return _write_helper_command(
        config,
        lambda: format_pointer_command(command),
        success_message="Nexus UI Web helper input requested.",
        failure_prefix="Nexus UI Web helper input request failed",
        transient_backpressure=(
            command.kind == HelperControlCommandKind.POINTER_MOVE.value
            if transient_backpressure is None
            else transient_backpressure
        ),
    )


def request_helper_keyboard_input(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    kind: str,
    payload: str,
    modifiers: int = 0,
) -> HelperCommandWriteResult:
    """Forward one keyboard input command to the running helper."""

    return _write_helper_command(
        config,
        lambda: format_keyboard_command(
            sequence=sequence,
            surface_id=surface_id,
            kind=kind,
            payload=payload,
            modifiers=modifiers,
        ),
        success_message="Nexus UI Web helper keyboard input requested.",
        failure_prefix="Nexus UI Web helper keyboard input request failed",
    )


def request_helper_page_data(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    target: PageDataTarget,
    creation_sequence: int,
    messages: tuple[PageDataMessage, ...],
    delivery_end: int,
    deadline_ms: int,
) -> HelperCommandWriteResult:
    return _write_helper_command(
        config,
        lambda: format_page_data_command(
            sequence=sequence,
            surface_id=surface_id,
            target=target,
            creation_sequence=creation_sequence,
            messages=messages,
            delivery_end=delivery_end,
            deadline_ms=deadline_ms,
        ),
        success_message="Nexus UI Web page data submitted.",
        failure_prefix="Nexus UI Web page data submission failed",
        transient_backpressure=True,
    )


def request_helper_javascript(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    script: str,
) -> HelperCommandWriteResult:
    """Ask the helper to execute a small main-frame JavaScript probe."""

    return _write_helper_command(
        config,
        lambda: format_javascript_command(sequence=sequence, surface_id=surface_id, script=script),
        success_message="Nexus UI Web helper JavaScript requested.",
        failure_prefix="Nexus UI Web helper JavaScript request failed",
    )


def request_helper_ime_input(
    config: HelperLaunchConfig,
    *,
    sequence: int,
    surface_id: str,
    kind: str,
    payload: str = "",
    selection_from: int | None = None,
    selection_to: int | None = None,
) -> HelperCommandWriteResult:
    """Forward one IME input command to the running helper."""

    return _write_helper_command(
        config,
        lambda: format_ime_command(
            sequence=sequence,
            surface_id=surface_id,
            kind=kind,
            payload=payload,
            selection_from=selection_from,
            selection_to=selection_to,
        ),
        success_message="Nexus UI Web helper IME input requested.",
        failure_prefix="Nexus UI Web helper IME input request failed",
    )


__all__ = [
    "HelperCommandWriteResult",
    "request_helper_browser_command",
    "request_helper_browser_navigate",
    "request_helper_close_surface",
    "request_helper_create_surface",
    "request_helper_ime_input",
    "request_helper_javascript",
    "request_helper_page_data",
    "request_helper_keyboard_input",
    "request_helper_pointer_input",
    "request_helper_quit",
    "request_helper_reset_surfaces",
    "request_helper_resize",
    "request_helper_status",
    "request_helper_surface_frame_rate",
    "request_helper_surface_geometry",
]
