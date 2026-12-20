"""Transactional installation owner for the Blender Host event bridge."""

from __future__ import annotations

from dataclasses import dataclass

from ....contracts.errors import report_exception
from .backend import BlenderWebHostEventBackend, WebHostEventBackend


@dataclass(slots=True)
class WebHostEventBridgeToken:
    """Actual Blender resources owned by one Host event-bridge activation."""

    backend: WebHostEventBackend
    event_operator_installed: bool = False
    resource_io_wire_installed: bool = False
    resource_file_dialog_installed: bool = False
    external_file_drop_cleanup_pending: bool = False

    @property
    def cleanup_complete(self) -> bool:
        return not (
            self.event_operator_installed
            or self.resource_io_wire_installed
            or self.resource_file_dialog_installed
            or self.external_file_drop_cleanup_pending
        )


_active_event_bridge_token: WebHostEventBridgeToken | None = None
_failed_event_bridge_token: WebHostEventBridgeToken | None = None


def _dispatch_event(context: object, event: object, *, backend: WebHostEventBackend) -> set[str]:
    from .dispatch import dispatch_web_host_blender_event

    return dispatch_web_host_blender_event(context, event, backend=backend)


def _report_event_bridge_cleanup_errors(errors: tuple[RuntimeError, ...]) -> None:
    for index, error in enumerate(errors):
        report_exception(
            "WebHostEvents",
            error,
            "Host event bridge cleanup remains incomplete.",
            throttle_key=f"WebHostEvents:cleanup:{index}",
        )


def _install_required_resource_io(token: WebHostEventBridgeToken) -> None:
    from ....backend import install_resource_file_dialog
    from ...resource_io.wire import install_resource_io_wire

    install_resource_io_wire()
    token.resource_io_wire_installed = True
    token.resource_file_dialog_installed = True
    if not install_resource_file_dialog():
        token.resource_file_dialog_installed = False
        raise RuntimeError("Nexus Web resource file dialog failed to install.")


def _install_required_external_file_drop(token: WebHostEventBridgeToken) -> None:
    token.external_file_drop_cleanup_pending = True
    installed = token.backend.install_external_file_drop_handler()
    if not installed:
        raise RuntimeError("Nexus Web external file drop handler failed to install.")


def install_web_host_event_bridge(
    backend: WebHostEventBackend | None = None,
) -> WebHostEventBridgeToken:
    """Install the complete required Host event bridge."""

    global _active_event_bridge_token
    global _failed_event_bridge_token

    if _active_event_bridge_token is not None:
        return _active_event_bridge_token
    if _failed_event_bridge_token is not None:
        uninstall_web_host_event_bridge(_failed_event_bridge_token)

    active_backend = BlenderWebHostEventBackend() if backend is None else backend
    token = WebHostEventBridgeToken(backend=active_backend)
    try:
        token.event_operator_installed = True
        installed = active_backend.install_event_operator(
            lambda context, event: _dispatch_event(context, event, backend=active_backend)
        )
        if not installed:
            raise RuntimeError("Nexus Web host event operator failed to install.")
        _install_required_resource_io(token)
        _install_required_external_file_drop(token)
    except RuntimeError:
        cleanup_errors = _cleanup_web_host_event_bridge(token, stop_event_operator=True)
        if not token.cleanup_complete:
            _failed_event_bridge_token = token
        if cleanup_errors:
            _report_event_bridge_cleanup_errors(cleanup_errors)
        raise
    _active_event_bridge_token = token
    _failed_event_bridge_token = None
    return token


def get_web_host_event_bridge_residual_token() -> WebHostEventBridgeToken | None:
    """Return the active or failed token retained for exact cleanup."""

    return _active_event_bridge_token or _failed_event_bridge_token


def stop_web_host_event_bridge(token: WebHostEventBridgeToken) -> None:
    """Stop new Blender event delivery while retaining Resource IO wiring."""

    if not token.event_operator_installed:
        return
    errors: list[RuntimeError] = []
    try:
        token.backend.uninstall_event_operator()
    except RuntimeError as exc:
        errors.append(exc)
    else:
        token.event_operator_installed = False

    from ...window.layer_coordination import unpublish_web_layer_capability
    from ..cleanup import reset_all_web_host_input
    from .pointer_adapter import clear_pointer_button_sample_cache

    for cleanup in (
        clear_pointer_button_sample_cache,
        reset_all_web_host_input,
        unpublish_web_layer_capability,
    ):
        try:
            cleanup()
        except RuntimeError as exc:
            errors.append(exc)
    if errors:
        for cleanup_error in errors[1:]:
            errors[0].add_note(f"Additional Host event stop cleanup failed: {cleanup_error}")
        raise errors[0]


def _rollback_refreshed_event_bridge(token: WebHostEventBridgeToken) -> tuple[RuntimeError, ...]:
    errors: list[RuntimeError] = []
    if token.external_file_drop_cleanup_pending:
        try:
            token.backend.uninstall_external_file_drop_handler()
        except RuntimeError as exc:
            errors.append(exc)
        else:
            token.external_file_drop_cleanup_pending = False
    if token.event_operator_installed:
        try:
            stop_web_host_event_bridge(token)
        except RuntimeError as exc:
            errors.append(exc)
    return tuple(errors)


def _cleanup_web_host_event_bridge(
    token: WebHostEventBridgeToken,
    *,
    stop_event_operator: bool,
) -> tuple[RuntimeError, ...]:
    from ....backend import uninstall_resource_file_dialog
    from ...resource_io.wire import uninstall_resource_io_wire

    errors: list[RuntimeError] = []
    if token.external_file_drop_cleanup_pending:
        try:
            token.backend.uninstall_external_file_drop_handler()
        except RuntimeError as exc:
            errors.append(exc)
        else:
            token.external_file_drop_cleanup_pending = False
    if token.resource_file_dialog_installed:
        try:
            uninstall_resource_file_dialog()
        except RuntimeError as exc:
            errors.append(exc)
        else:
            token.resource_file_dialog_installed = False
    if token.resource_io_wire_installed:
        try:
            uninstall_resource_io_wire()
        except RuntimeError as exc:
            errors.append(exc)
        else:
            token.resource_io_wire_installed = False
    if stop_event_operator and token.event_operator_installed:
        try:
            stop_web_host_event_bridge(token)
        except RuntimeError as exc:
            errors.append(exc)
    return tuple(errors)


def uninstall_web_host_event_bridge(token: WebHostEventBridgeToken) -> None:
    """Release only the resources recorded by ``token``; retry is idempotent."""

    global _active_event_bridge_token
    global _failed_event_bridge_token

    errors = _cleanup_web_host_event_bridge(token, stop_event_operator=True)
    if _active_event_bridge_token is token:
        _active_event_bridge_token = None
    if token.cleanup_complete:
        if _failed_event_bridge_token is token:
            _failed_event_bridge_token = None
    else:
        _failed_event_bridge_token = token
    if errors:
        _report_event_bridge_cleanup_errors(errors[1:])
        raise errors[0]


def ensure_web_host_event_bridge_for_window(
    window_pointer: int,
    *,
    backend: WebHostEventBackend | None = None,
) -> bool:
    """Ensure one target Blender window event instance on the active bridge."""

    token = _active_event_bridge_token
    if token is None or not token.event_operator_installed or not token.external_file_drop_cleanup_pending:
        return False
    active_backend = token.backend
    if backend is not None and backend is not active_backend:
        raise RuntimeError("Nexus Web event bridge backend does not own the active token.")
    return active_backend.ensure_event_operator(window_pointer)


def refresh_web_host_event_bridge_after_file_load() -> WebHostEventBridgeToken:
    """Restore every Blender registration discarded by file load."""

    token = _active_event_bridge_token
    if token is None:
        raise RuntimeError("Nexus Web event bridge is not active.")
    # Blender discarded the modal instance during file load even though the
    # process-owned token survived. Rebuild the two Blender registrations as a
    # transaction so callers never observe a half-restored event bridge.
    token.event_operator_installed = False
    try:
        installed = token.backend.install_event_operator(
            lambda context, event: _dispatch_event(context, event, backend=token.backend)
        )
        if not installed:
            raise RuntimeError("Nexus Web host event operator failed to restore after file load.")
        token.event_operator_installed = True
        _install_required_external_file_drop(token)
    except RuntimeError as refresh_error:
        for cleanup_error in _rollback_refreshed_event_bridge(token):
            refresh_error.add_note(f"Host event bridge refresh rollback failed: {cleanup_error}")
        raise
    return token


__all__ = [
    "WebHostEventBridgeToken",
    "ensure_web_host_event_bridge_for_window",
    "get_web_host_event_bridge_residual_token",
    "install_web_host_event_bridge",
    "refresh_web_host_event_bridge_after_file_load",
    "stop_web_host_event_bridge",
    "uninstall_web_host_event_bridge",
]
