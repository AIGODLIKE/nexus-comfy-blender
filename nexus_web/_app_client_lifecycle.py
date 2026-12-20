"""Private client cleanup transactions used by the public app facade."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception

if TYPE_CHECKING:
    from .app import WebPlugin
    from .client_context import WebClientContext
    from .provider.hooks import WebProviderHook
    from .sharing import ClientLeaseSnapshot


@dataclass(slots=True)
class FailedBindCleanup:
    provider: WebProviderHook
    lease: ClientLeaseSnapshot
    context: WebClientContext | None


def finish_failed_bind_rollback(
    *,
    cleanup: FailedBindCleanup,
    cleanup_errors: tuple[RuntimeError, ...],
    bind_error: BaseException,
) -> bool:
    from .sharing import release_client_lease

    if cleanup_errors:
        _retain_failed_bind_claim(cleanup, bind_error)
        for cleanup_error in cleanup_errors:
            bind_error.add_note(f"Bind rollback remains pending: {cleanup_error}")
        return True
    try:
        release_client_lease(
            scope_key=cleanup.lease.scope_key,
            client_instance_id=cleanup.lease.client_instance_id,
            allow_claiming=True,
        )
    except RuntimeError as release_error:
        bind_error.add_note(f"Bind rollback lease release failed: {release_error}")
        return _retain_failed_bind_claim(cleanup, bind_error)
    return False


def _retain_failed_bind_claim(cleanup: FailedBindCleanup, bind_error: BaseException) -> bool:
    from .sharing import get_client_lease, mark_client_claim_cleanup_failed

    try:
        mark_client_claim_cleanup_failed(
            scope_key=cleanup.lease.scope_key,
            client_instance_id=cleanup.lease.client_instance_id,
        )
    except RuntimeError as recovery_error:
        bind_error.add_note(f"Bind rollback failure recovery also failed: {recovery_error}")
        try:
            current = get_client_lease(cleanup.lease.scope_key)
        except RuntimeError as inspection_error:
            bind_error.add_note(f"Bind rollback lease inspection also failed: {inspection_error}")
            return True
        return current is not None and current.client_instance_id == cleanup.lease.client_instance_id
    return True


def retry_failed_bind_cleanup(cleanup: FailedBindCleanup) -> RuntimeError | None:
    cleanup.provider.call(
        "client_dispose",
        {"client_instance_id": cleanup.lease.client_instance_id},
    )
    if cleanup.context is not None:
        cleanup.context.unregister()
    return _release_failed_bind_lease(cleanup)


def _release_failed_bind_lease(cleanup: FailedBindCleanup) -> RuntimeError | None:
    from .sharing import (
        begin_client_dispose,
        get_client_lease,
        mark_client_claim_cleanup_failed,
        mark_client_dispose_failed,
        release_client_lease,
    )

    current = get_client_lease(cleanup.lease.scope_key)
    if current is None:
        return None
    if current.client_instance_id != cleanup.lease.client_instance_id:
        return RuntimeError("Nexus Web failed bind cleanup no longer owns its client lease.")
    allow_claiming = current.state == "claiming"
    if current.state == "dispose_failed":
        begin_client_dispose(
            scope_key=cleanup.lease.scope_key,
            client_instance_id=cleanup.lease.client_instance_id,
        )
    elif current.state not in {"claiming", "disposing"}:
        raise RuntimeError(f"Nexus Web failed bind cleanup cannot release a {current.state} client lease.")
    try:
        release_client_lease(
            scope_key=cleanup.lease.scope_key,
            client_instance_id=cleanup.lease.client_instance_id,
            allow_claiming=allow_claiming,
        )
    except RuntimeError as release_error:
        try:
            mark_failed = mark_client_claim_cleanup_failed if allow_claiming else mark_client_dispose_failed
            mark_failed(
                scope_key=cleanup.lease.scope_key,
                client_instance_id=cleanup.lease.client_instance_id,
            )
        except RuntimeError as recovery_error:
            release_error.add_note(f"Failed bind lease recovery also failed: {recovery_error}")
            try:
                latest = get_client_lease(cleanup.lease.scope_key)
            except RuntimeError as inspection_error:
                release_error.add_note(f"Failed bind lease inspection also failed: {inspection_error}")
            else:
                if latest is None or latest.client_instance_id != cleanup.lease.client_instance_id:
                    return release_error
        raise
    return None


def finish_reclaimed_lease_dispose(plugin: WebPlugin) -> bool:
    """Finalize dispose after the control plane reclaimed this client lease."""

    from .provider import require_current_provider
    from .sharing import get_client_lease

    try:
        lease = get_client_lease(plugin._client_context.scope_key)
    except RuntimeError:
        return False
    if lease is not None:
        return False
    try:
        provider = require_current_provider()
        provider.call(
            "client_dispose",
            {"client_instance_id": plugin._client_context.client_instance_id},
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebPluginDispose",
            exc,
            "Best-effort provider cleanup failed for a reclaimed client lease.",
            throttle_key="WebPluginDispose:reclaimed_cleanup",
        )
    plugin._client_context.unregister()
    plugin._finalize_dispose()
    converge_after_dispose()
    return True


def converge_after_dispose() -> None:
    """Report a remaining election conflict without undoing completed disposal."""
    from .contracts.errors import report_exception
    from .identity.build_validation import BuildIdentityError
    from .provider import maybe_transition

    try:
        maybe_transition(reason="client_dispose")
    except BuildIdentityError as exc:
        report_exception(
            "Provider", exc, "Client disposed; remaining election conflict.", throttle_key="Provider:identity"
        )


__all__ = [
    "FailedBindCleanup",
    "converge_after_dispose",
    "finish_failed_bind_rollback",
    "finish_reclaimed_lease_dispose",
    "retry_failed_bind_cleanup",
]
