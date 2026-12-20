"""Provider-owned activation and deactivation of the elected Blender Host."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..contracts.provider import (
    PROVIDER_TRANSITION_WAKE_ABI,
    PROVIDER_TRANSITION_WAKE_NAME,
    PROVIDER_TRANSITION_WAKE_NAMESPACE,
)

if TYPE_CHECKING:
    from ..host import HostActivationToken

_local_host_token: HostActivationToken | None = None
_local_host_epoch: int | None = None


def activate_local_host(service_epoch: int, transition_token: str) -> None:
    global _local_host_epoch, _local_host_token

    from .identity_guard import require_activation_identity

    require_activation_identity(_owner_id_from_package(), service_epoch, transition_token)
    from ..sharing.owner_state import bind_transition_access

    with bind_transition_access(transition_token):
        if _local_host_token is not None and _local_host_epoch == service_epoch:
            _publish_provider_transition_wakeup()
            return
        if _local_host_token is not None:
            deactivate_local_host(transition_token)
        from ..host import activate_web_host

        _local_host_token = activate_web_host(owner_id=_owner_id_from_package(), service_epoch=service_epoch)
        _local_host_epoch = service_epoch
        _publish_provider_transition_wakeup()


def deactivate_local_host(transition_token: str) -> None:
    global _local_host_epoch, _local_host_token

    from ..sharing.owner_state import bind_transition_access

    with bind_transition_access(transition_token):
        token = _local_host_token
        if token is None:
            from ..host import get_web_host_activation_token

            token = get_web_host_activation_token()
        if token is None:
            _local_host_epoch = None
            return
        from ..host import deactivate_web_host

        deactivate_web_host(token)
        from ..runtime.input.ime.platform import shutdown_existing_platform_ime

        shutdown_existing_platform_ime()
        _local_host_token = None
        _local_host_epoch = None


def resume_active_owner_transition(current_owner: str | None) -> bool:
    """Run an election in the active copy's local transition-access context."""

    if current_owner is None or current_owner == _owner_id_from_package():
        return False
    from ..sharing import get_owner_capability

    resume = get_owner_capability(
        namespace=PROVIDER_TRANSITION_WAKE_NAMESPACE,
        name=PROVIDER_TRANSITION_WAKE_NAME,
        capability_abi=PROVIDER_TRANSITION_WAKE_ABI,
    )
    if resume is None:
        return False
    resume()
    return True


def local_host_epoch() -> int | None:
    return _local_host_epoch


def _owner_id_from_package() -> str:
    from ..identity.resolution import current_owner_id

    return current_owner_id(package_name=__package__, module_name=__name__)


def _publish_provider_transition_wakeup() -> None:
    from ..sharing import publish_owner_capability

    publish_owner_capability(
        namespace=PROVIDER_TRANSITION_WAKE_NAMESPACE,
        name=PROVIDER_TRANSITION_WAKE_NAME,
        capability_abi=PROVIDER_TRANSITION_WAKE_ABI,
        capability=_resume_provider_transition,
    )


def _resume_provider_transition() -> object:
    from .registry import maybe_transition

    return maybe_transition(reason="native_responsibility_released")


__all__ = ["activate_local_host", "deactivate_local_host", "local_host_epoch"]
