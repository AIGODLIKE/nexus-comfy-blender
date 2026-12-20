"""Owner-bound Host actions required by visible runtime sessions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from ...contracts.errors import WebRuntimeUnavailableError
from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo
from ...identity.resolution import shared_namespace
from ...sharing.owner_state import discard_owned_state, get_or_create_owned_state, get_owned_state

_RUNTIME_NAMESPACE = shared_namespace("runtime")
_PORT_SLOT_NAME = "session_host_port"
_PORT_STATE_KIND = "runtime.session.host_port"
WEB_SESSION_HOST_PORT_ABI = 1

WebSessionCompletionGatewayStatus = Literal["accepted", "would_block", "write_failed", "stale", "subscription_missing"]


@dataclass(frozen=True, slots=True)
class WebSessionHostAnimationLease:
    """Host-neutral projection of one page-animation redraw lease."""

    expires_at_monotonic: float
    fps: float


@dataclass(frozen=True, slots=True)
class WebSessionResourceOperationBinding:
    """Document identity attached to one Host-owned Resource IO operation."""

    plugin_id: str
    client_key: str
    session_id: str
    document_id: str
    window_key: str | None
    connection_epoch: int

    @classmethod
    def from_session(cls, session: WebSessionInfo) -> WebSessionResourceOperationBinding | None:
        if session.document_id is None:
            return None
        return cls(
            plugin_id=session.plugin_id,
            client_key=session.client_key,
            session_id=session.session_id,
            document_id=session.document_id,
            window_key=session.window_key,
            connection_epoch=session.connection_epoch,
        )


@dataclass(frozen=True, slots=True)
class WebSessionResourceCompletionFailure:
    """Host-neutral terminal failure while delivering a Resource IO completion."""

    message: str
    helper_unhealthy: bool


@dataclass(frozen=True, slots=True)
class WebSessionResourceCompletionDrainResult:
    """Host-neutral summary of one completion-drain pass."""

    delivered: int
    write_failures: int
    failures: tuple[WebSessionResourceCompletionFailure, ...]


class WebSessionResourceCompletionGateway(Protocol):
    """Runtime-owned final write for a Host-prepared Resource IO completion."""

    def __call__(
        self,
        *,
        binding: WebSessionResourceOperationBinding,
        operation_id: str,
        result: JSONValue,
    ) -> WebSessionCompletionGatewayStatus: ...


@runtime_checkable
class WebSessionHostPort(Protocol):
    """The narrow, generation-bound Host surface available to runtime sessions."""

    def current_window_matches(self, *, session: WebSessionInfo, window_key: str) -> bool: ...

    def close_current_window(
        self,
        *,
        plugin_id: str,
        client_key: str,
        window_key: str,
        reason: str,
    ) -> bool: ...

    def request_animation_redraw_lease(
        self,
        *,
        session_id: str,
        ttl_seconds: float,
        fps: float,
        now: float,
    ) -> WebSessionHostAnimationLease | None: ...

    def clear_animation_redraw_lease(self, *, session_id: str) -> None: ...

    def flush_buffered_external_files(self, *, session: WebSessionInfo) -> int: ...

    def discard_resource_io_session_state(self, *, session: WebSessionInfo) -> None: ...

    def drain_resource_io_completions(
        self,
        *,
        session: WebSessionInfo,
        gateway: WebSessionResourceCompletionGateway,
    ) -> WebSessionResourceCompletionDrainResult: ...


def install_web_session_host_port(port: object) -> WebSessionHostPort:
    """Install one port in the active/tentative owner generation."""

    if not isinstance(port, WebSessionHostPort):
        raise RuntimeError("Nexus Web session Host port does not implement the required ABI.")
    installed: object = get_or_create_owned_state(
        namespace=_RUNTIME_NAMESPACE,
        name=_PORT_SLOT_NAME,
        state_kind=_PORT_STATE_KIND,
        state_abi=WEB_SESSION_HOST_PORT_ABI,
        factory=lambda: port,
    )
    if installed is not port:
        raise RuntimeError("Nexus Web session Host port is already installed by another adapter.")
    return port


def existing_web_session_host_port() -> WebSessionHostPort | None:
    """Return the current generation's existing port without creating it."""

    raw = get_owned_state(
        namespace=_RUNTIME_NAMESPACE,
        name=_PORT_SLOT_NAME,
        state_kind=_PORT_STATE_KIND,
        state_abi=WEB_SESSION_HOST_PORT_ABI,
    )
    if raw is None:
        return None
    if not isinstance(raw, WebSessionHostPort):
        raise RuntimeError("Nexus Web session Host port value is invalid.")
    return raw


def require_web_session_host_port() -> WebSessionHostPort:
    """Resolve the active owner port or fail before runtime construction."""

    try:
        port = existing_web_session_host_port()
    except RuntimeError as exc:
        raise WebRuntimeUnavailableError(f"Nexus Web session Host port is unavailable: {exc}") from exc
    if port is None:
        raise WebRuntimeUnavailableError("Nexus Web session Host port is not installed.")
    return port


def uninstall_web_session_host_port(port: object) -> None:
    """Remove only the exact adapter installed for this owner generation."""

    if not discard_owned_state(
        namespace=_RUNTIME_NAMESPACE,
        name=_PORT_SLOT_NAME,
        state_kind=_PORT_STATE_KIND,
        state_abi=WEB_SESSION_HOST_PORT_ABI,
        value=port,
    ):
        raise RuntimeError("Nexus Web session Host port cleanup token does not own the installed adapter.")


__all__ = [
    "WEB_SESSION_HOST_PORT_ABI",
    "WebSessionCompletionGatewayStatus",
    "WebSessionHostAnimationLease",
    "WebSessionHostPort",
    "WebSessionResourceCompletionDrainResult",
    "WebSessionResourceCompletionFailure",
    "WebSessionResourceCompletionGateway",
    "WebSessionResourceOperationBinding",
    "existing_web_session_host_port",
    "install_web_session_host_port",
    "require_web_session_host_port",
    "uninstall_web_session_host_port",
]
