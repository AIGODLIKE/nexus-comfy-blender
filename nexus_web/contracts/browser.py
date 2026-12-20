"""Internal browser operation contracts for plugin-owned Web windows."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .errors import WebSessionError, WebSessionErrorCode


class WebBrowserOperationKind(StrEnum):
    """Browser operations routed through the Web runtime."""

    STATE = "state"
    NAVIGATE = "navigate"
    BACK = "back"
    FORWARD = "forward"
    RELOAD = "reload"
    RELOAD_IGNORE_CACHE = "reload_ignore_cache"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class WebBrowserOperation:
    """One plugin-scoped browser operation before it reaches the helper protocol."""

    plugin_id: str
    window_key: str
    kind: WebBrowserOperationKind
    url: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "plugin_id",
            _require_non_empty_text(
                self.plugin_id,
                label="plugin_id",
                code=WebSessionErrorCode.INVALID_SESSION_REQUEST,
            ),
        )
        object.__setattr__(
            self,
            "window_key",
            _require_non_empty_text(
                self.window_key,
                label="window_key",
                code=WebSessionErrorCode.INVALID_WINDOW_KEY,
            ),
        )
        object.__setattr__(self, "kind", _operation_kind(self.kind))
        url = self.url
        if self.kind == WebBrowserOperationKind.NAVIGATE:
            object.__setattr__(
                self,
                "url",
                _require_non_empty_text(
                    "" if url is None else url,
                    label="url",
                    code=WebSessionErrorCode.INVALID_NAVIGATION_URL,
                ),
            )
            return
        if url is not None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_NAVIGATION_URL,
                f"Browser operation {self.kind.value!r} must not include a URL.",
            )


def _operation_kind(value: object) -> WebBrowserOperationKind:
    if isinstance(value, WebBrowserOperationKind):
        return value
    if not isinstance(value, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            f"Unsupported browser operation kind: {value}.",
        )
    try:
        return WebBrowserOperationKind(value)
    except ValueError as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            f"Unsupported browser operation kind: {value}.",
        ) from exc


def _require_non_empty_text(value: object, *, label: str, code: WebSessionErrorCode) -> str:
    if not isinstance(value, str):
        raise WebSessionError(code, f"Browser operation {label} must be a string.")
    normalized = value.strip()
    if not normalized:
        raise WebSessionError(code, f"Browser operation {label} must be non-empty.")
    if "\0" in normalized:
        raise WebSessionError(code, f"Browser operation {label} must not contain NUL.")
    return normalized


__all__ = ["WebBrowserOperation", "WebBrowserOperationKind"]
