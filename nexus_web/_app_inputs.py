"""Private input normalization for the public application facade."""

from __future__ import annotations

from pathlib import Path

from .client_context import normalize_token
from .contracts.errors import WebSessionError, WebSessionErrorCode
from .contracts.window import WebAreaTarget


def active_key(plugin_id: str, client_key: str) -> tuple[str, str]:
    return plugin_id, client_key


def normalize_root(value: Path | str | None) -> Path | None:
    if value is None:
        return None
    return Path(value).expanduser().resolve(strict=False)


def normalize_window_key(value: str | None) -> str:
    try:
        return normalize_token(value, label="window_key")
    except RuntimeError as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_WINDOW_KEY, str(exc)) from exc


def failure_window_key(value: object) -> str:
    return "" if value is None else str(value)


def require_area_target(value: object) -> WebAreaTarget:
    if isinstance(value, WebAreaTarget):
        return value
    raise WebSessionError(
        WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
        "WebWindow target must be created with web.area_target().",
    )


__all__ = [
    "active_key",
    "failure_window_key",
    "normalize_root",
    "normalize_window_key",
    "require_area_target",
]
