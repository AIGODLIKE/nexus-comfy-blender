"""Action registry for the minimal WebUI bridge."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Final, Protocol, TypeGuard, cast

from ....contracts.client_context import WebClientContextLike, bind_client_context, client_scope_key
from ....contracts.errors import ignore_exception
from ....identity.resolution import shared_namespace
from ....public import (
    WebBridgeContext,
    WebJSONValue,
)
from ....sharing import get_or_create_owned_state
from ..budget import (
    discard_request_budgets,
    release_request,
    reserve_request,
    webui_request_budget_store,
)
from ..protocol import (
    WebUIActionRequest,
    WebUIResponse,
    error_response,
    success_response,
)
from ..protocol_base import (
    WebUIErrorCode,
    WebUIProtocolError,
    new_debug_id,
    validate_json_value,
)
from ..state.guard import ValidatedStateGuard
from .guard import (
    StateGuardValidator,
    validate_plugin_action_guard,
)
from .resource_scope import WebUIActionResourceScope

_WEBUI_REGISTRY_NAMESPACE = shared_namespace("webui")
_WEBUI_REGISTRY_NAME = "action_registry"
_ACTION_NAME_RE = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
_RESERVED_PREFIXES = ("blender.", "nexus.", "webui.", "runtime.")
NEXUS_WEB_ACTION_PLUGIN_CALL = "nexus_web.action.plugin.call"
NEXUS_WEB_RESOURCE_WRITE = "nexus_web.resource.write"
# Plugin action handlers are user callback code: convert Exception subclasses to
# handler_failed, but let BaseException control-flow interrupts propagate.
_USER_ACTION_EXCEPTIONS: Final[tuple[type[Exception], ...]] = (Exception,)


class _ContextManagerLike(Protocol):
    def __enter__(self) -> object: ...

    def __exit__(
        self,
        typ: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...


WebUIActionContext = WebBridgeContext
WebUIActionHandler = Callable[[WebJSONValue, WebUIActionContext], WebJSONValue]


@dataclass(slots=True)
class _RegisteredAction:
    client_context: WebClientContextLike
    handler: WebUIActionHandler
    invalidates: tuple[str, ...]
    permissions: tuple[str, ...]
    allowed_state_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WebUIActionDispatchResult:
    response: WebUIResponse
    invalidates: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WebUIActionDispatchContext:
    """Identity and runtime context for one WebUI action dispatch."""

    plugin_id: str
    client_key: str
    session_id: str
    document_id: str
    surface_id: str | None
    window_key: str | None
    origin: str
    browser_state_key: str = ""
    connection_epoch: int = 1


def dispatch_webui_action(
    *,
    context: WebUIActionDispatchContext,
    request: WebUIActionRequest,
    validate_state_guard: StateGuardValidator | None = None,
) -> WebUIActionDispatchResult:
    """Dispatch a validated action request to the plugin registry."""

    if request.session_id != context.session_id or request.document_id != context.document_id:
        return WebUIActionDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=context.session_id,
                document_id=context.document_id,
                channel="action",
                method="action.call",
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI request target is no longer current.",
            )
        )
    scope_key = client_scope_key(context.plugin_id, context.client_key)
    budget_error = reserve_request(
        webui_request_budget_store(),
        scope_key=scope_key,
        session_id=context.session_id,
        document_id=context.document_id,
    )
    if budget_error is not None:
        return WebUIActionDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=context.session_id,
                document_id=context.document_id,
                channel="action",
                method="action.call",
                code=budget_error,
                message="WebUI request budget exceeded.",
            )
        )
    try:
        return _dispatch_reserved_action(
            context=context,
            scope_key=scope_key,
            request=request,
            validate_state_guard=validate_state_guard,
        )
    finally:
        release_request(
            webui_request_budget_store(),
            scope_key=scope_key,
            session_id=context.session_id,
            document_id=context.document_id,
        )


def discard_webui_request_budgets(
    *,
    plugin_id: str,
    client_key: str,
    session_id: str,
    document_id: str | None = None,
) -> None:
    """Discard request budgets owned by a WebUI document or session."""

    discard_request_budgets(
        webui_request_budget_store(),
        scope_key=client_scope_key(plugin_id, client_key),
        session_id=session_id,
        document_id=document_id,
    )


def _dispatch_reserved_action(
    *,
    context: WebUIActionDispatchContext,
    scope_key: str,
    request: WebUIActionRequest,
    validate_state_guard: StateGuardValidator | None,
) -> WebUIActionDispatchResult:
    raw_actions = _store_section("actions").get(scope_key)
    actions = cast(dict[str, _RegisteredAction], raw_actions) if isinstance(raw_actions, dict) else {}
    action = actions.get(request.name)
    if not _is_registered_action(action):
        return _not_found_response(request=request, session_id=context.session_id, document_id=context.document_id)
    # Return not_found so a plugin cannot enumerate another scope's registry.
    if action.client_context.scope_key != scope_key or action.client_context.plugin_id != context.plugin_id:
        return _not_found_response(request=request, session_id=context.session_id, document_id=context.document_id)
    try:
        state_guard = validate_plugin_action_guard(
            payload=request.payload,
            allowed_state_keys=action.allowed_state_keys,
            validate_state_guard=validate_state_guard,
            require_guarded_target=NEXUS_WEB_RESOURCE_WRITE in action.permissions,
        )
    except WebUIProtocolError as exc:
        return _action_error_result(
            request=request,
            session_id=context.session_id,
            document_id=context.document_id,
            exc=exc,
        )
    # first check -- fail fast before building the context object so we don't
    # hand a live context to a handler whose scope has already closed.
    try:
        action.client_context.require_active(operation=f"dispatch WebUI action '{request.name}'")
    except RuntimeError:
        return _action_error_result(
            request=request,
            session_id=context.session_id,
            document_id=context.document_id,
            exc=WebUIProtocolError(
                WebUIErrorCode.SESSION_CLOSED,
                "WebUI action context is no longer active.",
            ),
        )
    return _execute_registered_action(
        action=action,
        context=context,
        request=request,
        state_guard=state_guard,
    )


def _execute_registered_action(
    *,
    action: _RegisteredAction,
    context: WebUIActionDispatchContext,
    request: WebUIActionRequest,
    state_guard: ValidatedStateGuard | None,
) -> WebUIActionDispatchResult:
    resource_scope = WebUIActionResourceScope(
        plugin_id=context.plugin_id,
        client_key=context.client_key,
        session_id=context.session_id,
        document_id=context.document_id,
        surface_id=context.surface_id,
        browser_state_key=context.browser_state_key,
        connection_epoch=context.connection_epoch,
        window_key=context.window_key,
        allow_take=NEXUS_WEB_RESOURCE_WRITE in action.permissions,
    )
    handler_context = WebUIActionContext(
        origin=context.origin,
        window_key=context.window_key,
        resource=resource_scope,
    )
    try:
        # second check -- the scope may have been torn down between the two
        # require_active calls; re-check under the handler try/except so any
        # RuntimeError is caught and converted to a session_closed response.
        action.client_context.require_active(operation=f"execute WebUI action '{request.name}'")
        with _bind_client_context(action.client_context):
            result = action.handler(cast(WebJSONValue, validate_json_value(request.payload)), handler_context)
        return WebUIActionDispatchResult(
            success_response(
                request_id=request.request_id,
                session_id=request.session_id,
                document_id=request.document_id,
                channel="action",
                method="action.call",
                result=result,
            ),
            invalidates=action.invalidates,
        )
    except WebUIProtocolError as exc:
        return WebUIActionDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=context.session_id,
                document_id=context.document_id,
                channel="action",
                method="action.call",
                code=exc.code,
                message=exc.message,
            )
        )
    except _USER_ACTION_EXCEPTIONS as exc:
        return _handler_failed_response(
            request=request,
            session_id=context.session_id,
            document_id=context.document_id,
            exc=exc,
        )
    finally:
        resource_scope.cleanup()


def _handler_failed_response(
    *,
    request: WebUIActionRequest,
    session_id: str,
    document_id: str,
    exc: BaseException,
) -> WebUIActionDispatchResult:
    debug_id = new_debug_id()
    ignore_exception(
        "WebUIBridge",
        exc,
        f"action handler failed ({debug_id})",
        throttle_key=f"WebUIBridge:handler:{request.name}",
    )
    return WebUIActionDispatchResult(
        error_response(
            request_id=request.request_id,
            session_id=session_id,
            document_id=document_id,
            channel="action",
            method="action.call",
            code=WebUIErrorCode.HANDLER_FAILED,
            message="WebUI action handler failed.",
            debug_id=debug_id,
        )
    )


def _action_error_result(
    *,
    request: WebUIActionRequest,
    session_id: str,
    document_id: str,
    exc: WebUIProtocolError,
) -> WebUIActionDispatchResult:
    return WebUIActionDispatchResult(
        error_response(
            request_id=request.request_id,
            session_id=session_id,
            document_id=document_id,
            channel="action",
            method="action.call",
            code=exc.code,
            message=exc.message,
        )
    )


def _not_found_response(
    *,
    request: WebUIActionRequest,
    session_id: str,
    document_id: str,
) -> WebUIActionDispatchResult:
    return WebUIActionDispatchResult(
        error_response(
            request_id=request.request_id,
            session_id=session_id,
            document_id=document_id,
            channel="action",
            method="action.call",
            code=WebUIErrorCode.ACTION_NOT_FOUND,
            message="WebUI action is not registered.",
        )
    )


def validate_webui_action_name(name: str) -> str:
    value = str(name).strip()
    if not _ACTION_NAME_RE.fullmatch(value):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action name is invalid.")
    if value.startswith(_RESERVED_PREFIXES):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action name uses a reserved prefix.")
    return value


def validate_webui_state_invalidations(keys: tuple[str, ...]) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw_key in keys:
        value = str(raw_key).strip()
        if not _ACTION_NAME_RE.fullmatch(value) or not value.startswith("plugin."):
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action invalidates state key is invalid.")
        normalized.append(value)
    return tuple(dict.fromkeys(normalized))


def _store() -> dict[str, object]:
    raw = get_or_create_owned_state(
        namespace=_WEBUI_REGISTRY_NAMESPACE,
        name=_WEBUI_REGISTRY_NAME,
        state_kind="runtime.webui.action_registry",
        state_abi=1,
        factory=_new_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError("WebUI registry shared slot is not a dict.")


def _store_section(name: str) -> dict[str, object]:
    section = _store().setdefault(name, {})
    if isinstance(section, dict):
        return cast(dict[str, object], section)
    raise RuntimeError(f"WebUI registry section {name!r} is not a dict.")


def _new_store() -> object:
    return {
        "actions": {},
        "bridges": {},
    }


def actions_for_webui_client(scope_key: str) -> dict[str, _RegisteredAction]:
    actions = _store_section("actions").setdefault(scope_key, {})
    if isinstance(actions, dict):
        return cast(dict[str, _RegisteredAction], actions)
    raise RuntimeError("WebUI action registry entry is not a dict.")


def webui_cleanup_key() -> str:
    return "webui_action_bridge"


def _is_registered_action(value: object) -> TypeGuard[_RegisteredAction]:
    return isinstance(value, _RegisteredAction)


def _bind_client_context(client_context: WebClientContextLike) -> _ContextManagerLike:
    return bind_client_context(client_context)


__all__ = [
    "WebUIActionContext",
    "WebUIActionDispatchContext",
    "WebUIActionDispatchResult",
    "WebUIActionHandler",
    "NEXUS_WEB_ACTION_PLUGIN_CALL",
    "NEXUS_WEB_RESOURCE_WRITE",
    "discard_webui_request_budgets",
    "dispatch_webui_action",
]
