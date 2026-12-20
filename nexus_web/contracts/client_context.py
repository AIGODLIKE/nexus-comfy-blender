"""Pure client-context identity and binding contracts."""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol, TypeGuard, cast

_current_client_context: contextvars.ContextVar[WebClientContextLike | None] = contextvars.ContextVar(
    "nexus_web_current_client_context",
    default=None,
)


class WebClientContextLike(Protocol):
    client_instance_id: str
    service_epoch: int

    @property
    def plugin_id(self) -> str: ...

    @property
    def client_key(self) -> str: ...

    @property
    def scope_key(self) -> str: ...

    def require_active(self, *, operation: str) -> object: ...

    def register_cleanup(self, cleanup_key: str, cleanup: Callable[[], None]) -> None: ...

    def discard_cleanup(self, cleanup_key: str) -> None: ...


class _WebClientContextCandidate(Protocol):
    __nexus_web_client_context__: object
    plugin_id: object
    client_key: object
    scope_key: object
    require_active: object
    register_cleanup: object
    discard_cleanup: object


@contextmanager
def bind_client_context(client_context: WebClientContextLike) -> Iterator[WebClientContextLike]:
    """Bind the current Web client while a plugin callback runs."""

    token = _current_client_context.set(client_context)
    try:
        yield client_context
    finally:
        _current_client_context.reset(token)


def current_client_context() -> WebClientContextLike | None:
    """Return the client context bound to the current callback, if any."""

    return _current_client_context.get()


def is_web_client_context(value: object) -> TypeGuard[WebClientContextLike]:
    """Return whether ``value`` is a Nexus Web-owned client context."""

    try:
        candidate = cast(_WebClientContextCandidate, value)
        plugin_id = candidate.plugin_id
        client_key = candidate.client_key
        scope_key = candidate.scope_key
        if (
            candidate.__nexus_web_client_context__ is not True
            or not isinstance(client_key, str)
            or not isinstance(scope_key, str)
            or not isinstance(plugin_id, str)
            or not callable(candidate.require_active)
            or not callable(candidate.register_cleanup)
            or not callable(candidate.discard_cleanup)
        ):
            return False
        return (
            plugin_id == normalize_token(plugin_id, label="plugin_id")
            and client_key == normalize_token(client_key, label="client_key")
            and scope_key == client_scope_key(plugin_id, client_key)
        )
    except (AttributeError, RuntimeError):
        return False


def require_web_client_context(value: object) -> WebClientContextLike:
    """Return a Web-owned client context or reject foreign runtime contexts."""

    if is_web_client_context(value):
        return value
    raise RuntimeError("Nexus WebUI bridge requires a Web client context.")


def normalize_token(value: str | None, *, label: str, subject: str = "Nexus Web") -> str:
    """Strip a token and reject empty/NUL values, raising under ``subject``."""

    normalized = "" if value is None else str(value).strip()
    if not normalized:
        raise RuntimeError(f"{subject} {label} must be non-empty.")
    if "\0" in normalized:
        raise RuntimeError(f"{subject} {label} must not contain NUL.")
    return normalized


def client_scope_key(plugin_id: str, client_key: str) -> str:
    """Return the process-local key for one plugin client scope."""

    return f"{normalize_token(plugin_id, label='plugin_id')}\0{normalize_token(client_key, label='client_key')}"


def cleanup_key(scope_key: str, cleanup_key_value: str) -> str:
    """Return the process-local cleanup key for one plugin client scope."""

    return f"client:{scope_key}:{normalize_token(cleanup_key_value, label='cleanup_key')}"


__all__ = [
    "WebClientContextLike",
    "bind_client_context",
    "cleanup_key",
    "client_scope_key",
    "current_client_context",
    "is_web_client_context",
    "normalize_token",
    "require_web_client_context",
]
