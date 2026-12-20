"""Host-declared Web runtime enablement and helper keepalive policy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, cast

from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state

_POLICY_NAMESPACE = shared_namespace("runtime")
_POLICY_NAME = "host_policy"


@dataclass(frozen=True, slots=True)
class WebRuntimePolicy:
    """Effective Web policy across active Web hosts."""

    enabled: bool = False
    auto_start_helper: bool = False
    keep_helper_alive: bool = False


class WebRuntimePolicyOptionsLike(Protocol):
    """Policy options required from a Web host declaration."""

    enabled: bool
    auto_start_helper: bool
    keep_helper_alive: bool


def _policy_entry(options: WebRuntimePolicyOptionsLike) -> tuple[bool, bool, bool]:
    return (
        bool(options.enabled),
        bool(options.auto_start_helper),
        bool(options.keep_helper_alive),
    )


def _new_policy_store() -> object:
    return {}


def _host_web_runtime_policies() -> dict[str, object]:
    raw: object = get_or_create_owned_state(
        namespace=_POLICY_NAMESPACE,
        name=_POLICY_NAME,
        state_kind="runtime.helper.host_policy",
        state_abi=1,
        factory=_new_policy_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError("Nexus Web runtime policy shared slot is invalid.")


def _valid_policy_entry(value: object) -> tuple[bool, bool, bool] | None:
    match value:
        case (bool() as enabled, bool() as auto_start, bool() as keep_alive):
            return (enabled, auto_start, keep_alive)
        case _:
            return None


def set_host_web_runtime_policy(owner_id: str, options: WebRuntimePolicyOptionsLike) -> None:
    """Publish one active Web host's Web policy."""

    if owner_id:
        _host_web_runtime_policies()[owner_id] = _policy_entry(options)


def clear_host_web_runtime_policy(owner_id: str) -> None:
    """Remove one Web host's Web policy."""

    if owner_id:
        _host_web_runtime_policies().pop(owner_id, None)


def effective_web_runtime_policy() -> WebRuntimePolicy:
    """Return the OR-composed policy for all active Web hosts."""

    policies = _host_web_runtime_policies()
    if not policies:
        return WebRuntimePolicy()

    has_valid_entry = False
    enabled = False
    auto_start_helper = False
    keep_helper_alive = False
    for raw_entry in tuple(policies.values()):
        entry = _valid_policy_entry(raw_entry)
        if entry is None:
            continue
        has_valid_entry = True
        enabled = enabled or entry[0]
        if entry[0]:
            auto_start_helper = auto_start_helper or entry[1]
            keep_helper_alive = keep_helper_alive or entry[2]

    if not has_valid_entry or not enabled:
        return WebRuntimePolicy()

    return WebRuntimePolicy(
        enabled=enabled,
        auto_start_helper=auto_start_helper,
        keep_helper_alive=keep_helper_alive,
    )


__all__ = [
    "WebRuntimePolicyOptionsLike",
    "WebRuntimePolicy",
    "clear_host_web_runtime_policy",
    "effective_web_runtime_policy",
    "set_host_web_runtime_policy",
]
