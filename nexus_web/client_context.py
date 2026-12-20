"""Web-owned client context and binding lifecycle."""

from __future__ import annotations

import secrets
from collections.abc import Callable

from .contracts.client_context import (
    WebClientContextLike,
    bind_client_context,
    client_scope_key,
    current_client_context,
    is_web_client_context,
    normalize_token,
    require_web_client_context,
)
from .contracts.client_context import (
    cleanup_key as _cleanup_key,
)
from .contracts.errors import RECOVERABLE_EXCEPTIONS


class WebClientContext:
    """Lifecycle context for one Web plugin client."""

    __nexus_web_client_context__ = True

    def __init__(
        self,
        *,
        plugin_id: str,
        client_key: str,
        service_epoch: int = 0,
        client_instance_id: str | None = None,
    ) -> None:
        self._plugin_id = normalize_token(plugin_id, label="plugin_id")
        self._client_key = normalize_token(client_key, label="client_key")
        self.service_epoch = int(service_epoch)
        self.client_instance_id = (
            normalize_token(client_instance_id, label="client_instance_id")
            if client_instance_id is not None
            else f"web_client_{secrets.token_hex(16)}"
        )
        self._scope_key = client_scope_key(self._plugin_id, self._client_key)
        self._active = True
        self._cleanup_callbacks: dict[str, Callable[[], None]] = {}

    @property
    def client_key(self) -> str:
        return self._client_key

    @property
    def scope_key(self) -> str:
        return self._scope_key

    @property
    def plugin_id(self) -> str:
        return self._plugin_id

    @property
    def active(self) -> bool:
        return self._active

    def require_active(self, *, operation: str) -> WebClientContext:
        if not self._active:
            raise RuntimeError(f"Cannot {operation}; Web client is inactive.")
        return self

    def register_cleanup(self, cleanup_key: str, cleanup: Callable[[], None]) -> None:
        self.require_active(operation="register cleanup")
        normalized = _cleanup_key(self.scope_key, cleanup_key)
        self._cleanup_callbacks[normalized] = cleanup

    def discard_cleanup(self, cleanup_key: str) -> None:
        normalized = _cleanup_key(self.scope_key, cleanup_key)
        self._cleanup_callbacks.pop(normalized, None)

    def unregister(self) -> None:
        if not self._active:
            return
        first_error: RuntimeError | None = None
        for cleanup_key, cleanup in tuple(self._cleanup_callbacks.items()):
            try:
                cleanup()
            except RECOVERABLE_EXCEPTIONS as exc:
                error = exc if isinstance(exc, RuntimeError) else RuntimeError(str(exc))
                if first_error is None:
                    first_error = error
                else:
                    first_error.add_note(str(error))
                continue
            self._cleanup_callbacks.pop(cleanup_key, None)
        if first_error is not None:
            raise first_error
        self._active = False


def create_client_context(
    *,
    plugin_id: str,
    client_key: str,
    service_epoch: int = 0,
    client_instance_id: str | None = None,
) -> WebClientContext:
    """Create an active Web client context."""

    return WebClientContext(
        plugin_id=plugin_id,
        client_key=client_key,
        service_epoch=service_epoch,
        client_instance_id=client_instance_id,
    )


__all__ = [
    "WebClientContext",
    "WebClientContextLike",
    "bind_client_context",
    "client_scope_key",
    "create_client_context",
    "current_client_context",
    "is_web_client_context",
    "normalize_token",
    "require_web_client_context",
]
