"""Plugin-bound WebUI bridge facade lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Literal, TypeGuard

from ...contracts.client_context import WebClientContextLike, require_web_client_context
from ...contracts.errors import RECOVERABLE_EXCEPTIONS
from .action.guard import validate_state_guard_keys
from .action.registry import (
    NEXUS_WEB_ACTION_PLUGIN_CALL,
    WebUIActionHandler,
    _RegisteredAction,
    _store_section,
    actions_for_webui_client,
    validate_webui_action_name,
    validate_webui_state_invalidations,
    webui_cleanup_key,
)
from .action.signature import validate_action_handler_signature
from .bridge_facades import WebUIBridgeEventFacade, WebUIBridgeResourceFacade
from .budget import discard_client_request_budgets, webui_request_budget_store
from .declaration_tokens import normalize_webui_declaration_tokens
from .event_dispatch import discard_client_event_subscriptions
from .interaction.transform_controller import discard_interaction_transform_client as discard_transform_client
from .protocol_base import WebUIErrorCode, WebUIProtocolError
from .resource.ledger import discard_web_resources_for_client
from .state.facade import WebUIBridgeStateFacade
from .state.registry import discard_client_state_providers
from .state.scheduler_registry import discard_client_state_subscriptions


class WebUIBridge:
    """Plugin-facing registration and event/resource/state facade."""

    def __init__(self, client_context: WebClientContextLike) -> None:
        self._client_context = client_context
        self._scope_key = client_context.scope_key
        self._cleanup_state: Literal["active", "cleaning", "pending", "disposed"] = "active"
        self._transforms_discarded = False
        self.event = WebUIBridgeEventFacade(client_context, self._require_open)
        self.resource = WebUIBridgeResourceFacade(client_context, self._require_open)
        self.state = WebUIBridgeStateFacade(client_context, self._require_open)
        client_context.register_cleanup(webui_cleanup_key(), self.dispose)

    def action(
        self,
        name: str,
        handler: WebUIActionHandler | None = None,
        *,
        invalidates: tuple[str, ...] = (),
        permissions: tuple[str, ...] = (NEXUS_WEB_ACTION_PLUGIN_CALL,),
        state_guard_keys: tuple[str, ...] = (),
    ) -> WebUIActionHandler | Callable[[WebUIActionHandler], WebUIActionHandler]:
        """Register one plugin action."""

        action_name = validate_webui_action_name(name)
        invalidated_state_keys = validate_webui_state_invalidations(invalidates)
        action_permissions = normalize_webui_declaration_tokens(permissions, label="permission")
        allowed_state_keys = validate_state_guard_keys(state_guard_keys)

        def _register(candidate: WebUIActionHandler) -> WebUIActionHandler:
            self._require_open()
            self._client_context.require_active(operation="register WebUI action")
            validate_action_handler_signature(action_name, candidate)
            actions = actions_for_webui_client(self._scope_key)
            if action_name in actions:
                raise WebUIProtocolError(
                    WebUIErrorCode.DUPLICATE_REGISTRATION,
                    f"WebUI action is already registered: {action_name}.",
                )
            actions[action_name] = _RegisteredAction(
                client_context=self._client_context,
                handler=candidate,
                invalidates=invalidated_state_keys,
                permissions=action_permissions,
                allowed_state_keys=allowed_state_keys,
            )
            return candidate

        if handler is None:
            return _register
        return _register(handler)

    def remove_action(self, name: str) -> None:
        """Remove one registered action, if present."""

        self._require_open()
        action_name = validate_webui_action_name(name)
        actions_for_webui_client(self._scope_key).pop(action_name, None)

    def dispose(self) -> None:
        """Stop accepting work and complete any remaining client cleanup."""

        if self._cleanup_state == "disposed":
            return
        if self._cleanup_state == "cleaning":
            raise WebUIProtocolError(WebUIErrorCode.SESSION_CLOSED, "WebUI bridge cleanup is in progress.")
        self._cleanup_state = "cleaning"
        try:
            self._cleanup()
            bridges = _store_section("bridges")
            self._client_context.discard_cleanup(webui_cleanup_key())
            if bridges.get(self._scope_key) is self:
                bridges.pop(self._scope_key)
        finally:
            self._cleanup_state = "pending"
        self._cleanup_state = "disposed"

    def _cleanup(self) -> None:
        scope_key = self._scope_key
        client = {"plugin_id": self._client_context.plugin_id, "client_key": self._client_context.client_key}
        steps: tuple[Callable[[], object], ...] = (
            lambda: _store_section("actions").pop(scope_key, None),
            partial(discard_client_event_subscriptions, **client),
            partial(discard_client_state_providers, scope_key=scope_key),
            lambda: discard_client_request_budgets(webui_request_budget_store(), scope_key=scope_key),
            partial(discard_client_state_subscriptions, **client),
            partial(discard_web_resources_for_client, **client),
            self._discard_transforms,
        )
        # Live pages can add subscriptions and budgets between cleanup attempts.
        first_error: Exception | None = None
        for cleanup in steps:
            try:
                cleanup()
            except RECOVERABLE_EXCEPTIONS as exc:
                if first_error is None:
                    first_error = exc
                else:
                    first_error.add_note(f"Additional WebUI bridge cleanup failed: {exc}")
        if first_error is not None:
            raise first_error

    def _discard_transforms(self) -> None:
        if self._transforms_discarded:
            return
        discard_transform_client(
            plugin_id=self._client_context.plugin_id,
            client_key=self._client_context.client_key,
        )
        self._transforms_discarded = True

    def _require_open(self) -> None:
        if self._cleanup_state != "active":
            raise WebUIProtocolError(WebUIErrorCode.SESSION_CLOSED, "WebUI bridge is closed.")


def create_webui_bridge(client_context: object) -> WebUIBridge:
    """Return a plugin-bound WebUI bridge facade."""

    web_client_context = require_web_client_context(client_context)
    scope_key = web_client_context.scope_key
    bridges = _store_section("bridges")
    existing = bridges.get(scope_key)
    if _is_webui_bridge(existing):
        return existing
    bridge = WebUIBridge(web_client_context)
    bridges[scope_key] = bridge
    return bridge


def _is_webui_bridge(value: object) -> TypeGuard[WebUIBridge]:
    return (
        callable(getattr(value, "action", None))
        and callable(getattr(value, "remove_action", None))
        and callable(getattr(value, "dispose", None))
        and callable(getattr(getattr(value, "event", None), "emit", None))
        and callable(getattr(getattr(value, "resource", None), "image", None))
        and callable(getattr(getattr(value, "resource", None), "ref", None))
        and callable(getattr(getattr(value, "state", None), "invalidate", None))
    )


__all__ = ["WebUIBridge", "create_webui_bridge"]
