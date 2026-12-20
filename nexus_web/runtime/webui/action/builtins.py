"""Host-owned WebUI action registry for trusted builtin actions."""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
from typing import TypeGuard, cast

from ....contracts.client_context import client_scope_key
from ....contracts.errors import ignore_exception
from ....contracts.json import JSONValue
from ....identity.resolution import shared_namespace
from ....sharing import get_or_create_owned_state
from ..budget import release_request, reserve_request, webui_request_budget_store
from ..protocol import WebUIActionRequest, WebUIResponse, error_response, success_response
from ..protocol_base import WebUIErrorCode, WebUIProtocolError, new_debug_id, validate_json_value
from ..state.guard import ValidatedStateGuard

_WEBUI_BUILTIN_ACTION_NAMESPACE = shared_namespace("webui")
_WEBUI_BUILTIN_ACTION_REGISTRY_NAME = "builtin_action_registry"
_BUILTIN_ACTION_NAME_RE = re.compile(r"^blender\.[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
_BUILTIN_ACTION_EXCEPTIONS: tuple[type[Exception], ...] = (Exception,)

StateGuardValidator = Callable[[JSONValue, tuple[str, ...]], ValidatedStateGuard]
BuiltinActionHandler = Callable[[JSONValue, "BuiltinActionContext"], JSONValue | Callable[[], JSONValue]]


@dataclass(frozen=True, slots=True)
class BuiltinActionContext:
    """Trusted context passed to one host-owned WebUI action."""

    plugin_id: str
    client_key: str
    session_id: str
    document_id: str
    surface_id: str | None
    window_key: str | None
    origin: str
    state_guard: ValidatedStateGuard


@dataclass(frozen=True, slots=True)
class BuiltinActionDispatchResult:
    response: WebUIResponse
    invalidates: tuple[str, ...] = ()


_pending_actions: dict[Future[BuiltinActionDispatchResult], tuple[str, Callable[[], BuiltinActionDispatchResult]]] = {}


def flush_pending_builtin_actions() -> None:
    """Run guarded Blender writes from the host's main-thread timer."""
    for future in tuple(_pending_actions):
        pending = _pending_actions.pop(future, None)
        if pending is not None and future.set_running_or_notify_cancel():
            _, execute = pending
            future.set_result(execute())


@dataclass(frozen=True, slots=True)
class RegisteredBuiltinAction:
    name: str
    handler: BuiltinActionHandler
    invalidates: tuple[str, ...]
    allowed_state_keys: tuple[str, ...]


def register_builtin_webui_action(
    *,
    name: str,
    handler: BuiltinActionHandler,
    invalidates: tuple[str, ...],
    allowed_state_keys: tuple[str, ...],
    replace_existing: bool = False,
) -> RegisteredBuiltinAction:
    """Register one host-owned builtin WebUI action."""

    action_name = _validate_builtin_action_name(name)
    invalidated_state_keys = _normalize_nonempty_tokens(invalidates, label="invalidation")
    guard_state_keys = _normalize_nonempty_tokens(allowed_state_keys, label="state guard")
    actions = _builtin_actions()
    if action_name in actions and not replace_existing:
        raise WebUIProtocolError(
            WebUIErrorCode.DUPLICATE_REGISTRATION,
            f"WebUI builtin action is already registered: {action_name}.",
        )
    action = RegisteredBuiltinAction(
        name=action_name,
        handler=handler,
        invalidates=invalidated_state_keys,
        allowed_state_keys=guard_state_keys,
    )
    actions[action_name] = action
    return action


def discard_pending_builtin_actions(session_id: str | None = None) -> None:
    for future, (owner, _) in tuple(_pending_actions.items()):
        if session_id is None or session_id == owner:
            _pending_actions.pop(future, None)
            future.cancel()


def discard_builtin_webui_actions() -> None:
    """Discard every host-owned builtin WebUI action."""

    discard_pending_builtin_actions()
    _store()["builtin_actions"] = {}


def dispatch_builtin_webui_action(
    *,
    plugin_id: str,
    client_key: str,
    session_id: str,
    document_id: str,
    surface_id: str | None,
    window_key: str | None,
    origin: str,
    request: WebUIActionRequest,
    validate_state_guard: StateGuardValidator,
) -> BuiltinActionDispatchResult | Future[BuiltinActionDispatchResult] | None:
    """Dispatch a builtin action, or return ``None`` when the name is not builtin."""

    action = _builtin_actions().get(request.name)
    if not _is_registered_builtin_action(action):
        return None
    scope_key = client_scope_key(plugin_id, client_key)
    budgets = webui_request_budget_store()
    budget_error = reserve_request(
        budgets,
        scope_key=scope_key,
        session_id=session_id,
        document_id=document_id,
    )
    if budget_error is not None:
        return BuiltinActionDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=session_id,
                document_id=document_id,
                channel="action",
                method="action.call",
                code=budget_error,
                message="WebUI request budget exceeded.",
            )
        )
    release = partial(
        release_request,
        budgets,
        scope_key=scope_key,
        session_id=session_id,
        document_id=document_id,
    )
    try:
        state_guard = validate_state_guard(request.payload, action.allowed_state_keys)
        result = action.handler(
            validate_json_value(request.payload),
            BuiltinActionContext(
                plugin_id=plugin_id,
                client_key=client_key,
                session_id=session_id,
                document_id=document_id,
                surface_id=surface_id,
                window_key=window_key,
                origin=origin,
                state_guard=state_guard,
            ),
        )
        if not callable(result):
            response = _action_success(request, result, action.invalidates)
            release()
            return response
    except WebUIProtocolError as exc:
        release()
        return _action_error(request, exc)
    except _BUILTIN_ACTION_EXCEPTIONS as exc:
        release()
        return _handler_failed_response(request, exc)

    def run() -> BuiltinActionDispatchResult:
        try:
            validate_state_guard(request.payload, action.allowed_state_keys)
            return _action_success(request, result(), action.invalidates)
        except WebUIProtocolError as exc:
            return _action_error(request, exc)
        except _BUILTIN_ACTION_EXCEPTIONS as exc:
            return _handler_failed_response(request, exc)

    future: Future[BuiltinActionDispatchResult] = Future()
    future.add_done_callback(lambda _done: release())
    _pending_actions[future] = (session_id, run)
    return future


def _action_success(
    request: WebUIActionRequest, result: JSONValue, invalidates: tuple[str, ...]
) -> BuiltinActionDispatchResult:
    return BuiltinActionDispatchResult(
        success_response(
            request_id=request.request_id,
            session_id=request.session_id,
            document_id=request.document_id,
            channel="action",
            method="action.call",
            result=result,
        ),
        invalidates=invalidates,
    )


def _action_error(request: WebUIActionRequest, error: WebUIProtocolError) -> BuiltinActionDispatchResult:
    return BuiltinActionDispatchResult(
        error_response(
            request_id=request.request_id,
            session_id=request.session_id,
            document_id=request.document_id,
            channel="action",
            method="action.call",
            code=error.code,
            message=error.message,
        )
    )


def _handler_failed_response(request: WebUIActionRequest, exc: BaseException) -> BuiltinActionDispatchResult:
    debug_id = new_debug_id()
    ignore_exception(
        "WebUIBridge",
        exc,
        f"builtin action handler failed ({debug_id})",
        throttle_key=f"WebUIBridge:builtin_action:{request.name}",
    )
    return BuiltinActionDispatchResult(
        error_response(
            request_id=request.request_id,
            session_id=request.session_id,
            document_id=request.document_id,
            channel="action",
            method="action.call",
            code=WebUIErrorCode.HANDLER_FAILED,
            message="WebUI builtin action handler failed.",
            debug_id=debug_id,
        )
    )


def _validate_builtin_action_name(name: str) -> str:
    value = str(name).strip()
    if not _BUILTIN_ACTION_NAME_RE.fullmatch(value):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI builtin action name is invalid.")
    return value


def _normalize_nonempty_tokens(values: tuple[str, ...], *, label: str) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw_value in values:
        value = str(raw_value).strip()
        if not value:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI builtin action {label} is invalid.")
        normalized.append(value)
    return tuple(dict.fromkeys(normalized))


def _store() -> dict[str, object]:
    raw = get_or_create_owned_state(
        namespace=_WEBUI_BUILTIN_ACTION_NAMESPACE,
        name=_WEBUI_BUILTIN_ACTION_REGISTRY_NAME,
        state_kind="runtime.webui.builtin_actions",
        state_abi=1,
        factory=_new_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError("WebUI builtin action registry shared slot is not a dict.")


def _new_store() -> object:
    return {"builtin_actions": {}}


def _builtin_actions() -> dict[str, RegisteredBuiltinAction]:
    actions = _store().setdefault("builtin_actions", {})
    if isinstance(actions, dict):
        return cast(dict[str, RegisteredBuiltinAction], actions)
    raise RuntimeError("WebUI builtin action registry entry is not a dict.")


def _is_registered_builtin_action(value: object) -> TypeGuard[RegisteredBuiltinAction]:
    return isinstance(value, RegisteredBuiltinAction)


__all__ = [
    "BuiltinActionContext",
    "BuiltinActionDispatchResult",
    "BuiltinActionHandler",
    "RegisteredBuiltinAction",
    "StateGuardValidator",
    "discard_builtin_webui_actions",
    "dispatch_builtin_webui_action",
    "register_builtin_webui_action",
]
