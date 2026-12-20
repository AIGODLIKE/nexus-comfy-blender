"""Internal runtime identity for plugin-owned Web windows."""

from __future__ import annotations

from dataclasses import dataclass

from ..contracts.browser import WebBrowserOperation, WebBrowserOperationKind
from ..contracts.errors import WebSessionError, WebSessionErrorCode


def normalize_window_key(value: str | None) -> str | None:
    """Return the canonical plugin-local window key."""

    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_KEY,
            "Web session window_key must be non-empty.",
        )
    if "\0" in normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_KEY,
            "Web session window_key must not contain NUL.",
        )
    return normalized


def _require_window_key(value: str) -> str:
    normalized = normalize_window_key(value)
    if normalized is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_KEY,
            "Web session window_key must be non-empty.",
        )
    return normalized


@dataclass(frozen=True, slots=True)
class WebWindowTarget:
    """Internal target identity for one plugin-owned WebWindow."""

    plugin_id: str
    window_key: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "window_key", _require_window_key(self.window_key))

    def operation(
        self,
        kind: WebBrowserOperationKind,
        *,
        url: str | None = None,
    ) -> WebBrowserOperation:
        return WebBrowserOperation(
            plugin_id=self.plugin_id,
            window_key=self.window_key,
            kind=kind,
            url=url,
        )


def create_web_window_target(*, plugin_id: str, window_key: str) -> WebWindowTarget:
    """Return a normalized runtime target for one plugin-owned WebWindow."""

    return WebWindowTarget(plugin_id=plugin_id, window_key=window_key)


__all__ = [
    "WebWindowTarget",
    "create_web_window_target",
    "normalize_window_key",
]
