"""Runtime identity diagnostics independent of the manager facade."""

from __future__ import annotations

import sys

from ...contracts.availability import WebRuntimeInfo
from .checks.preflight import current_platform, machine_arch


def build_runtime_info(
    *,
    runtime_id: str,
    process_id: int,
    created_at_monotonic: float,
    process_token: str,
    helper_pool_status: str,
) -> WebRuntimeInfo:
    """Build platform-aware runtime diagnostics without growing the manager."""

    layout = current_platform()
    if layout is None:
        platform = sys.platform
        arch = machine_arch()
        platform_supported = False
    else:
        platform = layout.platform_name
        arch = layout.arch
        platform_supported = True
    return WebRuntimeInfo(
        runtime_id=runtime_id,
        process_id=process_id,
        platform=platform,
        arch=arch,
        platform_supported=platform_supported,
        created_at_monotonic=created_at_monotonic,
        process_token=process_token,
        helper_pool_status=helper_pool_status,
    )


__all__ = ["build_runtime_info"]
