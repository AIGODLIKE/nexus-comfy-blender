"""Helper event log reader for WebUI page-to-host messages."""

from __future__ import annotations

from dataclasses import dataclass

from ...contracts.window import WebWindowRect
from ..web_limits import WEBUI_MESSAGE_KEY_BYTES

# 64KB per payload: large enough for a JSON blob with embedded data, strict
# enough to prevent a misbehaving page from allocating unbounded host memory.
MAX_WEBUI_EVENT_PAYLOAD_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class WebUIHelperEvent:
    """One queued WebUI event emitted by the helper."""

    sequence: int
    kind: str
    payload: str
    surface_id: str | None = None
    helper_epoch: int | None = None
    context_token: str | None = None
    coalesce_key: str = ""


def valid_page_message_key(key: str, *, require_nonempty: bool = False) -> bool:
    return (
        (bool(key) or not require_nonempty) and "\0" not in key and len(key.encode("utf-8")) <= WEBUI_MESSAGE_KEY_BYTES
    )


def parse_popup_rect_payload(payload: str) -> tuple[bool, WebWindowRect | None]:
    """Decode the native popup coordinate record, which is not base64 JSON."""
    parts = payload.split(",")
    if parts[0] == "0":
        return len(parts) == 1, None
    if parts[0] != "1" or len(parts) != 5:
        return False, None
    try:
        x, y, width, height = (int(value) for value in parts[1:])
    except ValueError:
        return False, None
    if width <= 0 or height <= 0:
        return True, None
    return True, WebWindowRect(x=x, y=y, width=width, height=height)


__all__ = [
    "MAX_WEBUI_EVENT_PAYLOAD_BYTES",
    "WebUIHelperEvent",
]
