"""Host implementation of the owner-bound visible-session port."""

from __future__ import annotations

from ..contracts.json import JSONValue
from ..contracts.session import WebSessionInfo
from ..runtime.session.host_port import (
    WebSessionHostAnimationLease,
    WebSessionHostPort,
    WebSessionResourceCompletionDrainResult,
    WebSessionResourceCompletionFailure,
    WebSessionResourceCompletionGateway,
    WebSessionResourceOperationBinding,
)
from .resource_io.operations import ResourceOperationBinding
from .resource_io.wire import CompletionGatewayStatus


class BlenderWebSessionHostPort:
    """Translate neutral runtime requests into Host-owned Blender actions."""

    def current_window_matches(self, *, session: WebSessionInfo, window_key: str) -> bool:
        from .window.registry import get_web_window_registry

        record = get_web_window_registry().get(plugin_id=session.plugin_id, window_key=window_key)
        return bool(
            record is not None
            and record.client_key == session.client_key
            and record.window_key == window_key
            and record.session_id == session.session_id
            and record.surface_id == session.surface_id
        )

    def close_current_window(
        self,
        *,
        plugin_id: str,
        client_key: str,
        window_key: str,
        reason: str,
    ) -> bool:
        from .lifecycle import close_web_window
        from .window.registry import get_web_window_registry

        record = get_web_window_registry().get(plugin_id=plugin_id, window_key=window_key)
        if record is not None and record.client_key != client_key:
            raise RuntimeError(f"WebWindow belongs to another Nexus Web client: {plugin_id}/{window_key}.")
        result = close_web_window(plugin_id=plugin_id, window_key=window_key, reason=reason)
        return bool(result.closed_records and not result.failed_session_ids)

    def request_animation_redraw_lease(
        self,
        *,
        session_id: str,
        ttl_seconds: float,
        fps: float,
        now: float,
    ) -> WebSessionHostAnimationLease | None:
        from .draw_loop import request_web_host_animation_redraw_lease

        lease = request_web_host_animation_redraw_lease(
            session_id=session_id,
            ttl_seconds=ttl_seconds,
            fps=fps,
            now=now,
        )
        if lease is None:
            return None
        return WebSessionHostAnimationLease(
            expires_at_monotonic=lease.expires_at_monotonic,
            fps=lease.fps,
        )

    def clear_animation_redraw_lease(self, *, session_id: str) -> None:
        from .draw_loop import clear_web_host_animation_redraw_lease

        clear_web_host_animation_redraw_lease(session_id=session_id)

    def flush_buffered_external_files(self, *, session: WebSessionInfo) -> int:
        from .input.external_files import flush_buffered_external_file_imports

        return flush_buffered_external_file_imports(session=session)

    def discard_resource_io_session_state(self, *, session: WebSessionInfo) -> None:
        from .resource_io.wire import discard_resource_io_session_state

        discard_resource_io_session_state(session=session)

    def drain_resource_io_completions(
        self,
        *,
        session: WebSessionInfo,
        gateway: WebSessionResourceCompletionGateway,
    ) -> WebSessionResourceCompletionDrainResult:
        from .resource_io.wire import drain_resource_io_completions

        def deliver_completion(
            *, binding: ResourceOperationBinding, operation_id: str, result: JSONValue
        ) -> CompletionGatewayStatus:
            neutral_binding = WebSessionResourceOperationBinding(
                plugin_id=binding.plugin_id,
                client_key=binding.client_key,
                session_id=binding.session_id,
                document_id=binding.document_id,
                window_key=binding.window_key,
                connection_epoch=binding.connection_epoch,
            )
            return gateway(
                binding=neutral_binding,
                operation_id=operation_id,
                result=result,
            )

        result = drain_resource_io_completions(session=session, gateway=deliver_completion)
        return WebSessionResourceCompletionDrainResult(
            delivered=result.delivered,
            write_failures=result.write_failures,
            failures=tuple(
                WebSessionResourceCompletionFailure(
                    message=failure.message,
                    helper_unhealthy=failure.helper_unhealthy,
                )
                for failure in result.failures
            ),
        )


def new_web_session_host_port() -> WebSessionHostPort:
    """Create the sole Host adapter for one activation generation."""

    return BlenderWebSessionHostPort()


__all__ = ["BlenderWebSessionHostPort", "new_web_session_host_port"]
