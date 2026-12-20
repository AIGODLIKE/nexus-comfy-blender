"""Web-owned helper policy and startup warmup orchestration."""

from __future__ import annotations

import signal
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, cast

from ...contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception, report_exception
from ...identity.resolution import current_owner_id, shared_namespace
from ...runtime.gateway.helper import clear_host_web_runtime_policy, set_host_web_runtime_policy
from ...sharing import get_or_create_owned_state

_HOST_NAMESPACE = shared_namespace("host")
_WARMUP_STATE_NAME = "runtime_warmup"
# give blender a beat after register before the first attempt, rather than
# firing the moment the timer goes in.
_WARMUP_INITIAL_DELAY_SECONDS = 0.1
_WARMUP_RETRY_DELAY_SECONDS = 0.1
# 50 * 0.1s = ~5s of retries before we give up -- enough to ride out a slow
# helper start.
_WARMUP_MAX_ATTEMPTS = 50
# macOS may temporarily SIGKILL a newly replaced ad-hoc-signed helper while its
# system policy assessment catches up. Keep this recovery asynchronous so
# Blender remains responsive, and spread the existing attempt budget over the
# observed first-launch assessment window.
_MACOS_STARTUP_SIGKILL_RETRY_DELAY_SECONDS = 0.75
_WarmupTimerCallback = Callable[[], float | None]


class WebHostRuntimeWarmupBackend(Protocol):
    """Blender timer operations needed by Web helper warmup."""

    def register_timer(
        self,
        callback: _WarmupTimerCallback,
        *,
        first_interval: float = 0.0,
        persistent: bool = False,
    ) -> object: ...

    def unregister_timer(self, callback: _WarmupTimerCallback) -> None: ...

    def is_timer_registered(self, callback: _WarmupTimerCallback) -> bool: ...


class BlenderWebHostRuntimeWarmupBackend:
    """Default warmup backend backed by ``nexus_web.backend``."""

    def register_timer(
        self,
        callback: _WarmupTimerCallback,
        *,
        first_interval: float = 0.0,
        persistent: bool = False,
    ) -> object:
        from ...backend import register_timer

        return register_timer(callback, first_interval=first_interval, persistent=persistent)

    def unregister_timer(self, callback: _WarmupTimerCallback) -> None:
        from ...backend import unregister_timer

        unregister_timer(callback)

    def is_timer_registered(self, callback: _WarmupTimerCallback) -> bool:
        from ...backend import is_timer_registered

        return is_timer_registered(callback)


@dataclass(slots=True)
class WebHostRuntimeWarmupOptions:
    """Host-declared Web helper lifecycle policy."""

    enabled: bool = True
    auto_start_helper: bool = True
    keep_helper_alive: bool = True
    initial_delay_seconds: float = _WARMUP_INITIAL_DELAY_SECONDS
    retry_delay_seconds: float = _WARMUP_RETRY_DELAY_SECONDS
    max_attempts: int = _WARMUP_MAX_ATTEMPTS


@dataclass(frozen=True, slots=True)
class WebHostRuntimeWarmupResult:
    """Result of one Web helper warmup step."""

    reason: str
    owner_id: str | None
    helper_status: WebHelperStatus | None = None
    message: str = ""
    attempts_remaining: int = 0


@dataclass(slots=True)
class WebHostRuntimeWarmupState:
    """Process-shared Web helper warmup state."""

    owner_id: str | None = None
    options: WebHostRuntimeWarmupOptions = field(default_factory=WebHostRuntimeWarmupOptions)
    backend: WebHostRuntimeWarmupBackend | None = None
    timer_callback: _WarmupTimerCallback | None = None
    timer_registered: bool = False
    attempts_remaining: int = 0
    policy_installed: bool = False
    manual_stop_seen: bool = False
    last_result: WebHostRuntimeWarmupResult | None = None


def get_web_host_runtime_warmup_state() -> WebHostRuntimeWarmupState:
    """Return the process-shared Web helper warmup state."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_WARMUP_STATE_NAME,
            state_kind="host.runtime_warmup",
            state_abi=1,
            factory=WebHostRuntimeWarmupState,
        ),
    )
    if isinstance(raw, WebHostRuntimeWarmupState):
        return raw
    raise RuntimeError("Nexus Web host runtime warmup state slot is invalid.")


def install_web_host_runtime_warmup(
    *,
    owner_id: str | None = None,
    options: WebHostRuntimeWarmupOptions | None = None,
    backend: WebHostRuntimeWarmupBackend | None = None,
    state: WebHostRuntimeWarmupState | None = None,
) -> WebHostRuntimeWarmupState:
    """Publish Web helper policy and schedule startup warmup."""

    active_state = _warmup_state_for_process(state)
    active_options = WebHostRuntimeWarmupOptions() if options is None else options
    active_owner_id = _owner_id() if owner_id is None else owner_id
    try:
        previous_owner_id = active_state.owner_id
        if previous_owner_id is not None and previous_owner_id != active_owner_id and active_state.policy_installed:
            clear_host_web_runtime_policy(previous_owner_id)
            active_state.policy_installed = False
        active_state.owner_id = active_owner_id
        active_state.options = active_options
        active_state.backend = _backend(active_state, backend)
        active_state.attempts_remaining = max(0, int(active_options.max_attempts))
        active_state.manual_stop_seen = False
        if active_options.enabled:
            set_host_web_runtime_policy(active_owner_id, active_options)
            active_state.policy_installed = True
        else:
            clear_host_web_runtime_policy(active_owner_id)
            active_state.policy_installed = False
            _cancel_warmup_timer(active_state)
            active_state.last_result = WebHostRuntimeWarmupResult(
                reason="disabled",
                owner_id=active_owner_id,
            )
            return active_state
        if not active_options.auto_start_helper:
            _cancel_warmup_timer(active_state)
            active_state.last_result = WebHostRuntimeWarmupResult(
                reason="auto_start_disabled",
                owner_id=active_owner_id,
            )
            return active_state
        _schedule_warmup_timer(
            active_state,
            first_interval=active_options.initial_delay_seconds,
            required=True,
        )
    except RuntimeError:
        cleanup_errors = _cleanup_warmup_state(active_state)
        for index, cleanup_error in enumerate(cleanup_errors):
            report_exception(
                "WebHostRuntimeWarmup",
                cleanup_error,
                "Warmup installation rollback remains incomplete.",
                throttle_key=f"WebHostRuntimeWarmup:install_rollback:{index}",
            )
        raise
    return active_state


def uninstall_web_host_runtime_warmup(
    *,
    backend: WebHostRuntimeWarmupBackend | None = None,
    state: WebHostRuntimeWarmupState | None = None,
) -> WebHostRuntimeWarmupState:
    """Cancel startup warmup and clear the Web helper policy."""

    active_state = _warmup_state_for_process(state)
    if backend is not None:
        active_state.backend = backend
    cleanup_errors = _cleanup_warmup_state(active_state)
    if cleanup_errors:
        for index, cleanup_error in enumerate(cleanup_errors[1:], start=1):
            report_exception(
                "WebHostRuntimeWarmup",
                cleanup_error,
                "Additional warmup cleanup failed.",
                throttle_key=f"WebHostRuntimeWarmup:uninstall:{index}",
            )
        raise cleanup_errors[0]
    return active_state


def _cleanup_warmup_state(state: WebHostRuntimeWarmupState) -> tuple[RuntimeError, ...]:
    errors: list[RuntimeError] = []
    _cleanup_warmup_timer(state, errors)
    owner_id = _cleanup_warmup_policy(state, errors)
    if not errors and not state.timer_registered and not state.policy_installed:
        state.owner_id = None
        state.attempts_remaining = 0
        state.manual_stop_seen = False
        state.last_result = WebHostRuntimeWarmupResult(reason="uninstalled", owner_id=owner_id)
    return tuple(errors)


def _cleanup_warmup_timer(
    state: WebHostRuntimeWarmupState,
    errors: list[RuntimeError],
) -> None:
    callback = state.timer_callback
    backend = state.backend
    if state.timer_registered and (callback is None or backend is None):
        errors.append(RuntimeError("Warmup timer ownership is incomplete."))
        return
    if callback is None or backend is None or not state.timer_registered:
        return
    try:
        registered = backend.is_timer_registered(callback)
        if registered:
            backend.unregister_timer(callback)
    except RuntimeError as exc:
        errors.append(exc)
        return
    state.timer_registered = False
    state.timer_callback = None


def _cleanup_warmup_policy(
    state: WebHostRuntimeWarmupState,
    errors: list[RuntimeError],
) -> str | None:
    owner_id = state.owner_id
    if state.policy_installed and owner_id is None:
        errors.append(RuntimeError("Warmup policy owner is unavailable."))
        return owner_id
    if owner_id is None or not state.policy_installed:
        return owner_id
    try:
        clear_host_web_runtime_policy(owner_id)
    except RuntimeError as exc:
        errors.append(exc)
        return owner_id
    state.policy_installed = False
    return owner_id


def mark_web_host_runtime_manual_stop(
    *,
    backend: WebHostRuntimeWarmupBackend | None = None,
    state: WebHostRuntimeWarmupState | None = None,
) -> WebHostRuntimeWarmupState:
    """Record that the helper was explicitly stopped by a non-file-switch path."""

    active_state = _warmup_state_for_process(state)
    if backend is not None:
        active_state.backend = backend
    active_state.manual_stop_seen = True
    _cancel_warmup_timer(active_state)
    active_state.last_result = WebHostRuntimeWarmupResult(
        reason="manual_stop",
        owner_id=active_state.owner_id,
        attempts_remaining=active_state.attempts_remaining,
    )
    return active_state


def refresh_web_host_runtime_policy_after_file_load(
    *,
    schedule_start: bool = False,
    backend: WebHostRuntimeWarmupBackend | None = None,
    state: WebHostRuntimeWarmupState | None = None,
) -> WebHostRuntimeWarmupState:
    """Restore Web helper policy after Blender recreates file-level shared state."""

    active_state = _warmup_state_for_process(state)
    if backend is not None:
        active_state.backend = backend
    owner_id = active_state.owner_id
    options = active_state.options
    if owner_id is None:
        _cancel_warmup_timer(active_state)
        active_state.last_result = WebHostRuntimeWarmupResult(reason="policy_missing", owner_id=None)
        return active_state
    if not options.enabled:
        clear_host_web_runtime_policy(owner_id)
        active_state.policy_installed = False
        _cancel_warmup_timer(active_state)
        active_state.last_result = WebHostRuntimeWarmupResult(reason="disabled", owner_id=owner_id)
        return active_state
    set_host_web_runtime_policy(owner_id, options)
    active_state.policy_installed = True
    if not schedule_start:
        _clear_missing_warmup_timer(active_state)
        active_state.last_result = WebHostRuntimeWarmupResult(
            reason="policy_refreshed",
            owner_id=owner_id,
            attempts_remaining=active_state.attempts_remaining,
        )
        return active_state
    if active_state.manual_stop_seen:
        _cancel_warmup_timer(active_state)
        active_state.last_result = WebHostRuntimeWarmupResult(
            reason="manual_stop_preserved",
            owner_id=owner_id,
            attempts_remaining=active_state.attempts_remaining,
        )
        return active_state
    if not options.auto_start_helper:
        _cancel_warmup_timer(active_state)
        active_state.last_result = WebHostRuntimeWarmupResult(
            reason="auto_start_disabled",
            owner_id=owner_id,
            attempts_remaining=active_state.attempts_remaining,
        )
        return active_state
    # A post-file-load warmup is a fresh retry burst, not a continuation of the
    # previous run's leftover budget: refill so a session that exhausted attempts
    # earlier in this process still gets a clean allowance after the file switch.
    active_state.attempts_remaining = max(0, int(options.max_attempts))
    _schedule_warmup_timer(active_state, first_interval=options.retry_delay_seconds)
    active_state.last_result = WebHostRuntimeWarmupResult(
        reason="policy_refreshed_start_scheduled",
        owner_id=owner_id,
        attempts_remaining=active_state.attempts_remaining,
    )
    return active_state


def _owner_id() -> str:
    return current_owner_id(package_name=__package__, module_name=__name__)


def _warmup_state_for_process(state: WebHostRuntimeWarmupState | None) -> WebHostRuntimeWarmupState:
    if state is not None:
        return state
    return get_web_host_runtime_warmup_state()


def _backend(
    state: WebHostRuntimeWarmupState,
    backend: WebHostRuntimeWarmupBackend | None,
) -> WebHostRuntimeWarmupBackend:
    if backend is not None:
        state.backend = backend
        return backend
    if state.backend is None:
        state.backend = BlenderWebHostRuntimeWarmupBackend()
    return state.backend


def _schedule_warmup_timer(
    state: WebHostRuntimeWarmupState,
    *,
    first_interval: float,
    required: bool = False,
) -> None:
    active_backend = _backend(state, None)
    if state.timer_callback is None:
        state.timer_callback = lambda: _warmup_timer_tick(state)
    if state.timer_registered and _timer_is_registered(active_backend, state.timer_callback):
        return
    try:
        # non-persistent so blender drops it on file load; refresh_web_host_runtime_policy_after_file_load
        # re-schedules it if still needed after the new file is loaded.
        active_backend.register_timer(
            state.timer_callback,
            first_interval=max(0.0, float(first_interval)),
            persistent=False,
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        state.timer_registered = required
        state.last_result = WebHostRuntimeWarmupResult(
            reason="timer_unavailable",
            owner_id=state.owner_id,
            attempts_remaining=state.attempts_remaining,
            message=str(exc),
        )
        ignore_exception(
            "WebHostRuntimeWarmup",
            exc,
            "failed to register Web helper warmup timer",
            throttle_key="WebHostRuntimeWarmup:register_timer",
        )
        if required:
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError("Blender warmup timer registration failed.") from exc
        return
    state.timer_registered = True


def _timer_is_registered(backend: WebHostRuntimeWarmupBackend, callback: _WarmupTimerCallback) -> bool:
    try:
        return backend.is_timer_registered(callback)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostRuntimeWarmup",
            exc,
            "failed to query Web helper warmup timer",
            throttle_key="WebHostRuntimeWarmup:is_timer_registered",
        )
    return False


def _cancel_warmup_timer(state: WebHostRuntimeWarmupState) -> None:
    callback = state.timer_callback
    backend = state.backend
    if callback is not None and backend is not None and state.timer_registered:
        try:
            if backend.is_timer_registered(callback):
                backend.unregister_timer(callback)
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "WebHostRuntimeWarmup",
                exc,
                "failed to unregister Web helper warmup timer",
                throttle_key="WebHostRuntimeWarmup:unregister_timer",
            )
    state.timer_registered = False
    state.timer_callback = None


def _clear_missing_warmup_timer(state: WebHostRuntimeWarmupState) -> None:
    callback = state.timer_callback
    backend = state.backend
    if callback is None or backend is None or not state.timer_registered:
        return
    if _timer_is_registered(backend, callback):
        return
    state.timer_registered = False
    state.timer_callback = None


def _warmup_timer_tick(state: WebHostRuntimeWarmupState) -> float | None:
    # blender may call this once more after unregister; bail early to avoid
    # triggering a start attempt after a manual stop or uninstall.
    if not state.timer_registered:
        return None
    result, next_interval = _run_warmup_attempt(state)
    state.last_result = result
    if next_interval is None:
        state.timer_registered = False
        state.timer_callback = None
        return None
    return next_interval


def _run_warmup_attempt(state: WebHostRuntimeWarmupState) -> tuple[WebHostRuntimeWarmupResult, float | None]:
    blocked = _blocked_warmup_attempt(state)
    if blocked is not None:
        return blocked
    state.attempts_remaining -= 1
    try:
        helper = _start_helper()
    except RECOVERABLE_EXCEPTIONS as exc:
        return _handle_helper_start_failure(state, exc)
    return _finish_warmup_helper_attempt(state, helper)


def _blocked_warmup_attempt(
    state: WebHostRuntimeWarmupState,
) -> tuple[WebHostRuntimeWarmupResult, float | None] | None:
    options = state.options
    owner_id = state.owner_id
    if owner_id is None or not options.enabled:
        return WebHostRuntimeWarmupResult(reason="disabled", owner_id=owner_id), None
    if not options.auto_start_helper:
        return WebHostRuntimeWarmupResult(reason="auto_start_disabled", owner_id=owner_id), None
    if state.attempts_remaining <= 0:
        return WebHostRuntimeWarmupResult(reason="attempts_exhausted", owner_id=owner_id), None
    return None


def _handle_helper_start_failure(
    state: WebHostRuntimeWarmupState,
    exc: Exception,
) -> tuple[WebHostRuntimeWarmupResult, float | None]:
    ignore_exception(
        "WebHostRuntimeWarmup",
        exc,
        "Web helper warmup failed",
        throttle_key="WebHostRuntimeWarmup:start_helper",
    )
    return _retry_or_finish(
        state,
        reason="start_failed",
        message=str(exc),
    )


def _finish_warmup_helper_attempt(
    state: WebHostRuntimeWarmupState,
    helper: WebHelperProcessInfo,
) -> tuple[WebHostRuntimeWarmupResult, float | None]:
    if helper.status == WebHelperStatus.RUNNING:
        return _finished_warmup_result(state, reason="started", helper=helper), None
    if _is_transient_macos_startup_sigkill(helper):
        return _retry_or_finish(
            state,
            reason="macos_startup_sigkill",
            helper=helper,
            message=helper.message,
            retry_delay_seconds=_MACOS_STARTUP_SIGKILL_RETRY_DELAY_SECONDS,
        )
    _notify_runtime_package_required()
    return _finished_warmup_result(state, reason="helper_not_running", helper=helper), None


def _notify_runtime_package_required() -> None:
    try:
        from .activation import notify_web_host_downloader_runtime_package_required

        notify_web_host_downloader_runtime_package_required()
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostRuntimeWarmup",
            exc,
            "failed to wake the runtime downloader after helper start failure",
            throttle_key="WebHostRuntimeWarmup:downloader_refresh",
        )


def _is_transient_macos_startup_sigkill(helper: WebHelperProcessInfo) -> bool:
    sigkill = getattr(signal, "SIGKILL", None)
    return (
        sys.platform == "darwin"
        and sigkill is not None
        and helper.status == WebHelperStatus.START_FAILED
        and helper.last_exit_code == -int(sigkill)
    )


def _finished_warmup_result(
    state: WebHostRuntimeWarmupState,
    *,
    reason: str,
    helper: WebHelperProcessInfo,
) -> WebHostRuntimeWarmupResult:
    return WebHostRuntimeWarmupResult(
        reason=reason,
        owner_id=state.owner_id,
        helper_status=helper.status,
        message=helper.message,
        attempts_remaining=state.attempts_remaining,
    )


def _retry_or_finish(
    state: WebHostRuntimeWarmupState,
    *,
    reason: str,
    helper: WebHelperProcessInfo | None = None,
    message: str = "",
    retry_delay_seconds: float | None = None,
) -> tuple[WebHostRuntimeWarmupResult, float | None]:
    options = state.options
    result = WebHostRuntimeWarmupResult(
        reason=reason,
        owner_id=state.owner_id,
        helper_status=None if helper is None else helper.status,
        message=message,
        attempts_remaining=state.attempts_remaining,
    )
    if state.attempts_remaining <= 0:
        return result, None
    delay_seconds = options.retry_delay_seconds if retry_delay_seconds is None else retry_delay_seconds
    return result, max(0.0, float(delay_seconds))


def _start_helper() -> WebHelperProcessInfo:
    from .actions import start_web_runtime_helper

    return start_web_runtime_helper()


__all__ = [
    "BlenderWebHostRuntimeWarmupBackend",
    "WebHostRuntimeWarmupBackend",
    "WebHostRuntimeWarmupOptions",
    "WebHostRuntimeWarmupResult",
    "WebHostRuntimeWarmupState",
    "get_web_host_runtime_warmup_state",
    "install_web_host_runtime_warmup",
    "mark_web_host_runtime_manual_stop",
    "refresh_web_host_runtime_policy_after_file_load",
    "uninstall_web_host_runtime_warmup",
]
