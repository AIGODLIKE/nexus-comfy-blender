"""Owner-local Host/runtime endpoint used by the process provider registry."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

from ..contracts.browser import WebBrowserOperation, WebBrowserOperationKind
from ..contracts.errors import RECOVERABLE_EXCEPTIONS, WebSessionError, WebSessionErrorCode
from ..contracts.provider import PROVIDER_ENDPOINT_ABI, PROVIDER_HAS_NATIVE_RESPONSIBILITIES_OPERATION
from ..contracts.session import _INACTIVE_SESSION_STATUSES
from ..contracts.source import WebWindowSourcePlan
from ..contracts.window import (
    WebAreaTarget,
    WebBackingPixelSize,
    WebViewportSize,
    WebWindowPlacement,
    WebWindowRect,
    WebWindowSize,
    WebWindowSpec,
)
from . import local_clients as _local_clients
from .codec import decode_neutral, encode_error, encode_neutral
from .hooks import ProviderEndpoint, ProviderEnvelope
from .host_lifecycle import activate_local_host, deactivate_local_host
from .payload_validation import (
    client_instance_id as _client_instance_id,
)
from .payload_validation import (
    optional_position as _optional_position,
)
from .payload_validation import (
    optional_root as _optional_root,
)
from .payload_validation import (
    payload_dict as _payload_dict,
)
from .payload_validation import (
    required_bool as _required_bool,
)
from .payload_validation import (
    required_float as _required_float,
)
from .payload_validation import (
    required_text as _required_text,
)
from .payload_validation import (
    required_type as _required_type,
)

if TYPE_CHECKING:
    from ..host import WebHostAreaKey, WebHostPlacementRect

_OWNER_MAINTENANCE_OPERATIONS = frozenset(
    {
        "diagnostics_latest_error",
        "host_input_release",
        "windows_symbols_clear_pdb_dir",
        "windows_symbols_clear_state",
        "windows_symbols_remember_pdb_dir",
        "windows_symbols_resolve",
    }
)

_CLIENT_OPERATIONS = frozenset(
    {
        "client_dispose",
        "client_initialize",
        "client_runtime_required",
    }
)

_PROVIDER_OPERATIONS = (
    _OWNER_MAINTENANCE_OPERATIONS
    | _CLIENT_OPERATIONS
    | frozenset(
        {
            "availability_probe",
            "availability_refresh",
            "drag_begin",
            "drag_state",
            "drag_cancel",
            "browser_client_operation",
            "bridge_action_register",
            "bridge_action_remove",
            "bridge_dispose",
            "bridge_event_emit",
            "bridge_resource_bytes",
            "bridge_resource_file",
            "bridge_resource_image",
            "bridge_resource_mesh",
            "bridge_resource_ref",
            "bridge_state_invalidate",
            "bridge_state_register",
            "bridge_state_remove",
            "helper_start",
            "helper_status",
            "helper_stop",
            "helper_teardown",
            PROVIDER_HAS_NATIVE_RESPONSIBILITIES_OPERATION,
            "runtime_draw",
            "runtime_draw_diagnostics",
            "runtime_session_close",
            "runtime_session_summary",
            "runtime_session_update_geometry",
            "runtime_session_set_scale_multiplier",
            "runtime_session_set_position",
            "source_clear",
            "source_create",
            "source_plan",
            "window_close",
            "window_close_group",
            "window_open",
            "window_open_targets",
            "window_exists",
            "window_set_layout",
            "window_visibility",
        }
    )
)


def build_local_endpoint() -> ProviderEndpoint:
    """Build the structurally validated endpoint published by this copy."""

    return ProviderEndpoint(
        endpoint_abi=PROVIDER_ENDPOINT_ABI,
        invoke=_invoke_local_provider,
        activate_host=activate_local_host,
        deactivate_host=deactivate_local_host,
        cleanup_owner=_cleanup_local_owner,
        has_client_resources=_local_owner_has_client_resources,
    )


def _cleanup_local_owner(client_instance_id: str | None, transition_token: str | None) -> None:
    from ..sharing.owner_state import bind_transition_access

    with bind_transition_access(transition_token):
        from ..app import dispose_local_clients_for_provider

        dispose_local_clients_for_provider(client_instance_id=client_instance_id)
        if client_instance_id is None:
            _local_clients.dispose_all_provider_clients()
        else:
            _local_clients.dispose_provider_client(client_instance_id)


def _local_owner_has_client_resources() -> bool:
    from ..app import has_local_provider_clients
    from ..host.resource_io.operations import has_pending_resource_operation_responsibilities

    return (
        has_local_provider_clients()
        or _local_clients.has_provider_clients()
        or has_pending_resource_operation_responsibilities()
    )


def _local_owner_has_native_responsibilities() -> bool:
    from ..host.resource_io.operations import has_pending_native_resource_operations

    return has_pending_native_resource_operations()


def _invoke_local_provider(operation: str, payload: object) -> ProviderEnvelope:
    if operation not in _PROVIDER_OPERATIONS:
        return "error", encode_error(RuntimeError(f"Unsupported Nexus Web provider operation: {operation}."))
    try:
        result = _dispatch_local_operation(operation, decode_neutral(payload))
        return "ok", encode_neutral(result)
    except RECOVERABLE_EXCEPTIONS as exc:
        error = exc if isinstance(exc, RuntimeError) else RuntimeError(str(exc))
        return "error", encode_error(error)


def _dispatch_local_operation(operation: str, payload: object) -> object:
    if operation == PROVIDER_HAS_NATIVE_RESPONSIBILITIES_OPERATION:
        return _local_owner_has_native_responsibilities()
    if operation in _OWNER_MAINTENANCE_OPERATIONS:
        return _dispatch_owner_maintenance(operation, payload)
    if operation.startswith("availability_"):
        return _dispatch_availability(operation)
    if operation.startswith("helper_"):
        return _dispatch_helper(operation)
    if operation.startswith("browser_"):
        return _dispatch_browser(payload)
    if operation.startswith("window_"):
        return _dispatch_window(operation, payload)
    if operation.startswith("runtime_"):
        return _dispatch_runtime(operation, payload)
    if operation.startswith("source_"):
        return _dispatch_source(operation, payload)
    if operation in _CLIENT_OPERATIONS:
        _dispatch_client(operation, payload)
        return None
    if operation.startswith("bridge_"):
        return _local_clients.dispatch_bridge(operation, payload)
    if operation.startswith("drag_"):
        from .drag import dispatch_drag

        return dispatch_drag(operation, payload)
    raise RuntimeError(f"Unsupported Nexus Web provider operation: {operation}.")


def _require_empty_payload(payload: object, operation: str) -> None:
    if payload != ():
        raise RuntimeError(f"Nexus Web {operation} payload must be empty.")


def _dispatch_owner_maintenance(operation: str, payload: object) -> object:
    if operation == "diagnostics_latest_error":
        return _dispatch_latest_error(payload)
    if operation == "host_input_release":
        _dispatch_host_input_release(payload)
        return None
    return _dispatch_windows_symbols(operation, payload)


def _dispatch_client(operation: str, payload: object) -> None:
    if operation == "client_initialize":
        _local_clients.initialize_provider_client(payload)
        return
    instance_id = _client_instance_id(payload)
    if operation == "client_runtime_required":
        _local_clients.require_provider_client(instance_id)
        from ..host.lifecycle.activation import notify_web_host_downloader_client_bound

        notify_web_host_downloader_client_bound()
        return
    _local_clients.dispose_provider_client(instance_id)


def _dispatch_latest_error(payload: object) -> str | None:
    _require_empty_payload(payload, "diagnostics_latest_error")
    from ..error_reporter import latest_user_facing_error

    return latest_user_facing_error()


def _dispatch_host_input_release(payload: object) -> None:
    _require_empty_payload(payload, "host_input_release")
    from ..host.input.cleanup import deactivate_all_web_host_input

    deactivate_all_web_host_input()


def _dispatch_windows_symbols(operation: str, payload: object) -> object:
    from ..native.symbols import (
        clear_selected_pdb_dir,
        clear_windows_blender_symbol_resolution_state,
        probe_windows_blender_symbol_resolution,
        remember_selected_pdb_dir,
    )

    if operation == "windows_symbols_remember_pdb_dir":
        data = _payload_dict(payload)
        return str(remember_selected_pdb_dir(_required_text(data, "path")))
    if operation == "windows_symbols_clear_pdb_dir":
        _require_empty_payload(payload, operation)
        return clear_selected_pdb_dir()
    if operation == "windows_symbols_clear_state":
        _require_empty_payload(payload, operation)
        clear_windows_blender_symbol_resolution_state()
        return None
    if operation == "windows_symbols_resolve":
        data = _payload_dict(payload)
        probe_windows_blender_symbol_resolution(
            Path(__file__).resolve().parents[1],
            force=_required_bool(data, "force"),
            manual=True,
        )
        return None
    raise RuntimeError(f"Unsupported Nexus Web Windows symbols operation: {operation}.")


def _dispatch_availability(operation: str) -> object:
    from .. import availability

    if operation == "availability_refresh":
        return availability.refresh_local_web_runtime_availability()
    return availability._probe_local_web_runtime_availability()


def _dispatch_helper(operation: str) -> object:
    from ..runtime.gateway import helper

    if operation == "helper_status":
        return helper.get_helper_status()
    if operation == "helper_start":
        return helper.start_helper()
    if operation == "helper_teardown":
        return helper.teardown()
    if operation == "helper_stop":
        from ..host.lifecycle.actions import stop_web_runtime_helper_manually

        return stop_web_runtime_helper_manually()
    raise RuntimeError(f"Unsupported Nexus Web helper operation: {operation}.")


def _dispatch_browser(payload: object) -> object:
    data = _payload_dict(payload)
    client_key = _required_text(data, "client_key")
    request = data.get("operation")
    if not isinstance(request, WebBrowserOperation):
        raise RuntimeError("Nexus Web browser client operation is invalid.")
    from ..host import get_web_window_registry

    record = get_web_window_registry().get(plugin_id=request.plugin_id, window_key=request.window_key)
    if record is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_NOT_REGISTERED,
            f"WebWindow is not registered: {request.plugin_id}/{request.window_key}.",
        )
    if record.client_key != client_key:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_CLIENT_MISMATCH,
            f"WebWindow belongs to another Nexus Web client: {request.plugin_id}/{request.window_key}.",
        )
    from ..host.window.browser import dispatch_web_host_browser_operation

    if "translation" in data:
        from ..runtime.gateway.sessions import page_translation

        if request.kind != WebBrowserOperationKind.STATE:
            raise RuntimeError("Page translation requires a window state lookup.")
        session = dispatch_web_host_browser_operation(request)
        if session.client_key != client_key:
            raise RuntimeError("Page translation requires the current window owner.")
        return page_translation(session, _payload_dict(data["translation"]))
    return dispatch_web_host_browser_operation(request)


def _edge_resize_intent(data: dict[str, object]) -> bool:
    # Legacy callers sent resizable=True by default without supporting gestures.
    if "edge_resize" not in data:
        return False
    enabled = _required_bool(data, "edge_resize")
    spec = _required_type(data, "spec", WebWindowSpec)
    declared = spec.size.resizable
    if type(declared) is not bool or enabled != declared:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE, "Window edge resize intent must match its size declaration."
        )
    return enabled


def _dispatch_window(operation: str, payload: object) -> object:
    from .. import windowing

    if operation == "window_visibility":
        from .drag import dispatch_visibility

        return dispatch_visibility(payload)
    data = _payload_dict(payload)
    if operation in {"window_open", "window_open_targets"}:
        return _dispatch_window_open(operation, data)
    if operation == "window_close":
        plugin_id = _required_text(data, "plugin_id")
        client_key = _required_text(data, "client_key")
        window_key = _required_text(data, "window_key")
        _require_window_owner_if_present(plugin_id=plugin_id, client_key=client_key, window_key=window_key)
        return windowing._close_window_local(
            plugin_id=plugin_id,
            window_key=window_key,
            reason=_required_text(data, "reason"),
        )
    if operation == "window_close_group":
        return windowing._close_windows_local(
            plugin_id=_required_text(data, "plugin_id"),
            client_key=_required_text(data, "client_key"),
            logical_window_key=_required_text(data, "logical_window_key"),
            reason=_required_text(data, "reason"),
        )
    if operation == "window_set_layout":
        return _dispatch_window_set_layout(data)
    return _dispatch_window_query(operation, data)


def _dispatch_window_open(operation: str, data: dict[str, object]) -> object:
    from .. import windowing

    plugin_id = _required_text(data, "plugin_id")
    client_key = _required_text(data, "client_key")
    window_key = _required_text(data, "window_key")
    scale_multiplier = _required_float(data, "display_scale_multiplier") if "display_scale_multiplier" in data else 1.0
    if operation == "window_open":
        _require_window_owner_if_present(plugin_id=plugin_id, client_key=client_key, window_key=window_key)
        return windowing._open_window_local(
            windowing.WebWindowOpenOptions(
                logical_window_key=None,
                plugin_id=plugin_id,
                client_key=client_key,
                window_key=window_key,
                spec=_required_type(data, "spec", WebWindowSpec),
                edge_resize=_edge_resize_intent(data),
                default_root=_optional_root(data.get("default_root")),
                area_key=cast("WebHostAreaKey | tuple[int, int] | None", data.get("area_key")),
                container_rect=cast(
                    "WebHostPlacementRect | tuple[float, float, float, float] | None", data.get("container_rect")
                ),
                replace_existing=_required_bool(data, "replace_existing"),
                display_scale_multiplier=scale_multiplier,
            )
        )
    return windowing._open_window_targets_local(
        windowing.WebWindowOpenOptions(
            plugin_id=plugin_id,
            client_key=client_key,
            logical_window_key=None,
            window_key=window_key,
            spec=_required_type(data, "spec", WebWindowSpec),
            edge_resize=_edge_resize_intent(data),
            default_root=_optional_root(data.get("default_root")),
            replace_existing=_required_bool(data, "replace_existing"),
            display_scale_multiplier=scale_multiplier,
        ),
        target=_required_type(data, "target", WebAreaTarget),
    )


def _dispatch_window_set_layout(data: dict[str, object]) -> object:
    from ..host.window.layout_update import update_web_window_layout

    raw_size = data.get("size")
    size: WebWindowSize | tuple[int, int] | None
    if raw_size is None:
        size = None
    elif isinstance(raw_size, WebWindowSize):
        size = raw_size
    elif isinstance(raw_size, tuple) and len(cast(tuple[object, ...], raw_size)) == 2:
        size = cast(tuple[int, int], raw_size)
    else:
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, "Nexus Web window layout size is invalid.")
    raw_placement = data.get("placement")
    placement = None if raw_placement is None else _required_type(data, "placement", WebWindowPlacement)
    raw_edge = data.get("edge_resize")
    edge_resize = None if raw_edge is None else _required_bool(data, "edge_resize")
    return update_web_window_layout(
        plugin_id=_required_text(data, "plugin_id"),
        client_key=_required_text(data, "client_key"),
        window_key=_required_text(data, "window_key"),
        size=size,
        placement=placement,
        edge_resize=edge_resize,
    )


def _require_window_owner_if_present(*, plugin_id: str, client_key: str, window_key: str) -> None:
    from ..host import get_web_window_registry

    record = get_web_window_registry().get(plugin_id=plugin_id, window_key=window_key)
    if record is not None and record.client_key != client_key:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_CLIENT_MISMATCH,
            f"WebWindow belongs to another Nexus Web client: {plugin_id}/{window_key}.",
        )


def _dispatch_window_query(operation: str, data: dict[str, object]) -> object:
    from ..host import get_web_window_registry

    plugin_id = _required_text(data, "plugin_id")
    if operation == "window_exists":
        return (
            get_web_window_registry().get(
                plugin_id=plugin_id,
                window_key=_required_text(data, "window_key"),
            )
            is not None
        )
    raise RuntimeError(f"Unsupported Nexus Web window operation: {operation}.")


def _dispatch_runtime(operation: str, payload: object) -> object:
    from ..runtime.gateway import sessions

    data = {} if payload == () else _payload_dict(payload)
    if operation == "runtime_session_summary":
        return sessions.get_session_summary()
    if operation == "runtime_draw_diagnostics":
        return sessions.get_draw_diagnostics()
    if operation == "runtime_draw":
        return sessions.draw_visible_sessions()
    session_id = _required_text(data, "session_id")
    if operation == "runtime_session_close":
        return sessions.close_session(session_id)
    if operation == "runtime_session_set_scale_multiplier":
        from ..host import get_web_window_registry
        from ..host.window.display_scale import set_web_window_scale_multiplier

        set_web_window_scale_multiplier(
            registry=get_web_window_registry(),
            session_id=session_id,
            multiplier=_required_float(data, "multiplier"),
        )
        return None
    if operation in {"runtime_session_update_geometry", "runtime_session_set_position"}:
        return _dispatch_runtime_geometry(operation, data, session_id=session_id)
    raise RuntimeError(f"Unsupported Nexus Web runtime operation: {operation}.")


def _dispatch_runtime_geometry(operation: str, data: dict[str, object], *, session_id: str) -> object:
    from ..host import get_web_window_registry
    from ..runtime.gateway import sessions

    manual_position = _optional_position(data.get("manual_position"))
    position_only = operation == "runtime_session_set_position"
    if position_only:
        if manual_position is None:
            raise RuntimeError("Nexus Web session position is required.")
        current = sessions.get_session(session_id)
        if current is None:
            raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web session was not found.")
        rect = WebWindowRect(
            x=round(manual_position[0]),
            y=round(manual_position[1]),
            width=current.pixel_size.width,
            height=current.pixel_size.height,
        )
        viewport, pixel_size, scale_factor = current.css_viewport_size, current.pixel_size, current.scale_factor
    else:
        rect = _required_type(data, "rect", WebWindowRect)
        viewport = _required_type(data, "css_viewport_size", WebViewportSize)
        pixel_size = _required_type(data, "pixel_size", WebBackingPixelSize)
        scale_factor = _required_float(data, "scale_factor")
    result = sessions.update_visible_session_geometry(
        session_id, rect=rect, css_viewport_size=viewport, pixel_size=pixel_size, scale_factor=scale_factor
    )
    if result.window_key is not None and result.status not in _INACTIVE_SESSION_STATUSES:
        get_web_window_registry().update_geometry(
            plugin_id=result.plugin_id,
            window_key=result.window_key,
            rect=result.rect,
            viewport=result.css_viewport_size,
            pixel_size=result.pixel_size,
            scale_factor=result.scale_factor,
            manual_position=manual_position,
            # Fixed geometry remains an explicit internal contract. Position-only
            # requests preserve automatic scaling and never submit stale sizes.
            auto_display_scale=None if position_only else False,
        )
    return result


def _dispatch_source(operation: str, payload: object) -> object:
    from ..runtime.gateway import source

    data = _payload_dict(payload)
    plugin_id = _required_text(data, "plugin_id")
    client_key = _required_text(data, "client_key")
    root_id = _required_text(data, "root_id")
    if operation == "source_clear":
        source.clear_window_source(plugin_id=plugin_id, client_key=client_key, root_id=root_id)
        return None
    default_root = _optional_root(data.get("default_root"))
    app = data.get("app")
    if operation == "source_plan":
        return source.create_window_source_plan(
            client_key=client_key,
            plugin_id=plugin_id,
            app=app,
            default_root=default_root,
            root_id=root_id,
        )
    if operation == "source_create":
        raw_plan = data.get("plan")
        plan = None if raw_plan is None else _required_type(data, "plan", WebWindowSourcePlan)
        return source.create_window_source(
            client_key=client_key,
            plugin_id=plugin_id,
            app=app,
            default_root=default_root,
            root_id=root_id,
            plan=plan,
        )
    raise RuntimeError(f"Unsupported Nexus Web source operation: {operation}.")


__all__ = ["build_local_endpoint"]
