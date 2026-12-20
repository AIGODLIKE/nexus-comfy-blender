"""Owner-local provider client contexts and bridge dispatch."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from ..contracts.errors import WebSessionError, WebSessionErrorCode
from .host_lifecycle import local_host_epoch
from .payload_validation import (
    payload_dict as _payload_dict,
)
from .payload_validation import (
    required_int as _required_int,
)
from .payload_validation import (
    required_text as _required_text,
)
from .payload_validation import (
    required_text_tuple as _required_text_tuple,
)
from .payload_validation import (
    required_type as _required_type,
)

if TYPE_CHECKING:
    from ..client_context import WebClientContext
    from ..runtime.webui.bridge import WebUIBridge

_provider_client_contexts: dict[str, WebClientContext] = {}


def initialize_provider_client(payload: object) -> None:
    from .identity_guard import require_client_identity

    require_client_identity()
    from ..client_context import create_client_context

    data = _payload_dict(payload)
    instance_id = _required_text(data, "client_instance_id")
    service_epoch = _required_int(data, "service_epoch")
    if service_epoch != local_host_epoch():
        raise RuntimeError("Nexus Web provider client generation is stale.")
    plugin_id = _required_text(data, "plugin_id")
    client_key = _required_text(data, "client_key")
    existing = _provider_client_contexts.get(instance_id)
    if existing is not None:
        if (
            existing.plugin_id != plugin_id
            or existing.client_key != client_key
            or existing.service_epoch != service_epoch
        ):
            raise RuntimeError("Nexus Web provider client token belongs to another identity.")
        return
    _provider_client_contexts[instance_id] = create_client_context(
        plugin_id=plugin_id,
        client_key=client_key,
        service_epoch=service_epoch,
        client_instance_id=instance_id,
    )


def require_provider_client(client_instance_id: str) -> WebClientContext:
    context = _provider_client_contexts.get(client_instance_id)
    if context is None:
        raise RuntimeError("Nexus Web provider client is not initialized.")
    return context


def has_provider_clients() -> bool:
    return bool(_provider_client_contexts)


def dispose_all_provider_clients() -> None:
    for client_instance_id in tuple(_provider_client_contexts):
        dispose_provider_client(client_instance_id)


def dispose_provider_client(client_instance_id: str) -> None:
    context = _provider_client_contexts.get(client_instance_id)
    if context is None:
        return
    plugin_id = context.plugin_id
    client_key = context.client_key
    from ..host import get_web_window_registry
    from ..windowing import _close_window_local

    failures: list[str] = []
    records = tuple(
        record
        for record in get_web_window_registry().list_records()
        if record.plugin_id == plugin_id and record.client_key == client_key
    )
    for record in records:
        result = _close_window_local(plugin_id=record.plugin_id, window_key=record.window_key, reason="plugin_dispose")
        failures.extend(result.failed_session_ids)
    if failures:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_DISPOSE_FAILED,
            f"Failed to close Nexus Web sessions during dispose: {', '.join(failures)}.",
        )
    context.unregister()
    _provider_client_contexts.pop(client_instance_id, None)


def dispatch_bridge(operation: str, payload: object) -> object:
    from ..runtime.webui.bridge import create_webui_bridge

    data = _payload_dict(payload)
    client_instance_id = _required_text(data, "client_instance_id")
    bridge = create_webui_bridge(require_provider_client(client_instance_id))
    if operation.startswith("bridge_action_"):
        _dispatch_bridge_action(operation, bridge, data, client_instance_id)
        return None
    if operation.startswith("bridge_state_"):
        _dispatch_bridge_state(operation, bridge, data, client_instance_id)
        return None
    if operation == "bridge_event_emit":
        from ..public import WebEventPayload

        bridge.event.emit(_required_text(data, "name"), cast(WebEventPayload, data.get("payload")))
        return None
    if operation == "bridge_dispose":
        bridge.dispose()
        return None
    return _dispatch_bridge_resource(operation, bridge, data, client_instance_id)


def _dispatch_bridge_action(
    operation: str,
    bridge: WebUIBridge,
    data: dict[str, object],
    client_instance_id: str,
) -> None:
    from dataclasses import replace

    from ..public import WebBridgeContext, WebJSONValue
    from .callbacks import create_action_resource_capability, invoke_callback_capability, require_callback_capability

    if operation == "bridge_action_remove":
        bridge.remove_action(_required_text(data, "name"))
        return
    callback = require_callback_capability(
        data.get("callback"),
        client_instance_id=client_instance_id,
        callback_kind="action",
    )

    def action_handler(action_payload: WebJSONValue, action_context: WebBridgeContext) -> WebJSONValue:
        resource = create_action_resource_capability(
            client_instance_id=client_instance_id,
            resource=action_context.resource,
        )
        return cast(
            WebJSONValue,
            invoke_callback_capability(
                callback,
                action_payload,
                replace(action_context, resource=resource),
                client_instance_id=client_instance_id,
                callback_kind="action",
            ),
        )

    bridge.action(
        _required_text(data, "name"),
        action_handler,
        invalidates=_required_text_tuple(data, "invalidates"),
        permissions=_required_text_tuple(data, "permissions"),
        state_guard_keys=_required_text_tuple(data, "state_guard_keys"),
    )


def _dispatch_bridge_state(
    operation: str,
    bridge: WebUIBridge,
    data: dict[str, object],
    client_instance_id: str,
) -> None:
    from ..public import WebJSONValue, WebStateContext, WebStateQuery
    from ..runtime.webui.state.registry import StateProviderSchema
    from .callbacks import invoke_callback_capability, require_callback_capability

    key = _required_text(data, "key")
    if operation == "bridge_state_invalidate":
        bridge.state.invalidate(key)
        return
    if operation == "bridge_state_remove":
        bridge.state.remove(key)
        return
    callback = require_callback_capability(
        data.get("callback"),
        client_instance_id=client_instance_id,
        callback_kind="state",
    )

    def state_handler(query: WebStateQuery, state_context: WebStateContext) -> WebJSONValue:
        return cast(
            WebJSONValue,
            invoke_callback_capability(
                callback,
                query,
                state_context,
                client_instance_id=client_instance_id,
                callback_kind="state",
            ),
        )

    bridge.state(key, state_handler, schema=_required_type(data, "schema", StateProviderSchema))


def _dispatch_bridge_resource(
    operation: str,
    bridge: WebUIBridge,
    data: dict[str, object],
    client_instance_id: str,
) -> object:
    from .callbacks import unwrap_opaque_capability

    key = _required_text(data, "key")
    resource = bridge.resource
    if operation == "bridge_resource_image":
        data["image"] = unwrap_opaque_capability(
            data.get("image"), client_instance_id=client_instance_id, value_kind="image"
        )
        data["source"] = unwrap_opaque_capability(
            data.get("source"), client_instance_id=client_instance_id, value_kind="image_source"
        )
    elif operation == "bridge_resource_mesh":
        for field, kind in (
            ("object", "mesh_object"),
            ("mesh", "mesh"),
            ("depsgraph", "depsgraph"),
            ("object_matrix", "object_matrix"),
        ):
            data[field] = unwrap_opaque_capability(
                data.get(field), client_instance_id=client_instance_id, value_kind=kind
            )
    method_name = operation.removeprefix("bridge_resource_")
    method_candidate = getattr(resource, method_name, None)
    if not callable(method_candidate):
        raise RuntimeError(f"Unsupported Nexus Web bridge resource operation: {operation}.")
    method: Callable[..., object] = method_candidate
    kwargs = {field: value for field, value in data.items() if field not in {"client_instance_id", "key"}}
    return method(key, **kwargs)


__all__ = [
    "dispatch_bridge",
    "dispose_all_provider_clients",
    "dispose_provider_client",
    "has_provider_clients",
    "initialize_provider_client",
    "require_provider_client",
]
