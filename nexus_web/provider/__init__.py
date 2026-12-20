"""Import-light provider control plane and active execution router."""

from __future__ import annotations

from .convergence import (
    cancel_deferred_start,
    converge,
    defer_until_converged,
    mark_extension_exiting,
    provider_start_status,
    register_deferred,
    require_bind_provider,
)
from .hooks import ProviderEndpoint, ProviderRecoverySnapshot, WebProviderHook
from .registry import (
    describe_recovery_diagnostics,
    get_current_provider,
    has_registration_residual,
    maybe_transition,
    preflight_unregister,
    recover,
    register,
    registry_has_control_plane,
    require_current_provider,
    unregister,
)

__all__ = [
    "mark_extension_exiting",
    "ProviderEndpoint",
    "ProviderRecoverySnapshot",
    "WebProviderHook",
    "cancel_deferred_start",
    "converge",
    "describe_recovery_diagnostics",
    "defer_until_converged",
    "get_current_provider",
    "has_registration_residual",
    "maybe_transition",
    "preflight_unregister",
    "provider_start_status",
    "recover",
    "register",
    "register_deferred",
    "registry_has_control_plane",
    "require_current_provider",
    "require_bind_provider",
    "unregister",
]
