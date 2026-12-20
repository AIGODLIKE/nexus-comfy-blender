"""Internal adapters from detailed runtime records to the small public facade."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NoReturn

from ._public_messages import public_error_message, public_runtime_reason, public_success_message, public_window_message
from .contracts.errors import PROVIDER_CANDIDATE_NOT_REGISTERED_MESSAGE, WebSessionError, WebSessionErrorCode
from .public import (
    WebErrorInfo,
    WebErrorKind,
    WebOperationError,
    WebRuntimeStatus,
    WebWindowCloseResult,
    WebWindowOpenResult,
    WebWindowState,
)

if TYPE_CHECKING:
    from .contracts.availability import WebRuntimeAvailability
    from .contracts.session import WebSessionInfo
    from .host import WebHostLifecycleResult
    from .host import WebWindowOpenResult as WebHostWindowOpenResult


_WINDOW_OPENING_STATUSES = frozenset(
    {
        "new",
        "checking",
        "starting_helper",
        "starting_slot",
        "waiting_create_ack",
        "waiting_first_frame",
    }
)
_WINDOW_PASSTHROUGH_STATUSES = frozenset({"running", "hidden", "closing", "closed", "error"})

_RUNTIME_STATUS_MAP: dict[str, str] = {
    "available": "available",
    "native_bridge_preparing": "preparing",
    "runtime_package_missing": "missing",
    "unsupported_platform": "unsupported",
    "unimplemented": "unsupported",
    "web_runtime_unavailable": "unavailable",
    "native_bridge_unavailable": "unavailable",
    "helper_unavailable": "unavailable",
}

_INVALID_INPUT_CODES = frozenset(
    {
        "invalid_browser_state",
        "invalid_browser_state_key",
        "invalid_dev_server_url",
        "invalid_draw_rect",
        "invalid_html_meta",
        "invalid_local_app",
        "invalid_local_resource",
        "invalid_message",
        "invalid_permission",
        "invalid_params",
        "invalid_query",
        "invalid_remote_page_url",
        "invalid_resource_root",
        "invalid_session_request",
        "invalid_size",
        "invalid_web_window_area_key",
        "invalid_web_window_container",
        "invalid_web_window_plan",
        "invalid_web_window_record",
        "invalid_window_key",
        "invalid_window_placement",
        "local_resource_not_file",
        "local_resource_outside_root",
        "payload_too_large",
        "serialization_failed",
        "unsupported_app_type",
        "unsupported_local_resource_scheme",
        "unsupported_source_kind",
    }
)
_NOT_FOUND_CODES = frozenset(
    {
        "local_resource_missing",
        "missing_local_root",
        "missing_resource_root",
        "resource_root_missing",
        "resource_root_not_directory",
        "resource_root_not_registered",
        "resource_not_available",
        "target_session_not_found",
        "action_not_found",
        "bridge_not_ready",
        "interaction_not_active",
        "session_closed",
        "state_not_found",
        "subscription_not_found",
        "web_window_not_registered",
        "web_window_session_missing",
    }
)
_ALREADY_EXISTS_CODES = frozenset(
    {
        "duplicate_registration",
        "duplicate_window",
        "interaction_conflict",
        "web_window_already_registered",
    }
)
_RESOURCE_EXHAUSTED_CODES = frozenset(
    {
        "query_too_expensive",
        "rate_limited",
        "refresh_budget_exceeded",
        "resource_budget_exceeded",
        "slot_limit_reached",
    }
)
_RUNTIME_MISSING_CODES = frozenset(
    {
        "broker_missing",
        "download_required",
        "helper_unavailable",
        "manifest_missing",
        "missing",
        "native_bridge_missing",
        "package_path_missing",
        "runtime_package_missing",
    }
)
_RUNTIME_INCOMPATIBLE_CODES = frozenset(
    {
        "corrupt",
        "incompatible",
        "manifest_invalid",
        "native_bridge_abi_mismatch",
        "native_bridge_gpu_backend_unsupported",
        "native_bridge_invalid_metadata",
        "native_bridge_load_failed",
        "native_bridge_not_ready",
        "native_bridge_path_invalid",
        "native_bridge_struct_size_mismatch",
        "native_bridge_symbol_config_failed",
        "native_bridge_symbol_config_missing",
        "native_bridge_symbol_missing",
        "platform_mismatch",
        "platform_unsupported",
        "runtime_data_path_error",
        "stale_bridge_symbols",
        "symbol_blender_exe_not_found",
        "symbol_cache_invalid",
        "symbol_cache_write_failed",
        "symbol_config_invalid",
        "symbol_extractor_failed",
        "symbol_extractor_invalid_json",
        "symbol_extractor_missing",
        "symbol_extractor_stage_failed",
        "symbol_extractor_start_failed",
        "symbol_extractor_timeout",
        "symbol_pdb_identity_missing",
        "symbol_pdb_mismatch",
        "symbol_pdb_missing",
        "symbol_required_constant_ambiguous",
        "symbol_required_constant_enum_missing",
        "symbol_required_constant_function_missing",
        "symbol_required_constant_member_missing",
        "symbol_required_constant_missing",
        "symbol_required_constant_param_missing",
        "symbol_required_constant_type_missing",
        "symbol_required_offset_ambiguous",
        "symbol_required_offset_missing",
        "symbol_required_symbol_ambiguous",
        "symbol_required_symbol_missing",
        "symbol_resolution_failed",
        "symbol_resolution_in_progress",
        "texture_format_unsupported",
        "unsupported_feature",
        "upgrade_required",
    }
)
_HELPER_FAILED_CODES = frozenset(
    {
        "broker_not_executable",
        "crashed",
        "exited",
        "frame_receive_failed",
        "frame_receive_invalid",
        "frame_receive_unavailable",
        "helper_closed",
        "launchctl_failed",
        "launchctl_user_unavailable",
        "plist_write_failed",
        "restart_limited",
        "route_a_slot_start_failed",
        "slot_index_invalid",
        "slot_state_error",
        "start_failed",
        "starting",
        "stopped",
        "stopping",
        "timeout",
        "transport_failed",
        "web_window_dispose_failed",
        "web_window_open_failed",
    }
)
_HELPER_FAILED_PREFIXES = (
    "broker_",
    "frame_receive_",
    "helper_",
    "launchctl_",
    "plist_",
    "route_a_slot_",
    "slot_",
    "start",
    "stop",
    "web_window_dispose_failed",
    "web_window_open_failed",
)
_RENDER_FAILED_CODES = frozenset(
    {
        "first_frame_pending",
        "first_frame_timeout",
        "frame_file_unavailable",
        "frame_surface_unavailable",
        "geometry_update_failed",
        "gpu_copy_failed",
        "gpu_draw_failed",
        "gpu_import_failed",
        "no_framebuffer",
        "no_gpu_context",
        "unknown_draw_failure",
    }
)
_RENDER_FAILED_PREFIXES = (
    "draw_",
    "first_frame_",
    "frame_",
    "geometry_",
    "gpu_",
    "no_framebuffer",
    "no_gpu_context",
)
_NAVIGATION_CODES = frozenset(
    {
        "dev_server_not_loopback",
        "invalid_navigation_url",
        "invalid_remote_url",
        "remote_https_loopback",
        "unsupported_remote_scheme",
    }
)
_PERMISSION_DENIED_CODES = frozenset(
    {
        "origin_not_allowed",
        "resource_root_plugin_mismatch",
        "source_not_allowed",
        "web_window_client_mismatch",
    }
)
_INTERNAL_ERROR_CODES = frozenset(
    {
        "browser_session_mismatch",
        "cancelled",
        "closed_session_geometry",
        "closed_session_interaction_snapshot",
        "handler_failed",
        "interaction_stale",
        "internal_error",
        "native_bridge_preparing",
        "source_plan_mismatch",
        "symbols_not_applicable",
        "visible_session_not_active",
    }
)
_SESSION_ERROR_CODE_VALUES: Final[frozenset[str]] = frozenset(code.value for code in WebSessionErrorCode)
_ERROR_HINTS: dict[WebErrorKind, str] = {
    WebErrorKind.INVALID_INPUT: "Check the value passed to the Web facade call.",
    WebErrorKind.PERMISSION_DENIED: "Grant the required Web permission before retrying.",
    WebErrorKind.NOT_FOUND: "Create or open the target Web window before retrying.",
    WebErrorKind.ALREADY_EXISTS: "Use a different key or close the existing Web window first.",
    WebErrorKind.RESOURCE_EXHAUSTED: "Close an existing Web window or retry after the current work settles.",
    WebErrorKind.RUNTIME_MISSING: "Install or repair the Nexus Web runtime.",
    WebErrorKind.RUNTIME_INCOMPATIBLE: "Update the Nexus Web runtime to a compatible build.",
    WebErrorKind.HELPER_FAILED: "Restart the Web runtime and retry.",
    WebErrorKind.RENDER_FAILED: "Retry after the Web window is visible and drawing is ready.",
    WebErrorKind.NAVIGATION_BLOCKED: "Use a supported local page, loopback dev server, or HTTPS remote page.",
    WebErrorKind.INTERNAL_ERROR: "Check Nexus Web diagnostics for the internal failure details.",
}


def web_window_state_from_session(session: WebSessionInfo) -> WebWindowState:
    error = _web_error_kind_from_code(session.error_code) if session.error_code is not None else None
    public_status = _public_window_status(session.status)
    return WebWindowState(
        status=public_status,
        url=session.current_url,
        title=session.title,
        loading=session.loading,
        can_go_back=session.can_go_back,
        can_go_forward=session.can_go_forward,
        error=error,
        message=public_window_message(status=public_status, error=error, message=session.message),
        hint=_hint_for_error(error),
    )


def web_runtime_status_from_availability(availability: WebRuntimeAvailability) -> WebRuntimeStatus:
    internal_status = _text_value(availability.status)
    public_status = _RUNTIME_STATUS_MAP.get(internal_status, "unavailable")
    return WebRuntimeStatus(
        available=availability.available,
        status=public_status,
        reason=public_runtime_reason(public_status),
        hint=_runtime_hint(public_status),
        can_retry=_runtime_can_retry(public_status),
    )


def raise_web_runtime_unavailable(availability: WebRuntimeAvailability) -> NoReturn:
    status = web_runtime_status_from_availability(availability)
    kind = _runtime_error_kind_from_availability(availability)
    raise WebOperationError(
        WebErrorInfo(
            kind=kind,
            message=status.reason,
            hint=status.hint if status.hint is not None else _hint_for_error(kind),
        )
    )


def web_window_open_result(result: WebHostWindowOpenResult) -> WebWindowOpenResult:
    window_key = result.record.window_key or result.session.window_key or ""
    return WebWindowOpenResult(
        ok=True,
        window_key=window_key,
        state=web_window_state_from_session(result.session),
        message=public_success_message(result.session.message, fallback="Web window opened."),
    )


def web_window_open_failure(window_key: str, exc: BaseException) -> WebWindowOpenResult:
    info = _web_error_info_from_exception(exc)
    return WebWindowOpenResult(
        ok=False,
        window_key=window_key,
        state=None,
        error=info.kind,
        message=info.message,
        hint=info.hint,
    )


def web_window_close_result(
    *,
    result: WebHostLifecycleResult,
    window_key: str,
) -> WebWindowCloseResult:
    failed = bool(result.failed_session_ids)
    closed = bool(result.closed_records or result.closed_session_ids or result.detached_records)
    if failed:
        kind = WebErrorKind.HELPER_FAILED
        return WebWindowCloseResult(
            ok=False,
            window_key=window_key,
            closed=closed,
            error=kind,
            message="Web window close did not fully complete.",
            hint=_hint_for_error(kind),
        )
    return WebWindowCloseResult(
        ok=True,
        window_key=window_key,
        closed=closed,
        message="Web window closed." if closed else "Web window was not registered.",
    )


def web_window_close_failure(window_key: str, exc: BaseException) -> WebWindowCloseResult:
    info = _web_error_info_from_exception(exc)
    return WebWindowCloseResult(
        ok=False,
        window_key=window_key,
        closed=False,
        error=info.kind,
        message=info.message,
        hint=info.hint,
    )


def raise_web_operation_error(exc: BaseException) -> NoReturn:
    raise WebOperationError(_web_error_info_from_exception(exc)) from exc


def _build_exact_error_kind_by_code() -> dict[str, WebErrorKind]:
    result: dict[str, WebErrorKind] = {}
    for codes, kind in (
        (_INVALID_INPUT_CODES, WebErrorKind.INVALID_INPUT),
        (_NOT_FOUND_CODES, WebErrorKind.NOT_FOUND),
        (_ALREADY_EXISTS_CODES, WebErrorKind.ALREADY_EXISTS),
        (_RESOURCE_EXHAUSTED_CODES, WebErrorKind.RESOURCE_EXHAUSTED),
        (_RUNTIME_MISSING_CODES, WebErrorKind.RUNTIME_MISSING),
        (_RUNTIME_INCOMPATIBLE_CODES, WebErrorKind.RUNTIME_INCOMPATIBLE),
        (_HELPER_FAILED_CODES, WebErrorKind.HELPER_FAILED),
        (_RENDER_FAILED_CODES, WebErrorKind.RENDER_FAILED),
        (_NAVIGATION_CODES, WebErrorKind.NAVIGATION_BLOCKED),
        (_PERMISSION_DENIED_CODES, WebErrorKind.PERMISSION_DENIED),
        (_INTERNAL_ERROR_CODES, WebErrorKind.INTERNAL_ERROR),
    ):
        for code in codes:
            if code in result:
                raise RuntimeError(f"Duplicate public Web error kind mapping: {code}.")
            result[code] = kind
    return result


_EXACT_ERROR_KIND_BY_CODE = _build_exact_error_kind_by_code()


def _web_error_info_from_exception(exc: BaseException) -> WebErrorInfo:
    if isinstance(exc, WebSessionError):
        kind = _web_error_kind_from_code(exc.code)
        return WebErrorInfo(kind=kind, message=public_error_message(kind, str(exc)), hint=_hint_for_error(kind))
    structured_code = getattr(exc, "code", None)
    if structured_code is not None:
        kind = _web_error_kind_from_code(structured_code)
        return WebErrorInfo(kind=kind, message=public_error_message(kind, str(exc)), hint=_hint_for_error(kind))
    kind = WebErrorKind.INTERNAL_ERROR
    if isinstance(exc, ValueError | TypeError):
        kind = WebErrorKind.INVALID_INPUT
    elif isinstance(exc, RuntimeError):
        raw_message = str(exc)
        kind = _web_error_kind_from_message(raw_message)
        if raw_message == PROVIDER_CANDIDATE_NOT_REGISTERED_MESSAGE:
            return WebErrorInfo(
                kind=kind,
                message="This add-on did not register its Nexus Web provider.",
                hint="Call nexus_web.register_provider() from the add-on register() before binding.",
            )
    return WebErrorInfo(kind=kind, message=public_error_message(kind, str(exc)), hint=_hint_for_error(kind))


def _runtime_error_kind_from_availability(availability: WebRuntimeAvailability) -> WebErrorKind:
    status = _text_value(availability.status)
    if status == "runtime_package_missing":
        return WebErrorKind.RUNTIME_MISSING
    if status in {
        "native_bridge_preparing",
        "native_bridge_unavailable",
        "unsupported_platform",
        "unimplemented",
    }:
        return WebErrorKind.RUNTIME_INCOMPATIBLE
    if status == "helper_unavailable":
        return WebErrorKind.HELPER_FAILED
    return WebErrorKind.INTERNAL_ERROR


def _web_error_kind_from_message(message: str) -> WebErrorKind:
    normalized = message.lower()
    if "must be non-empty" in normalized or "must not contain nul" in normalized:
        return WebErrorKind.INVALID_INPUT
    if "already" in normalized or "duplicate" in normalized:
        return WebErrorKind.ALREADY_EXISTS
    if "disposed" in normalized or "inactive" in normalized or "closed" in normalized:
        return WebErrorKind.NOT_FOUND
    return WebErrorKind.INTERNAL_ERROR


def _known_error_kind(value: str) -> WebErrorKind | None:
    try:
        return WebErrorKind(value)
    except ValueError:
        pass
    kind = _EXACT_ERROR_KIND_BY_CODE.get(value)
    if kind is not None:
        return kind
    if value in _SESSION_ERROR_CODE_VALUES:
        return WebErrorKind.INTERNAL_ERROR
    return None


def _fallback_error_kind(value: str) -> WebErrorKind:
    if "permission" in value or value.endswith(("plugin_mismatch", "client_mismatch")):
        return WebErrorKind.PERMISSION_DENIED
    if "duplicate" in value or "already" in value:
        return WebErrorKind.ALREADY_EXISTS
    if value.startswith(_HELPER_FAILED_PREFIXES) or value in {"crashed", "exited", "restart_limited"}:
        return WebErrorKind.HELPER_FAILED
    if value.startswith(_RENDER_FAILED_PREFIXES) or value == "unknown_draw_failure":
        return WebErrorKind.RENDER_FAILED
    if value.startswith(("symbol_", "native_bridge_symbol")):
        return WebErrorKind.RUNTIME_INCOMPATIBLE
    return WebErrorKind.INTERNAL_ERROR


def _web_error_kind_from_code(code: object) -> WebErrorKind:
    value = _text_value(code)
    known_kind = _known_error_kind(value)
    return known_kind if known_kind is not None else _fallback_error_kind(value)


def _public_window_status(status: object) -> str:
    value = _text_value(status)
    if value in _WINDOW_OPENING_STATUSES:
        return "opening"
    if value in _WINDOW_PASSTHROUGH_STATUSES:
        return value
    return "unknown"


def _hint_for_error(kind: WebErrorKind | None) -> str | None:
    if kind is None:
        return None
    return _ERROR_HINTS[kind]


def _runtime_hint(status: str) -> str | None:
    if status == "available":
        return None
    if status == "preparing":
        return "Wait for Web to finish preparing, then retry."
    if status == "missing":
        return _ERROR_HINTS[WebErrorKind.RUNTIME_MISSING]
    if status == "unsupported":
        return "This platform or Web mode is not supported by this build."
    return _ERROR_HINTS[WebErrorKind.INTERNAL_ERROR]


def _runtime_can_retry(status: str) -> bool:
    return status not in {"available", "unsupported"}


def _text_value(value: object) -> str:
    raw = getattr(value, "value", value)
    return str(raw)
