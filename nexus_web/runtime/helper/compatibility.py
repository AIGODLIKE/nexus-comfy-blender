"""Pure helper reuse compatibility rules."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ...contracts.availability import WebRuntimePackageInfo
from ...identity.paths import WebDataScope, WebHelperDataPaths, runtime_helper_data_paths_for_scope


def effective_data_scope(runtime_id: str, data_scope: WebDataScope | None) -> WebDataScope:
    """Return the default shared helper data scope when the caller did not provide one."""

    if data_scope is not None:
        return data_scope
    return WebDataScope(
        runtime_id=runtime_id,
        helper_key="shared",
        browser_state_key="runtime/default",
    )


def data_paths_match(
    *,
    runtime_id: str,
    current_helper_paths: WebHelperDataPaths | None,
    package_path: str | None,
    data_scope: WebDataScope | None,
) -> bool:
    """Return whether the current helper data root matches the requested scope."""

    if current_helper_paths is None:
        return False
    expected_helper_paths = runtime_helper_data_paths_for_scope(
        effective_data_scope(runtime_id, data_scope),
        package_path=Path(package_path).expanduser() if package_path else None,
    )
    return current_helper_paths == expected_helper_paths


def package_matches(
    *,
    current_helper_protocol: int | None,
    package: WebRuntimePackageInfo,
) -> bool:
    """Return whether a running helper can serve a runtime package request."""

    if current_helper_protocol is not None and package.web_protocol is not None:
        return current_helper_protocol == package.web_protocol
    # The protocol identity is unavailable -- optimistically reuse rather
    # than forcing an unnecessary helper restart.
    return True


def helper_binary_protocol_mismatch(
    status_payload: Mapping[str, object] | None,
    *,
    package: WebRuntimePackageInfo,
) -> str | None:
    """Return a mismatch message when the running helper binary cannot serve the package."""

    expected = package.web_protocol
    if expected is None:
        return None
    actual = None if status_payload is None else status_payload.get("binary_protocol")
    if type(actual) is int and actual == expected:
        return None
    return (
        f"Nexus UI Web helper binary protocol does not match the runtime package (expected {expected}, got {actual!r})."
    )


def helper_upstream_status_mismatch(status_payload: Mapping[str, object] | None) -> str | None:
    """Return a mismatch message when the helper failed to map the upstream ring."""

    actual = None if status_payload is None else status_payload.get("upstream_enabled")
    if actual is True:
        return None
    return f"Nexus UI Web helper upstream channel is unavailable (got {actual!r})."


__all__ = [
    "data_paths_match",
    "effective_data_scope",
    "helper_binary_protocol_mismatch",
    "helper_upstream_status_mismatch",
    "package_matches",
]
