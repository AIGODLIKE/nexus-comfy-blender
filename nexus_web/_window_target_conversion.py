"""Public-safe conversions for target-aware Web window operations."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ._public_conversion import (
    _hint_for_error,
    _web_error_info_from_exception,
    web_window_close_failure,
    web_window_open_failure,
    web_window_state_from_session,
)
from ._public_messages import public_error_message, public_success_message
from .public import (
    WebErrorInfo,
    WebErrorKind,
    WebWindowCloseInstance,
    WebWindowCloseResult,
    WebWindowInstance,
    WebWindowOpenResult,
    WebWindowState,
)

if TYPE_CHECKING:
    from .windowing import (
        WebWindowTargetCloseInstanceResult,
        WebWindowTargetCloseResult,
        WebWindowTargetInstanceResult,
        WebWindowTargetOpenResult,
    )


def web_window_target_open_result(result: WebWindowTargetOpenResult) -> WebWindowOpenResult:
    instances = tuple(_web_window_instance(item) for item in result.instances)
    primary = _primary_open_instance(instances)
    ok = bool(instances) and all(instance.ok for instance in instances)
    error = None if ok else _first_instance_error(instances)
    return WebWindowOpenResult(
        ok=ok,
        window_key=result.logical_window_key if primary is None else primary.window_key,
        state=None if primary is None else primary.state,
        error=error,
        message="Web window target is ready."
        if ok
        else "Web window target open did not fully complete."
        if instances
        else "Web window target did not match any instance.",
        hint=_hint_for_error(error),
        logical_window_key=result.logical_window_key,
        instances=instances,
    )


def web_window_target_open_failure(window_key: str, exc: BaseException) -> WebWindowOpenResult:
    return replace(web_window_open_failure(window_key, exc), logical_window_key=window_key)


def web_window_target_close_result(result: WebWindowTargetCloseResult) -> WebWindowCloseResult:
    instances = tuple(_web_window_close_instance(item) for item in result.instances)
    ok = all(instance.ok for instance in instances)
    closed = any(instance.closed for instance in instances)
    error = None if ok else _first_close_instance_error(instances)
    return WebWindowCloseResult(
        ok=ok,
        window_key=result.logical_window_key,
        closed=closed,
        error=error,
        message=_target_close_message(instances, ok=ok, closed=closed),
        hint=_hint_for_error(error),
        logical_window_key=result.logical_window_key,
        instances=instances,
    )


def web_window_target_close_failure(window_key: str, exc: BaseException) -> WebWindowCloseResult:
    return replace(web_window_close_failure(window_key, exc), logical_window_key=window_key)


def _web_window_instance(item: WebWindowTargetInstanceResult) -> WebWindowInstance:
    info = None if item.error is None else _web_error_info_from_exception(item.error)
    state = None if item.session is None else web_window_state_from_session(item.session)
    return WebWindowInstance(
        ok=item.ok,
        logical_window_key=item.logical_window_key,
        window_key=item.window_key,
        state=state,
        target_index=item.target_index,
        target=item.target,
        action=item.action,
        error=None if info is None else info.kind,
        message=_instance_message(item, state=state, info=info),
    )


def _instance_message(
    item: WebWindowTargetInstanceResult,
    *,
    state: WebWindowState | None,
    info: WebErrorInfo | None,
) -> str:
    if info is not None:
        return info.message
    if state is None:
        return "Web window instance is available."
    if item.action == "reused":
        return public_success_message(state.message, fallback="Web window instance reused.")
    return public_success_message(state.message, fallback="Web window instance opened.")


def _web_window_close_instance(item: WebWindowTargetCloseInstanceResult) -> WebWindowCloseInstance:
    info = None if item.error is None else _web_error_info_from_exception(item.error)
    error = None if item.ok else WebErrorKind.HELPER_FAILED if info is None else info.kind
    return WebWindowCloseInstance(
        ok=item.ok,
        logical_window_key=item.logical_window_key,
        window_key=item.window_key,
        closed=item.closed,
        error=error,
        message=_close_instance_message(item, error=error),
        hint=_hint_for_error(error),
    )


def _close_instance_message(item: WebWindowTargetCloseInstanceResult, *, error: WebErrorKind | None) -> str:
    if item.ok:
        return "Web window closed." if item.closed else "Web window was not registered."
    if item.error is not None:
        return _web_error_info_from_exception(item.error).message
    if error is not None:
        return public_error_message(error, "")
    return "Web window close did not fully complete."


def _target_close_message(
    instances: tuple[WebWindowCloseInstance, ...],
    *,
    ok: bool,
    closed: bool,
) -> str:
    if not instances:
        return "Web window group was not registered."
    if ok:
        return "Web window group closed." if closed else "Web window group was not registered."
    return "Web window group close did not fully complete."


def _first_instance_error(instances: tuple[WebWindowInstance, ...]) -> WebErrorKind | None:
    fallback = WebErrorKind.INTERNAL_ERROR if instances else WebErrorKind.INVALID_INPUT
    return next((instance.error for instance in instances if instance.error is not None), fallback)


def _primary_open_instance(instances: tuple[WebWindowInstance, ...]) -> WebWindowInstance | None:
    if not instances:
        return None
    return next((instance for instance in instances if instance.ok), instances[0])


def _first_close_instance_error(instances: tuple[WebWindowCloseInstance, ...]) -> WebErrorKind | None:
    return next((instance.error for instance in instances if instance.error is not None), WebErrorKind.HELPER_FAILED)
