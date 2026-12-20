"""Plugin-bound WebUI state registration facade."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ....contracts.client_context import WebClientContextLike
from ....public import WebStateHandler
from .registry import (
    DEFAULT_STATE_PROVIDER_SCHEMA,
    StateProviderSchema,
    register_state_provider,
    remove_state_provider,
)
from .scheduler_registry import invalidate_state_subscriptions


@dataclass(frozen=True, slots=True)
class WebUIBridgeStateFacade:
    """Plugin-bound state registration sub-facade."""

    _client_context: WebClientContextLike
    _require_open: Callable[[], None]

    def __call__(
        self,
        key: str,
        handler: WebStateHandler | None = None,
        *,
        schema: StateProviderSchema = DEFAULT_STATE_PROVIDER_SCHEMA,
    ) -> WebStateHandler | Callable[[WebStateHandler], WebStateHandler]:
        """Register one plugin state provider."""

        def _register(candidate: WebStateHandler) -> WebStateHandler:
            self._require_open()
            self._client_context.require_active(operation="register WebUI state")
            register_state_provider(
                client_context=self._client_context,
                key=key,
                handler=candidate,
                schema=schema,
            )
            return candidate

        if handler is None:
            return _register
        return _register(handler)

    def invalidate(self, key: str) -> None:
        """Mark active subscriptions for one plugin state as dirty."""

        self._require_open()
        self._client_context.require_active(operation="invalidate WebUI state")
        invalidate_state_subscriptions(
            plugin_id=self._client_context.plugin_id,
            client_key=self._client_context.client_key,
            key=key,
        )

    def remove(self, key: str) -> None:
        """Remove one registered state provider."""

        self._require_open()
        remove_state_provider(scope_key=self._client_context.scope_key, key=key)


__all__ = ["WebUIBridgeStateFacade"]
