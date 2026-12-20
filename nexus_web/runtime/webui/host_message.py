"""Unified host-to-page message channel for WebUI.

State broadcasts, event notifications, and lifecycle signals share
one host-to-page routing layer instead of fragmenting into bespoke
commands.

A host message has the following shape::

     {
        "protocolVersion": 1,
        "channel": "state" | "event" | "lifecycle",
        "kind": "<channel-specific kind>",
        "sessionId": "<session>",
        "documentId": "<document>",
        "payload": <channel-specific value>,
     }

The page decodes the channel and dispatches ``kind`` to the matching
JS-side handler. Only local pages receive ``host_message`` envelopes;
dev-server and remote-page sources are explicitly out of scope and
their sessions never install the receiver.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .protocol_base import (
    WEBUI_PROTOCOL_VERSION,
    JSONValue,
    encode_base64_json,
)

ChannelName = Literal["state", "event", "lifecycle"]

CHANNEL_STATE: ChannelName = "state"
CHANNEL_EVENT: ChannelName = "event"
CHANNEL_LIFECYCLE: ChannelName = "lifecycle"
SUPPORTED_CHANNELS: frozenset[ChannelName] = frozenset({CHANNEL_STATE, CHANNEL_EVENT, CHANNEL_LIFECYCLE})


@dataclass(frozen=True, slots=True)
class HostMessage:
    """One host->page message ready to be serialised for the helper."""

    channel: ChannelName
    kind: str
    session_id: str
    document_id: str
    payload: JSONValue = None
    coalesce_key: str = ""

    def __post_init__(self) -> None:
        if self.channel not in SUPPORTED_CHANNELS:
            raise ValueError(f"Unsupported WebUI host_message channel: {self.channel!r}.")
        if not self.kind:
            raise ValueError("HostMessage.kind must be a non-empty string.")
        if not self.session_id:
            raise ValueError("HostMessage.session_id must be a non-empty string.")
        if not self.document_id:
            raise ValueError("HostMessage.document_id must be a non-empty string.")


def encode_host_message(message: HostMessage) -> str:
    """Return the base64-JSON envelope the helper expects for one message."""

    envelope: dict[str, JSONValue] = {
        "protocolVersion": WEBUI_PROTOCOL_VERSION,
        "channel": message.channel,
        "kind": message.kind,
        "sessionId": message.session_id,
        "documentId": message.document_id,
        "payload": message.payload,
    }
    return encode_base64_json(envelope)


__all__ = [
    "CHANNEL_EVENT",
    "CHANNEL_LIFECYCLE",
    "CHANNEL_STATE",
    "ChannelName",
    "HostMessage",
    "SUPPORTED_CHANNELS",
    "encode_host_message",
]
