"""Host-aware runtime actions for formal Web lifecycle entry points."""

from __future__ import annotations

from ...contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from .runtime import WebHostLifecycleIntent, WebHostLifecycleResult, shutdown_web_host
from .warmup import mark_web_host_runtime_manual_stop


def start_web_runtime_helper() -> WebHelperProcessInfo:
    """Start the Web helper through the pure runtime gateway."""

    from ...runtime.gateway.helper import start_helper

    helper = start_helper()
    if helper.status is not WebHelperStatus.RUNNING:
        try:
            from .activation import notify_web_host_downloader_runtime_package_required

            notify_web_host_downloader_runtime_package_required()
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "WebHostLifecycle",
                exc,
                "failed to wake the runtime downloader after an explicit helper start failure",
                throttle_key="WebHostLifecycle:start_helper_downloader_refresh",
            )
    return helper


def stop_web_runtime_helper_manually() -> WebHostLifecycleResult:
    """Record manual stop intent, then shut down host-managed Web runtime state."""

    mark_web_host_runtime_manual_stop()
    return shutdown_web_host(
        reason="manual_stop_helper",
        intent=WebHostLifecycleIntent.MANUAL_STOP_HELPER,
    )


__all__ = [
    "start_web_runtime_helper",
    "stop_web_runtime_helper_manually",
]
