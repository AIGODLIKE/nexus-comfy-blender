"""Internal context bound while a WebUI state provider runs."""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StateProviderContext:
    """Host/session facts for internal state providers."""

    plugin_id: str
    client_key: str
    window_key: str | None
    session_id: str
    surface_id: str
    document_id: str
    connection_epoch: int


_current_state_provider_context: contextvars.ContextVar[StateProviderContext | None] = contextvars.ContextVar(
    "nexus_web_current_state_provider_context",
    default=None,
)


@contextmanager
def bind_state_provider_context(context: StateProviderContext | None) -> Iterator[StateProviderContext | None]:
    """Bind internal state provider context for the current provider callback."""

    token = _current_state_provider_context.set(context)
    try:
        yield context
    finally:
        _current_state_provider_context.reset(token)


def current_state_provider_context() -> StateProviderContext | None:
    """Return the internal state provider context, if one is currently bound."""

    return _current_state_provider_context.get()


__all__ = [
    "StateProviderContext",
    "bind_state_provider_context",
    "current_state_provider_context",
]
