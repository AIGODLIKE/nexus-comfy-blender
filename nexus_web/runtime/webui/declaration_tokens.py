"""Shared normalization for declarative WebUI token fields."""

from __future__ import annotations

from typing import cast

from .protocol_base import WebUIErrorCode, WebUIProtocolError


def normalize_webui_declaration_tokens(values: tuple[str, ...], *, label: str) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw_value in values:
        candidate = cast(object, raw_value)
        if not isinstance(candidate, str):
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI {label} tokens must be strings.")
        value = candidate.strip()
        if not value:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI {label} token is invalid.")
        normalized.append(value)
    return tuple(dict.fromkeys(normalized))


__all__ = ["normalize_webui_declaration_tokens"]
