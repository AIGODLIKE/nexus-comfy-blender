"""Hidden WebUI protocol helpers for page-animation redraw leases."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .protocol_base import JSONValue, WebUIErrorCode, WebUIProtocolError, require_float_field

WEBUI_ANIMATION_METHODS: frozenset[str] = frozenset({"animation.redrawLease"})


class WebUIAnimationEnvelope(Protocol):
    @property
    def request_id(self) -> str: ...

    @property
    def session_id(self) -> str: ...

    @property
    def document_id(self) -> str: ...

    @property
    def channel(self) -> str: ...

    @property
    def method(self) -> str: ...


@dataclass(frozen=True, slots=True)
class WebUIAnimationRequest:
    """Validated page-animation redraw request sent by a WebUI document."""

    request_id: str
    session_id: str
    document_id: str
    method: str
    ttl_ms: float
    fps: float


def parse_animation_request(value: JSONValue, request: WebUIAnimationEnvelope) -> WebUIAnimationRequest:
    """Validate a decoded WebUI page-animation request."""

    if request.channel != "animation" or request.method not in WEBUI_ANIMATION_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI animation method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    ttl_ms = require_float_field(value, "ttlMs", lower=0.0) if value.get("ttlMs") is not None else 650.0
    fps = require_float_field(value, "fps", lower=1.0) if value.get("fps") is not None else 60.0
    return WebUIAnimationRequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        method=request.method,
        ttl_ms=ttl_ms,
        fps=fps,
    )


__all__ = [
    "WEBUI_ANIMATION_METHODS",
    "WebUIAnimationEnvelope",
    "WebUIAnimationRequest",
    "parse_animation_request",
]
