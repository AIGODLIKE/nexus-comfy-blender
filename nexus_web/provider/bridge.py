"""Caller-side WebUI bridge proxy backed only by the active provider endpoint."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from ..contracts.client_context import WebClientContextLike
from ..public import (
    WebBridgeActionHandler,
    WebEventPayload,
    WebResourceFileKind,
    WebResourceRef,
    WebStateHandler,
)
from ..runtime.webui.protocol_base import WebUIErrorCode
from .callbacks import create_callback_capability, create_opaque_capability
from .codec import ProviderOperationError


def _call(context: WebClientContextLike, operation: str, payload: dict[str, object]) -> object:
    context.require_active(operation=operation)
    from ..sharing import get_client_lease

    lease = get_client_lease(context.scope_key)
    if lease is None or lease.client_instance_id != context.client_instance_id or lease.state != "active":
        raise RuntimeError("Nexus Web bridge client lease is unavailable.")
    from .registry import require_current_provider

    provider = require_current_provider()
    if provider.owner_id != lease.provider_owner_id or provider.service_epoch != lease.service_epoch:
        raise RuntimeError("Nexus Web bridge client is bound to a stale provider generation.")
    return provider.call(
        operation,
        {"client_instance_id": context.client_instance_id, **payload},
    )


@dataclass(slots=True)
class _BridgeConnection:
    context: WebClientContextLike
    _state: Literal["open", "closing", "pending", "disposed"] = "open"

    def require_open(self) -> None:
        if self._state != "open":
            raise ProviderOperationError(WebUIErrorCode.SESSION_CLOSED, "WebUI bridge is closed.")

    def call(self, operation: str, payload: dict[str, object]) -> object:
        self.require_open()
        return _call(self.context, operation, payload)

    def dispose(self) -> None:
        if self._state == "disposed":
            return
        if self._state == "closing":
            raise ProviderOperationError(WebUIErrorCode.SESSION_CLOSED, "WebUI bridge cleanup is in progress.")
        self._state = "closing"
        completed = False
        try:
            _call(self.context, "bridge_dispose", {})
            completed = True
        finally:
            self._state = "disposed" if completed else "pending"


@dataclass(frozen=True, slots=True)
class ProviderBridgeEventFacade:
    _connection: _BridgeConnection

    def emit(self, name: str, payload: WebEventPayload = None) -> None:
        self._connection.call("bridge_event_emit", {"name": name, "payload": payload})


@dataclass(frozen=True, slots=True)
class ProviderBridgeStateFacade:
    _connection: _BridgeConnection

    def __call__(
        self,
        key: str,
        handler: WebStateHandler | None = None,
        *,
        schema: object,
    ) -> WebStateHandler | Callable[[WebStateHandler], WebStateHandler]:
        def register(candidate: WebStateHandler) -> WebStateHandler:
            capability = create_callback_capability(
                callback_kind="state",
                client_context=self._connection.context,
                callback=candidate,
                require_open=self._connection.require_open,
            )
            self._connection.call(
                "bridge_state_register",
                {"key": key, "schema": schema, "callback": capability},
            )
            return candidate

        if handler is None:
            return register
        return register(handler)

    def invalidate(self, key: str) -> None:
        self._connection.call("bridge_state_invalidate", {"key": key})

    def remove(self, key: str) -> None:
        self._connection.call("bridge_state_remove", {"key": key})


@dataclass(frozen=True, slots=True)
class ProviderBridgeResourceFacade:
    _connection: _BridgeConnection

    def image(self, key: str, **options: object) -> WebResourceRef:
        payload = {"key": key, **options}
        data = payload.get("data")
        if isinstance(data, bytearray):
            payload["data"] = bytes(data)
        elif isinstance(data, memoryview):
            payload["data"] = data.tobytes()
        payload["image"] = create_opaque_capability(
            client_context=self._connection.context,
            value_kind="image",
            value=payload.get("image"),
        )
        payload["source"] = create_opaque_capability(
            client_context=self._connection.context,
            value_kind="image_source",
            value=payload.get("source"),
        )
        return self._resource_call("bridge_resource_image", payload)

    def file(
        self,
        key: str,
        *,
        path: Path | str,
        mime: str,
        kind: WebResourceFileKind = "binary",
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef:
        return self._resource_call(
            "bridge_resource_file",
            {
                "key": key,
                "path": path,
                "mime": mime,
                "kind": kind,
                "window_key": window_key,
                "ttl_seconds": ttl_seconds,
            },
        )

    def bytes(
        self,
        key: str,
        *,
        data: bytes | bytearray | memoryview,
        mime: str,
        kind: WebResourceFileKind = "binary",
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef:
        return self._resource_call(
            "bridge_resource_bytes",
            {
                "key": key,
                "data": bytes(data),
                "mime": mime,
                "kind": kind,
                "window_key": window_key,
                "ttl_seconds": ttl_seconds,
            },
        )

    def mesh(self, key: str, **options: object) -> WebResourceRef:
        payload = {"key": key, **options}
        for field, kind in (
            ("object", "mesh_object"),
            ("mesh", "mesh"),
            ("depsgraph", "depsgraph"),
            ("object_matrix", "object_matrix"),
        ):
            payload[field] = create_opaque_capability(
                client_context=self._connection.context,
                value_kind=kind,
                value=payload.get(field),
            )
        return self._resource_call(
            "bridge_resource_mesh",
            payload,
        )

    def ref(self, key: str, *, window_key: str | None = None) -> WebResourceRef:
        return self._resource_call("bridge_resource_ref", {"key": key, "window_key": window_key})

    def _resource_call(self, operation: str, payload: dict[str, object]) -> WebResourceRef:
        result = self._connection.call(operation, payload)
        if not isinstance(result, dict):
            raise RuntimeError("Nexus Web provider returned an invalid resource reference.")
        resource_ref = cast(dict[object, object], result)
        if not all(isinstance(key, str) for key in resource_ref):
            raise RuntimeError("Nexus Web provider returned an invalid resource reference.")
        return cast(WebResourceRef, result)


class ProviderWebUIBridge:
    """Bind caller operations and callbacks to one owner-managed bridge."""

    def __init__(self, client_context: WebClientContextLike) -> None:
        self._connection = _BridgeConnection(client_context)
        self.event = ProviderBridgeEventFacade(self._connection)
        self.resource = ProviderBridgeResourceFacade(self._connection)
        self.state = ProviderBridgeStateFacade(self._connection)

    def action(
        self,
        name: str,
        handler: WebBridgeActionHandler | None = None,
        *,
        invalidates: tuple[str, ...] = (),
        permissions: tuple[str, ...] = ("nexus_web.action.plugin.call",),
        state_guard_keys: tuple[str, ...] = (),
    ) -> WebBridgeActionHandler | Callable[[WebBridgeActionHandler], WebBridgeActionHandler]:
        def register(candidate: WebBridgeActionHandler) -> WebBridgeActionHandler:
            from ..runtime.webui.action.signature import validate_action_handler_signature

            validate_action_handler_signature(name, candidate)
            capability = create_callback_capability(
                callback_kind="action",
                client_context=self._connection.context,
                callback=candidate,
                require_open=self._connection.require_open,
            )
            self._connection.call(
                "bridge_action_register",
                {
                    "name": name,
                    "callback": capability,
                    "invalidates": invalidates,
                    "permissions": permissions,
                    "state_guard_keys": state_guard_keys,
                },
            )
            return candidate

        if handler is None:
            return register
        return register(handler)

    def remove_action(self, name: str) -> None:
        self._connection.call("bridge_action_remove", {"name": name})

    def dispose(self) -> None:
        self._connection.dispose()


__all__ = ["ProviderWebUIBridge"]
