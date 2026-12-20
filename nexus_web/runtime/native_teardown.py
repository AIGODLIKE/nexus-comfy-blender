"""Main-thread scheduling and diagnostics for native bridge teardown."""

from __future__ import annotations

from dataclasses import replace

from ..contracts.availability import WebHelperProcessInfo
from ..native.abi import NativeTeardownStatus
from .session.surface.native_bridge import TeardownTimerCallback


def schedule_native_teardown_reaper(callback: TeardownTimerCallback) -> None:
    """Keep teardown progressing after the last draw handler disappears."""

    from ..backend import is_timer_registered, register_timer

    if not is_timer_registered(callback):
        register_timer(callback, first_interval=0.01, persistent=True)


def with_native_teardown_message(
    info: WebHelperProcessInfo,
    status: NativeTeardownStatus,
) -> WebHelperProcessInfo:
    """Describe incomplete native cleanup without misreporting helper state."""

    if status is NativeTeardownStatus.COMPLETE:
        return info
    detail = (
        "Native GPU teardown is continuing on the Blender main-thread reaper."
        if status is NativeTeardownStatus.PENDING
        else "Native GPU teardown reached a bounded process-lifetime quarantine."
    )
    return replace(info, message=f"{info.message} {detail}".strip())


__all__ = ["schedule_native_teardown_reaper", "with_native_teardown_message"]
