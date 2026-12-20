"""Control protocol helpers for Web CEF helper commands."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from ..contracts.codec import decode_base64_text, encode_base64_text
from .args import HelperSurfaceLaunch

_GLOBAL_TARGET = "-"
# Placeholder emitted for an absent optional field or an empty ack message.
# Shares the "-" wire byte with _GLOBAL_TARGET but is a distinct concept: "this
# field is empty", not "address the helper-global target". The helper decodes
# "-" back to an empty string in field position and to the global target in the
# target position.
_EMPTY_FIELD = "-"
_PROTOCOL_VERSION = "v2"
_ACK_PREFIX = "v2_ack"


@dataclass(frozen=True, slots=True)
class HelperPointerCommand:
    """Typed payload for one helper pointer command."""

    sequence: int
    surface_id: str
    kind: str
    x: int
    y: int
    delta_x: int = 0
    delta_y: int = 0
    button: int = 0
    buttons: int = 0
    modifiers: int = 0
    click_count: int = 1


class HelperControlCommandKind(StrEnum):
    """Known v2 helper control command kinds."""

    CREATE_SURFACE = "create_surface"
    PREPARE_PRELOAD = "prepare_preload"
    ACK_PAGE_FAULT = "ack_page_fault"
    UPSTREAM_CONSUMED = "upstream_consumed"
    RESIZE_SURFACE = "resize_surface"
    SURFACE_FRAME_RATE = "surface_frame_rate"
    SURFACE_GEOMETRY = "surface_geometry"
    CLOSE_SURFACE = "close_surface"
    STATUS = "status"
    RESET_SURFACES = "reset_surfaces"
    QUIT = "quit"
    BROWSER_NAVIGATE = "browser_navigate"
    BROWSER_BACK = "browser_back"
    BROWSER_FORWARD = "browser_forward"
    BROWSER_RELOAD = "browser_reload"
    BROWSER_RELOAD_IGNORE_CACHE = "browser_reload_ignore_cache"
    PAGE_TRANSLATION = "page_translation"
    BROWSER_STOP = "browser_stop"
    JAVASCRIPT_BASE64 = "js64"
    PAGE_DATA = "page_data"
    TEXT_BASE64 = "text64"
    IME_COMMIT_BASE64 = "ime_commit64"
    IME_SET_BASE64 = "ime_set64"
    IME_FINISH = "ime_finish"
    IME_CANCEL = "ime_cancel"
    KEY_DOWN = "key_down"
    KEY_UP = "key_up"
    POINTER_MOVE = "move"
    POINTER_DOWN = "down"
    POINTER_UP = "up"
    POINTER_CLICK = "click"
    POINTER_WHEEL = "wheel"
    POINTER_LEAVE = "leave"


@dataclass(frozen=True, slots=True)
class HelperControlAck:
    """One helper control result routed to a helper or surface target."""

    sequence: int
    target: str
    kind: str
    code: str
    message: str

    @property
    def surface_id(self) -> str | None:
        """Return the surface id for surface-scoped acknowledgements."""

        return None if self.target == _GLOBAL_TARGET else self.target

    @property
    def ok(self) -> bool:
        """Return whether the helper reported a successful result."""

        return self.code == "ok"


def global_target() -> str:
    """Return the v2 target token for helper-global commands."""

    return _GLOBAL_TARGET


def validate_control_token(value: str, *, label: str) -> str:
    """Validate a v2 helper control token and return it unchanged."""

    return _token(value, label=label)


def format_create_surface_command(
    *,
    sequence: int,
    surface: HelperSurfaceLaunch,
    frame_auth_token: str,
    frame_file: str,
    browser_state_key: str,
    preload_fingerprint: str = "",
) -> str:
    """Build a v2 command that creates one browser surface."""

    return _command_line(
        sequence=sequence,
        target=_GLOBAL_TARGET,
        kind=HelperControlCommandKind.CREATE_SURFACE,
        params=(
            _surface_token(surface.surface_id),
            _base64_text(surface.url),
            _token(surface.frame_channel.transport, label="frame_transport"),
            _token(surface.frame_channel.channel_id, label="frame_channel_id"),
            _optional_token(frame_auth_token),
            _optional_token(surface.frame_channel.broker_service),
            _optional_base64_text(frame_file),
            _positive_int(surface.width, label="width"),
            _positive_int(surface.height, label="height"),
            _scale(surface.scale_factor),
            _token(browser_state_key, label="browser_state_key"),
            _frame_rate(surface.cef_target_fps),
            "1" if surface.transparent else "0",
            # Optional trailing field: normalized local resource root for
            # virtual-localhost surfaces; "-" for remote/file surfaces. Only
            # the authenticated control channel carries it.
            _optional_base64_text(surface.resource_root_path),
            _optional_token(preload_fingerprint),
        ),
    )


def format_surface_frame_rate_command(
    *,
    sequence: int,
    surface_id: str,
    cef_target_fps: int,
) -> str:
    """Build a v2 command that changes one surface's OSR frame-rate target."""

    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=HelperControlCommandKind.SURFACE_FRAME_RATE,
        params=(_frame_rate(cef_target_fps),),
    )


def format_resize_surface_command(
    *,
    sequence: int,
    surface_id: str,
    width: int,
    height: int,
    scale_factor: float,
) -> str:
    """Build a v2 command that resizes one browser surface."""

    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=HelperControlCommandKind.RESIZE_SURFACE,
        params=(
            _positive_int(width, label="width"),
            _positive_int(height, label="height"),
            _scale(scale_factor),
        ),
    )


def format_surface_geometry_command(
    *,
    sequence: int,
    surface_id: str,
    geometry_sequence: int,
    screen_left_px: int,
    screen_top_px: int,
    screen_right_px: int,
    screen_bottom_px: int,
    view_width_dip: int,
    view_height_dip: int,
    scale_factor: float,
) -> str:
    """Build a v2 command that updates one browser surface's screen geometry."""

    if screen_right_px <= screen_left_px or screen_bottom_px <= screen_top_px:
        raise ValueError("Nexus UI Web helper control surface_geometry screen rect must be non-empty.")
    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=HelperControlCommandKind.SURFACE_GEOMETRY,
        params=(
            _positive_int(geometry_sequence, label="geometry_sequence"),
            str(int(screen_left_px)),
            str(int(screen_top_px)),
            str(int(screen_right_px)),
            str(int(screen_bottom_px)),
            _positive_int(view_width_dip, label="view_width_dip"),
            _positive_int(view_height_dip, label="view_height_dip"),
            _scale(scale_factor),
        ),
    )


def format_close_surface_command(*, sequence: int, surface_id: str) -> str:
    """Build a v2 command that closes one browser surface."""

    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=HelperControlCommandKind.CLOSE_SURFACE,
        params=(),
    )


def format_quit_command(*, sequence: int) -> str:
    """Build a v2 command that asks the helper process to quit."""

    return _format_global_command(sequence=sequence, kind=HelperControlCommandKind.QUIT)


def format_status_command(*, sequence: int) -> str:
    """Build a v2 command that asks the helper to report process status."""

    return _format_global_command(sequence=sequence, kind=HelperControlCommandKind.STATUS)


def format_reset_surfaces_command(*, sequence: int) -> str:
    """Build a v2 command that closes all helper browser surfaces."""

    return _format_global_command(sequence=sequence, kind=HelperControlCommandKind.RESET_SURFACES)


def format_browser_navigate_command(*, sequence: int, surface_id: str, url: str) -> str:
    """Build a v2 command that navigates one browser surface."""

    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=HelperControlCommandKind.BROWSER_NAVIGATE,
        params=(_base64_text(url),),
    )


def format_page_translation_command(*, sequence: int, surface_id: str, payload: str) -> str:
    if len(payload.encode("utf-8")) > 24 * 1024:
        raise ValueError("Page translation batch is too large.")
    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=HelperControlCommandKind.PAGE_TRANSLATION,
        params=(_base64_text(payload),),
    )


def format_browser_command(
    *,
    sequence: int,
    surface_id: str,
    kind: HelperControlCommandKind,
) -> str:
    """Build a v2 browser-control command for one target surface."""

    if kind not in {
        HelperControlCommandKind.BROWSER_BACK,
        HelperControlCommandKind.BROWSER_FORWARD,
        HelperControlCommandKind.BROWSER_RELOAD,
        HelperControlCommandKind.BROWSER_RELOAD_IGNORE_CACHE,
        HelperControlCommandKind.BROWSER_STOP,
    }:
        raise ValueError(f"Unsupported Web browser command kind: {kind}.")
    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=kind,
        params=(),
    )


def format_pointer_command(command: HelperPointerCommand) -> str:
    """Build a v2 pointer input command for one target surface."""

    return _command_line(
        sequence=command.sequence,
        target=_surface_token(command.surface_id),
        kind=_token(command.kind, label="kind"),
        params=(
            str(command.x),
            str(command.y),
            str(command.delta_x),
            str(command.delta_y),
            str(command.button),
            str(command.buttons),
            str(command.modifiers),
            str(max(1, command.click_count)),
        ),
    )


_KEYBOARD_KINDS_WITH_MODIFIERS = frozenset(
    {HelperControlCommandKind.KEY_DOWN.value, HelperControlCommandKind.KEY_UP.value}
)


def format_keyboard_command(
    *,
    sequence: int,
    surface_id: str,
    kind: str,
    payload: str,
    modifiers: int = 0,
) -> str:
    """Build a v2 keyboard or text command for one target surface."""

    params = (
        (_token(payload, label="payload"), str(modifiers))
        if kind in _KEYBOARD_KINDS_WITH_MODIFIERS
        else (_token(payload, label="payload"),)
    )
    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=_token(kind, label="kind"),
        params=params,
    )


def format_ime_command(
    *,
    sequence: int,
    surface_id: str,
    kind: str,
    payload: str = "",
    selection_from: int | None = None,
    selection_to: int | None = None,
) -> str:
    """Build a v2 IME command for one target surface."""

    params: tuple[str, ...]
    if selection_from is not None and selection_to is not None:
        params = (_token(payload, label="payload"), str(selection_from), str(selection_to))
    elif payload:
        params = (_token(payload, label="payload"),)
    else:
        params = ()
    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=_token(kind, label="kind"),
        params=params,
    )


def format_javascript_command(*, sequence: int, surface_id: str, script: str) -> str:
    """Build a v2 JavaScript command for one target surface."""

    return _command_line(
        sequence=sequence,
        target=_surface_token(surface_id),
        kind=HelperControlCommandKind.JAVASCRIPT_BASE64,
        params=(_base64_text(script),),
    )


def format_ack_line(
    *,
    sequence: int,
    target: str,
    kind: str,
    code: str,
    message: str,
) -> str:
    """Build one helper control acknowledgement line."""

    return " ".join(
        (
            _ACK_PREFIX,
            _sequence(sequence),
            _target(target),
            _token(kind, label="kind"),
            _token(code, label="code"),
            _optional_base64_text(message),
        )
    )


def parse_ack_line(line: str) -> HelperControlAck | None:
    """Parse one helper control acknowledgement line."""

    parts = line.strip().split(maxsplit=5)
    if len(parts) != 6 or parts[0] != _ACK_PREFIX:
        return None
    try:
        sequence = int(parts[1])
    except ValueError:
        return None
    if sequence <= 0:
        return None
    target = parts[2]
    kind = parts[3]
    code = parts[4]
    if not _is_token(target) or not _is_token(kind) or not _is_token(code):
        return None
    if parts[5] == _EMPTY_FIELD:
        message = ""
    else:
        try:
            message = decode_base64_text(parts[5])
        except (ValueError, UnicodeDecodeError, UnicodeEncodeError):
            return None
    return HelperControlAck(
        sequence=sequence,
        target=target,
        kind=kind,
        code=code,
        message=message,
    )


def _command_line(
    *,
    sequence: int,
    target: str,
    kind: str,
    params: tuple[str, ...],
) -> str:
    fields = (
        _PROTOCOL_VERSION,
        _sequence(sequence),
        _target(target),
        _token(kind, label="kind"),
        *params,
    )
    return " ".join(fields) + "\n"


def _format_global_command(*, sequence: int, kind: HelperControlCommandKind) -> str:
    return _command_line(
        sequence=sequence,
        target=_GLOBAL_TARGET,
        kind=kind,
        params=(),
    )


def _sequence(value: int) -> str:
    if value <= 0:
        raise ValueError("Nexus UI Web helper control sequence must be positive.")
    return str(value)


def _target(value: str) -> str:
    if value == _GLOBAL_TARGET:
        return value
    return _surface_token(value)


def _surface_token(value: str) -> str:
    if value == _GLOBAL_TARGET:
        raise ValueError("Nexus UI Web helper control surface_id must not be the global target.")
    return _token(value, label="surface_id")


def _token(value: str, *, label: str) -> str:
    if not _is_token(value):
        raise ValueError(f"Nexus UI Web helper control {label} must be a non-empty token.")
    return value


def _optional_token(value: str) -> str:
    return _token(value, label="optional_token") if value else _EMPTY_FIELD


def _optional_base64_text(value: str) -> str:
    return _base64_text(value) if value else _EMPTY_FIELD


def _is_token(value: str) -> bool:
    return bool(value) and all(not char.isspace() and ord(char) >= 32 for char in value)


def _positive_int(value: int, *, label: str) -> str:
    if value <= 0:
        raise ValueError(f"Nexus UI Web helper control {label} must be positive.")
    return str(value)


def _scale(value: float) -> str:
    if value <= 0.0:
        raise ValueError("Nexus UI Web helper control scale_factor must be positive.")
    return f"{value:.6g}"


def expected_surface_frame_size(css_width: int, css_height: int, scale_factor: float) -> tuple[int, int]:
    """Match Chromium's float32 ScaleToCeiledSize after helper wire formatting."""

    def float32(value: float) -> float:
        return cast(float, struct.unpack("f", struct.pack("f", value))[0])

    scale = float32(float(_scale(scale_factor)))
    return (
        max(1, math.ceil(float32(float32(css_width) * scale))),
        max(1, math.ceil(float32(float32(css_height) * scale))),
    )


def _frame_rate(value: int) -> str:
    frame_rate = cast(object, value)
    if isinstance(frame_rate, bool) or not isinstance(frame_rate, int) or not 30 <= frame_rate <= 144:
        raise ValueError("Nexus UI Web helper control cef_target_fps must be an integer between 30 and 144.")
    return str(frame_rate)


def _base64_text(value: str) -> str:
    return encode_base64_text(value)


__all__ = [
    "HelperControlAck",
    "HelperControlCommandKind",
    "HelperPointerCommand",
    "expected_surface_frame_size",
    "format_ack_line",
    "format_browser_command",
    "format_browser_navigate_command",
    "format_close_surface_command",
    "format_create_surface_command",
    "format_ime_command",
    "format_javascript_command",
    "format_keyboard_command",
    "format_pointer_command",
    "format_quit_command",
    "format_reset_surfaces_command",
    "format_resize_surface_command",
    "format_surface_frame_rate_command",
    "format_surface_geometry_command",
    "format_status_command",
    "global_target",
    "parse_ack_line",
    "validate_control_token",
]
