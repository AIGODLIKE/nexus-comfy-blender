"""Helper and runtime-package operations for the WebRuntime gateway."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ...contracts.availability import WebHelperProcessInfo, WebRuntimePackageInfo
from ..helper.frame_broker_service import ensure_frame_broker_launch_agent, stop_frame_broker_service
from .manager_access import (
    existing_runtime_if_loaded,
    manager,
    runtime,
    runtime_not_created_helper_info,
    runtime_unavailable_helper_info,
)

if TYPE_CHECKING:
    from ..helper.host_policy import WebRuntimePolicyOptionsLike
    from ..manager import WebRuntimeLike


def get_web_runtime() -> WebRuntimeLike:
    """Return the shared WebRuntime, creating it when necessary."""

    return manager().get_web_runtime()


def set_host_web_runtime_policy(owner_id: str, options: WebRuntimePolicyOptionsLike) -> None:
    """Publish host helper lifecycle policy through the runtime gateway."""

    from ..helper.host_policy import set_host_web_runtime_policy as _set_host_web_runtime_policy

    _set_host_web_runtime_policy(owner_id, options)


def clear_host_web_runtime_policy(owner_id: str) -> None:
    """Clear host helper lifecycle policy through the runtime gateway."""

    from ..helper.host_policy import clear_host_web_runtime_policy as _clear_host_web_runtime_policy

    _clear_host_web_runtime_policy(owner_id)


def get_helper_status() -> WebHelperProcessInfo:
    """Return helper status without creating the shared runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        return runtime_unavailable_helper_info(exc)
    if existing is None:
        return runtime_not_created_helper_info()
    return existing.helper_status()


def start_helper(*, web_root: Path | None = None) -> WebHelperProcessInfo:
    """Start helper through the shared runtime."""

    try:
        return runtime().start_helper(web_root=web_root)
    except RuntimeError as exc:
        return runtime_unavailable_helper_info(exc)


def stop_helper() -> WebHelperProcessInfo:
    """Stop helper without creating the shared runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        return runtime_unavailable_helper_info(exc)
    if existing is None:
        return runtime_not_created_helper_info()
    return existing.stop_helper()


def teardown() -> WebHelperProcessInfo:
    """Release runtime resources without creating the shared runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        return runtime_unavailable_helper_info(exc)
    if existing is None:
        return runtime_not_created_helper_info()
    return existing.teardown()


def invalidate_availability_cache() -> None:
    """Drop cached bridge and package facts after a runtime install."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError:
        return
    if existing is not None:
        existing.invalidate_availability_cache()


def stop_frame_broker() -> bool:
    """Stop the user-level macOS frame broker service when loaded."""

    return stop_frame_broker_service().ok


def activate_frame_broker(package: WebRuntimePackageInfo) -> bool:
    """Write and load the macOS frame broker LaunchAgent for one runtime package."""

    return ensure_frame_broker_launch_agent(package).ok


def prepare_for_file_switch() -> WebHelperProcessInfo:
    """Release file-level Web resources without creating a runtime."""

    try:
        existing = existing_runtime_if_loaded()
    except RuntimeError as exc:
        return runtime_unavailable_helper_info(exc)
    if existing is None:
        return runtime_not_created_helper_info()
    return existing.prepare_for_file_switch()


__all__ = [
    "activate_frame_broker",
    "clear_host_web_runtime_policy",
    "get_helper_status",
    "get_web_runtime",
    "prepare_for_file_switch",
    "invalidate_availability_cache",
    "set_host_web_runtime_policy",
    "start_helper",
    "stop_frame_broker",
    "stop_helper",
    "teardown",
]
