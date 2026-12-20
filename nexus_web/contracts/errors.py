"""Nexus Web error sink and exception types."""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from enum import StrEnum
from typing import Final, Protocol

# the "safe to swallow and keep running" allowlist. concrete exceptions only --
# BaseException kids like KeyboardInterrupt/SystemExit must never be caught here.
RECOVERABLE_EXCEPTIONS = (RuntimeError, ValueError, TypeError, AttributeError, LookupError, OSError, ImportError)
_THROTTLE_WINDOW_SECONDS: Final[float] = 5.0
# Per-key last-emit timestamps for the unwired stderr fallback throttle.
_FALLBACK_THROTTLE_TS: dict[str, float] = {}
_FALLBACK_THROTTLE_LOCK = threading.Lock()
# Hard cap on distinct throttle keys retained, mirroring error_reporter's bounded
# store: a high-cardinality key (one embedding session/surface ids) must not grow
# this map without limit on the unwired path. Expiry pruning keeps it far below
# this in practice; the cap is only a burst backstop.
_FALLBACK_THROTTLE_MAX_KEYS: Final[int] = 256
# frame stems to hide from prod tracebacks -- drop errors.py's own frames so the
# traceback points at the caller, not our error plumbing.
_SINK_INTERNAL_STEMS = frozenset({"errors"})
_PROD_FRAME_BUDGET = 5
_DEV_OUTPUT_BYTE_BUDGET = 8192


class ExceptionReporter(Protocol):
    """Injected reporter shape for Web-owned exception reporting."""

    def __call__(
        self,
        category: str,
        exc: BaseException,
        message: str,
        *,
        severity: str,
        capture_stack: bool | None,
        throttle_key: str | None,
        widget: object | None,
    ) -> None: ...


_exception_reporter: ExceptionReporter | None = None
_reentry_state = threading.local()


# Stable public-facing sentinel for the "add-on did not register its provider
# candidate" failure; the public conversion layer maps it to an actionable hint.
PROVIDER_CANDIDATE_NOT_REGISTERED_MESSAGE: Final = "Nexus Web provider candidate is not registered."


class NexusWebError(RuntimeError):
    """Base class for internal Web optional-capability errors."""


class WebRuntimeUnavailableError(NexusWebError):
    """Raised when code explicitly asks for Web but it is unavailable."""


class WebSessionErrorCode(StrEnum):
    """Machine-readable Web session error code."""

    BROKER_MISSING = "broker_missing"
    BROKER_NOT_EXECUTABLE = "broker_not_executable"
    BROWSER_SESSION_MISMATCH = "browser_session_mismatch"
    CLOSED_SESSION_GEOMETRY = "closed_session_geometry"
    CLOSED_SESSION_INTERACTION_SNAPSHOT = "closed_session_interaction_snapshot"
    CORRUPT = "corrupt"
    CRASHED = "crashed"
    DEV_SERVER_NOT_LOOPBACK = "dev_server_not_loopback"
    DOWNLOAD_REQUIRED = "download_required"
    DUPLICATE_WINDOW = "duplicate_window"
    EXITED = "exited"
    FIRST_FRAME_PENDING = "first_frame_pending"
    FIRST_FRAME_TIMEOUT = "first_frame_timeout"
    FRAME_FILE_UNAVAILABLE = "frame_file_unavailable"
    FRAME_RECEIVE_FAILED = "frame_receive_failed"
    FRAME_RECEIVE_INVALID = "frame_receive_invalid"
    FRAME_RECEIVE_UNAVAILABLE = "frame_receive_unavailable"
    FRAME_SURFACE_UNAVAILABLE = "frame_surface_unavailable"
    GEOMETRY_UPDATE_FAILED = "geometry_update_failed"
    GPU_COPY_FAILED = "gpu_copy_failed"
    GPU_DRAW_FAILED = "gpu_draw_failed"
    GPU_IMPORT_FAILED = "gpu_import_failed"
    HELPER_CLOSED = "helper_closed"
    HELPER_UNAVAILABLE = "helper_unavailable"
    INCOMPATIBLE = "incompatible"
    INVALID_BROWSER_STATE = "invalid_browser_state"
    INVALID_BROWSER_STATE_KEY = "invalid_browser_state_key"
    INVALID_DEV_SERVER_URL = "invalid_dev_server_url"
    INVALID_DRAW_RECT = "invalid_draw_rect"
    INVALID_HTML_META = "invalid_html_meta"
    INVALID_LOCAL_APP = "invalid_local_app"
    INVALID_LOCAL_RESOURCE = "invalid_local_resource"
    INVALID_NAVIGATION_URL = "invalid_navigation_url"
    INVALID_PERMISSION = "invalid_permission"
    INVALID_REMOTE_PAGE_URL = "invalid_remote_page_url"
    INVALID_REMOTE_URL = "invalid_remote_url"
    INVALID_RESOURCE_ROOT = "invalid_resource_root"
    INVALID_SESSION_REQUEST = "invalid_session_request"
    INVALID_SIZE = "invalid_size"
    INVALID_WEB_WINDOW_AREA_KEY = "invalid_web_window_area_key"
    INVALID_WEB_WINDOW_CONTAINER = "invalid_web_window_container"
    INVALID_WEB_WINDOW_PLAN = "invalid_web_window_plan"
    INVALID_WEB_WINDOW_RECORD = "invalid_web_window_record"
    INVALID_WINDOW_KEY = "invalid_window_key"
    INVALID_WINDOW_PLACEMENT = "invalid_window_placement"
    LAUNCHCTL_FAILED = "launchctl_failed"
    LAUNCHCTL_USER_UNAVAILABLE = "launchctl_user_unavailable"
    LOCAL_RESOURCE_MISSING = "local_resource_missing"
    LOCAL_RESOURCE_NOT_FILE = "local_resource_not_file"
    LOCAL_RESOURCE_OUTSIDE_ROOT = "local_resource_outside_root"
    MANIFEST_INVALID = "manifest_invalid"
    MANIFEST_MISSING = "manifest_missing"
    MISSING = "missing"
    MISSING_LOCAL_ROOT = "missing_local_root"
    MISSING_RESOURCE_ROOT = "missing_resource_root"
    NATIVE_BRIDGE_ABI_MISMATCH = "native_bridge_abi_mismatch"
    NATIVE_BRIDGE_GPU_BACKEND_UNSUPPORTED = "native_bridge_gpu_backend_unsupported"
    NATIVE_BRIDGE_INVALID_METADATA = "native_bridge_invalid_metadata"
    NATIVE_BRIDGE_LOAD_FAILED = "native_bridge_load_failed"
    NATIVE_BRIDGE_MISSING = "native_bridge_missing"
    NATIVE_BRIDGE_NOT_READY = "native_bridge_not_ready"
    NATIVE_BRIDGE_PATH_INVALID = "native_bridge_path_invalid"
    NATIVE_BRIDGE_PREPARING = "native_bridge_preparing"
    NATIVE_BRIDGE_STRUCT_SIZE_MISMATCH = "native_bridge_struct_size_mismatch"
    NATIVE_BRIDGE_SYMBOL_CONFIG_FAILED = "native_bridge_symbol_config_failed"
    NATIVE_BRIDGE_SYMBOL_CONFIG_MISSING = "native_bridge_symbol_config_missing"
    NATIVE_BRIDGE_SYMBOL_MISSING = "native_bridge_symbol_missing"
    NO_FRAMEBUFFER = "no_framebuffer"
    NO_GPU_CONTEXT = "no_gpu_context"
    PACKAGE_PATH_MISSING = "package_path_missing"
    PLATFORM_MISMATCH = "platform_mismatch"
    PLATFORM_UNSUPPORTED = "platform_unsupported"
    PLIST_WRITE_FAILED = "plist_write_failed"
    REFRESH_BUDGET_EXCEEDED = "refresh_budget_exceeded"
    REMOTE_HTTPS_LOOPBACK = "remote_https_loopback"
    RESOURCE_ROOT_MISSING = "resource_root_missing"
    RESOURCE_ROOT_NOT_DIRECTORY = "resource_root_not_directory"
    RESOURCE_ROOT_NOT_REGISTERED = "resource_root_not_registered"
    RESOURCE_ROOT_PLUGIN_MISMATCH = "resource_root_plugin_mismatch"
    RESOURCE_BUDGET_EXCEEDED = "resource_budget_exceeded"
    RESTART_LIMITED = "restart_limited"
    ROUTE_A_SLOT_START_FAILED = "route_a_slot_start_failed"
    RUNTIME_DATA_PATH_ERROR = "runtime_data_path_error"
    SLOT_INDEX_INVALID = "slot_index_invalid"
    SLOT_LIMIT_REACHED = "slot_limit_reached"
    SLOT_STATE_ERROR = "slot_state_error"
    SOURCE_PLAN_MISMATCH = "source_plan_mismatch"
    STALE_BRIDGE_SYMBOLS = "stale_bridge_symbols"
    START_FAILED = "start_failed"
    STARTING = "starting"
    STOPPED = "stopped"
    STOPPING = "stopping"
    SYMBOL_BLENDER_EXE_NOT_FOUND = "symbol_blender_exe_not_found"
    SYMBOL_CACHE_INVALID = "symbol_cache_invalid"
    SYMBOL_CACHE_WRITE_FAILED = "symbol_cache_write_failed"
    SYMBOL_CONFIG_INVALID = "symbol_config_invalid"
    SYMBOL_EXTRACTOR_FAILED = "symbol_extractor_failed"
    SYMBOL_EXTRACTOR_INVALID_JSON = "symbol_extractor_invalid_json"
    SYMBOL_EXTRACTOR_MISSING = "symbol_extractor_missing"
    SYMBOL_EXTRACTOR_STAGE_FAILED = "symbol_extractor_stage_failed"
    SYMBOL_EXTRACTOR_START_FAILED = "symbol_extractor_start_failed"
    SYMBOL_EXTRACTOR_TIMEOUT = "symbol_extractor_timeout"
    SYMBOL_PDB_IDENTITY_MISSING = "symbol_pdb_identity_missing"
    SYMBOL_PDB_MISMATCH = "symbol_pdb_mismatch"
    SYMBOL_PDB_MISSING = "symbol_pdb_missing"
    SYMBOL_REQUIRED_CONSTANT_AMBIGUOUS = "symbol_required_constant_ambiguous"
    SYMBOL_REQUIRED_CONSTANT_ENUM_MISSING = "symbol_required_constant_enum_missing"
    SYMBOL_REQUIRED_CONSTANT_FUNCTION_MISSING = "symbol_required_constant_function_missing"
    SYMBOL_REQUIRED_CONSTANT_MEMBER_MISSING = "symbol_required_constant_member_missing"
    SYMBOL_REQUIRED_CONSTANT_MISSING = "symbol_required_constant_missing"
    SYMBOL_REQUIRED_CONSTANT_PARAM_MISSING = "symbol_required_constant_param_missing"
    SYMBOL_REQUIRED_CONSTANT_TYPE_MISSING = "symbol_required_constant_type_missing"
    SYMBOL_REQUIRED_OFFSET_AMBIGUOUS = "symbol_required_offset_ambiguous"
    SYMBOL_REQUIRED_OFFSET_MISSING = "symbol_required_offset_missing"
    SYMBOL_REQUIRED_SYMBOL_AMBIGUOUS = "symbol_required_symbol_ambiguous"
    SYMBOL_REQUIRED_SYMBOL_MISSING = "symbol_required_symbol_missing"
    SYMBOL_RESOLUTION_FAILED = "symbol_resolution_failed"
    SYMBOL_RESOLUTION_IN_PROGRESS = "symbol_resolution_in_progress"
    SYMBOLS_NOT_APPLICABLE = "symbols_not_applicable"
    TARGET_SESSION_NOT_FOUND = "target_session_not_found"
    TEXTURE_FORMAT_UNSUPPORTED = "texture_format_unsupported"
    UNKNOWN_DRAW_FAILURE = "unknown_draw_failure"
    UNSUPPORTED_APP_TYPE = "unsupported_app_type"
    UNSUPPORTED_LOCAL_RESOURCE_SCHEME = "unsupported_local_resource_scheme"
    UNSUPPORTED_REMOTE_SCHEME = "unsupported_remote_scheme"
    UNSUPPORTED_SOURCE_KIND = "unsupported_source_kind"
    UPGRADE_REQUIRED = "upgrade_required"
    VISIBLE_SESSION_NOT_ACTIVE = "visible_session_not_active"
    WEB_WINDOW_ALREADY_REGISTERED = "web_window_already_registered"
    WEB_WINDOW_CLIENT_MISMATCH = "web_window_client_mismatch"
    WEB_WINDOW_DISPOSE_FAILED = "web_window_dispose_failed"
    WEB_WINDOW_NOT_REGISTERED = "web_window_not_registered"
    WEB_WINDOW_OPEN_FAILED = "web_window_open_failed"
    WEB_WINDOW_SESSION_MISSING = "web_window_session_missing"


_SESSION_ERROR_CODES_BY_VALUE: Final[dict[str, WebSessionErrorCode]] = {
    item.value: item for item in WebSessionErrorCode
}


def _coerce_web_session_error_code(code: WebSessionErrorCode | str) -> WebSessionErrorCode:
    if isinstance(code, WebSessionErrorCode):
        return code
    try:
        return _SESSION_ERROR_CODES_BY_VALUE[str(code)]
    except KeyError as exc:
        raise ValueError(f"unknown Web session error code: {code!r}") from exc


class WebSessionError(NexusWebError):
    """Raised when a Web session request violates runtime state."""

    # machine-readable category that callers branch on, distinct from the
    # human-readable message.
    code: WebSessionErrorCode

    def __init__(self, code: WebSessionErrorCode | str, message: str) -> None:
        self.code = _coerce_web_session_error_code(code)
        super().__init__(message)


def set_exception_reporter(reporter: ExceptionReporter | None) -> None:
    """Set the Web exception reporter used by ``report_exception``."""

    global _exception_reporter
    _exception_reporter = reporter


def _is_reporting_active() -> bool:
    return bool(getattr(_reentry_state, "active", False))


def _enter_reporting() -> bool:
    if _is_reporting_active():
        return False
    _reentry_state.active = True
    return True


def _leave_reporting() -> None:
    _reentry_state.active = False


def report_exception(
    category: str,
    exc: BaseException,
    message: str,
    *,
    severity: str = "recoverable",
    capture_stack: bool | None = None,
    throttle_key: str | None = None,
    widget: object | None = None,
) -> None:
    """Report a Web exception through the configured sink or fallback path."""

    outermost = _enter_reporting()
    try:
        if not outermost:
            _fallback_report(category, exc, message, throttle_key=throttle_key)
            return
        reporter = _exception_reporter
        if reporter is not None:
            try:
                reporter(
                    category,
                    exc,
                    message,
                    severity=severity,
                    capture_stack=capture_stack,
                    throttle_key=throttle_key,
                    widget=widget,
                )
                return
            except RECOVERABLE_EXCEPTIONS as policy_exc:
                ignore_exception(
                    "ExceptionPolicy",
                    policy_exc,
                    "recoverable fallback path",
                    throttle_key="NexusWebErrorSink:report_exception:fallback",
                )
        _fallback_report(category, exc, message, throttle_key=throttle_key)
    finally:
        if outermost:
            _leave_reporting()


def ignore_exception(
    category: str,
    exc: BaseException,
    message: str,
    *,
    throttle_key: str | None = None,
    widget: object | None = None,
) -> None:
    """Report a Web exception that is safe to ignore."""

    report_exception(
        category,
        exc,
        message,
        severity="ignorable",
        capture_stack=False,
        throttle_key=throttle_key,
        widget=widget,
    )


def report_recoverable_exception(
    category: str,
    exc: BaseException,
    message: str,
    *,
    throttle_key: str | None = None,
    widget: object | None = None,
    policy_throttle_key: str | None = None,
    policy_message: str = "recoverable fallback path",
    on_recover: Callable[[BaseException], None] | None = None,
) -> None:
    """Report a recoverable Web failure while preserving the downgrade path."""

    if policy_throttle_key is not None:
        ignore_exception(
            "ExceptionPolicy",
            exc,
            policy_message,
            throttle_key=policy_throttle_key,
        )
    if on_recover is not None:
        try:
            on_recover(exc)
        except RECOVERABLE_EXCEPTIONS as recover_exc:
            ignore_exception(
                category,
                recover_exc,
                "recover hook failed",
                throttle_key=None if throttle_key is None else f"{throttle_key}:recover_hook",
                widget=widget,
            )
    report_exception(category, exc, message, severity="recoverable", throttle_key=throttle_key, widget=widget)


def recoverable_run(
    action: Callable[[], object],
    *,
    category: str,
    message: str,
    throttle_key: str | None = None,
    widget: object | None = None,
    policy_throttle_key: str | None = None,
    policy_message: str = "recoverable fallback path",
    on_recover: Callable[[BaseException], None] | None = None,
) -> bool:
    """Run an action and return whether it completed without a recoverable failure."""

    try:
        action()
    except RECOVERABLE_EXCEPTIONS as exc:
        report_recoverable_exception(
            category,
            exc,
            message,
            throttle_key=throttle_key,
            widget=widget,
            policy_throttle_key=policy_throttle_key,
            policy_message=policy_message,
            on_recover=on_recover,
        )
        return False
    return True


def _safe_is_dev_mode() -> bool:
    try:
        raw = os.environ.get("NEXUS_WEB_DEV")
    except RECOVERABLE_EXCEPTIONS:
        return False
    if raw is None:
        try:
            raw = os.environ.get("NEXUS_DEV")
        except RECOVERABLE_EXCEPTIONS:
            return False
    if raw is None:
        return False
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _causal_predecessor(exc: BaseException) -> BaseException | None:
    if exc.__cause__ is not None:
        return exc.__cause__
    if exc.__context__ is not None and not exc.__suppress_context__:
        return exc.__context__
    return None


def _filter_user_frames(frames: list[traceback.FrameSummary]) -> list[traceback.FrameSummary]:
    kept: list[traceback.FrameSummary] = []
    for frame in frames:
        stem = os.path.splitext(os.path.basename(frame.filename))[0]
        if stem not in _SINK_INTERNAL_STEMS:
            kept.append(frame)
    return kept


def _format_prod_traceback(exc: BaseException) -> list[str]:
    trace = exc.__traceback__
    if trace is None:
        return []
    frames = _filter_user_frames(traceback.extract_tb(trace))
    tail = frames[-_PROD_FRAME_BUDGET:]
    lines = [f"  at {frame.filename}:{frame.lineno} in {frame.name}" for frame in tail]
    skipped = len(frames) - len(tail)
    if skipped > 0:
        lines.append(f"  ({skipped} more frames; set NEXUS_WEB_DEV=1 for full trace)")
    cause = _causal_predecessor(exc)
    if cause is not None:
        lines.insert(0, f"  caused by: {type(cause).__name__}: {cause}")
    return lines


def _format_dev_traceback(exc: BaseException) -> list[str]:
    formatted = traceback.format_exception(type(exc), exc, exc.__traceback__)
    joined = "".join(formatted)
    if len(joined) > _DEV_OUTPUT_BYTE_BUDGET:
        joined = joined[:_DEV_OUTPUT_BYTE_BUDGET] + f"\n... ({len(joined) - _DEV_OUTPUT_BYTE_BUDGET} bytes truncated)"
    return [line.rstrip("\n") for line in joined.splitlines()]


def _should_emit_fallback(throttle_key: str) -> bool:
    # Throttle the unwired stderr path by key so a per-frame failure cannot flood
    # stderr 60x/second.
    now = time.monotonic()
    with _FALLBACK_THROTTLE_LOCK:
        last = _FALLBACK_THROTTLE_TS.get(throttle_key)
        if last is not None and (now - last) < _THROTTLE_WINDOW_SECONDS:
            return False
        _prune_fallback_throttle(now)
        _FALLBACK_THROTTLE_TS[throttle_key] = now
    return True


def _prune_fallback_throttle(now: float) -> None:
    # Caller holds _FALLBACK_THROTTLE_LOCK. Drop entries already past the throttle
    # window (a key outside its window holds no state -- the next hit re-emits
    # regardless), then evict oldest-first if a burst of distinct high-cardinality
    # keys still exceeds the cap, leaving one free slot for the key about to be
    # inserted.
    expired = [key for key, ts in _FALLBACK_THROTTLE_TS.items() if now - ts >= _THROTTLE_WINDOW_SECONDS]
    for key in expired:
        del _FALLBACK_THROTTLE_TS[key]
    if len(_FALLBACK_THROTTLE_TS) < _FALLBACK_THROTTLE_MAX_KEYS:
        return
    ordered = sorted(_FALLBACK_THROTTLE_TS, key=_FALLBACK_THROTTLE_TS.__getitem__)
    for key in ordered[: len(_FALLBACK_THROTTLE_TS) - _FALLBACK_THROTTLE_MAX_KEYS + 1]:
        del _FALLBACK_THROTTLE_TS[key]


def _fallback_report(category: str, exc: BaseException, message: str, *, throttle_key: str | None = None) -> None:
    if not _should_emit_fallback(throttle_key or f"{category}:{type(exc).__name__}"):
        return
    lines = [f"[NexusWeb:Warning] [{category}] {message}: {type(exc).__name__}: {exc}"]
    lines.extend(_format_dev_traceback(exc) if _safe_is_dev_mode() else _format_prod_traceback(exc))
    sys.stderr.write("\n".join(lines) + "\n")


__all__ = [
    "ExceptionReporter",
    "NexusWebError",
    "PROVIDER_CANDIDATE_NOT_REGISTERED_MESSAGE",
    "RECOVERABLE_EXCEPTIONS",
    "WebSessionError",
    "WebSessionErrorCode",
    "WebRuntimeUnavailableError",
    "ignore_exception",
    "recoverable_run",
    "report_exception",
    "report_recoverable_exception",
    "set_exception_reporter",
]
