"""Transactional owner for Blender-side Nexus Web Host activation."""

from __future__ import annotations

from dataclasses import dataclass

from ...contracts.errors import report_exception
from ...runtime.session.host_port import (
    WebSessionHostPort,
    install_web_session_host_port,
    uninstall_web_session_host_port,
)
from ..input.events.activation import (
    WebHostEventBridgeToken,
    get_web_host_event_bridge_residual_token,
    install_web_host_event_bridge,
    stop_web_host_event_bridge,
    uninstall_web_host_event_bridge,
)
from ..session_port import new_web_session_host_port
from ..webui_state import (
    install_web_host_builtin_state_providers,
    uninstall_web_host_builtin_state_providers,
    web_host_builtin_state_cleanup_pending,
)
from .runtime import (
    get_web_host_lifecycle_state,
    install_web_host_lifecycle_hooks,
    shutdown_web_host,
    uninstall_web_host_lifecycle_hooks,
)
from .warmup import (
    get_web_host_runtime_warmup_state,
    install_web_host_runtime_warmup,
    uninstall_web_host_runtime_warmup,
)


@dataclass(slots=True)
class HostActivationToken:
    """Mutable cleanup ledger for one Host activation attempt."""

    owner_id: str | None
    service_epoch: int = 0
    lifecycle_cleanup_pending: bool = False
    builtin_state_cleanup_pending: bool = False
    event_bridge_cleanup_pending: bool = False
    event_bridge_token: WebHostEventBridgeToken | None = None
    session_port_cleanup_pending: bool = False
    session_port: WebSessionHostPort | None = None
    warmup_cleanup_pending: bool = False
    downloader_cleanup_pending: bool = False
    host_shutdown_pending: bool = False
    activation_committed: bool = False
    deactivation_started: bool = False

    @property
    def cleanup_complete(self) -> bool:
        return not (
            self.lifecycle_cleanup_pending
            or self.builtin_state_cleanup_pending
            or self.event_bridge_cleanup_pending
            or self.session_port_cleanup_pending
            or self.warmup_cleanup_pending
            or self.downloader_cleanup_pending
            or self.host_shutdown_pending
        )


@dataclass(slots=True)
class _HostActivationState:
    token: HostActivationToken | None = None
    failed_activation: bool = False


_activation_state = _HostActivationState()


def activate_web_host(*, owner_id: str | None = None, service_epoch: int = 0) -> HostActivationToken:
    """Install all required Host stages and publish only a committed token."""

    if owner_id is not None and (type(owner_id) is not str or not owner_id):
        raise RuntimeError("Nexus Web Host owner identity is invalid.")
    if type(service_epoch) is not int or service_epoch < 0:
        raise RuntimeError("Nexus Web Host service generation is invalid.")
    current = _activation_state.token
    if current is not None:
        if (
            current.activation_committed
            and not current.deactivation_started
            and not _activation_state.failed_activation
        ):
            if current.owner_id == owner_id and current.service_epoch == service_epoch:
                return current
            raise RuntimeError("Nexus Web Host is already active for another provider generation.")
        deactivate_web_host(current)

    token = HostActivationToken(owner_id=owner_id, service_epoch=service_epoch)
    active_stage = "lifecycle"
    try:
        install_web_host_lifecycle_hooks()
        token.lifecycle_cleanup_pending = True

        active_stage = "builtin_state"
        install_web_host_builtin_state_providers()
        token.builtin_state_cleanup_pending = True

        active_stage = "event_bridge"
        token.event_bridge_token = install_web_host_event_bridge()
        token.event_bridge_cleanup_pending = True

        active_stage = "session_port"
        token.session_port = install_web_session_host_port(new_web_session_host_port())
        token.session_port_cleanup_pending = True

        active_stage = "warmup"
        install_web_host_runtime_warmup(owner_id=owner_id)
        token.warmup_cleanup_pending = True

        active_stage = "downloader"
        install_web_host_downloader_activity()
        token.downloader_cleanup_pending = True
    except RuntimeError:
        _capture_failed_stage_residual(token, active_stage=active_stage)
        cleanup_errors = _rollback_failed_activation(token)
        if cleanup_errors:
            token.activation_committed = False
            _activation_state.token = token
            _activation_state.failed_activation = True
            _report_cleanup_errors(cleanup_errors, action="activation rollback")
        else:
            _activation_state.token = None
            _activation_state.failed_activation = False
        raise

    token.host_shutdown_pending = True
    token.activation_committed = True
    _activation_state.token = token
    _activation_state.failed_activation = False
    return token


def deactivate_web_host(token: HostActivationToken) -> None:
    """Best-effort reverse cleanup that keeps failed stages retryable."""

    current = _activation_state.token
    if current is not None and current is not token:
        raise RuntimeError("Nexus Web Host activation token does not own the active Host.")
    token.deactivation_started = True

    errors: list[RuntimeError] = []
    if token.warmup_cleanup_pending:
        _run_cleanup_stage(errors, token, "warmup_cleanup_pending", uninstall_web_host_runtime_warmup)
    event_token = token.event_bridge_token or get_web_host_event_bridge_residual_token()
    token.event_bridge_token = event_token
    _stop_new_host_events(errors, token, event_token)
    if token.downloader_cleanup_pending:
        _run_cleanup_stage(errors, token, "downloader_cleanup_pending", stop_web_host_downloader_activity)
    if token.host_shutdown_pending:
        _run_cleanup_stage(errors, token, "host_shutdown_pending", _shutdown_host)
    if token.session_port_cleanup_pending and not token.host_shutdown_pending:
        _run_session_port_cleanup(errors, token)
    if token.event_bridge_cleanup_pending:
        if event_token is None:
            errors.append(RuntimeError("Nexus Web Host event bridge cleanup token is unavailable."))
        else:
            _run_event_bridge_cleanup(errors, token, event_token)
    if token.builtin_state_cleanup_pending:
        _run_cleanup_stage(
            errors,
            token,
            "builtin_state_cleanup_pending",
            uninstall_web_host_builtin_state_providers,
        )
    if token.lifecycle_cleanup_pending:
        _run_cleanup_stage(
            errors,
            token,
            "lifecycle_cleanup_pending",
            uninstall_web_host_lifecycle_hooks,
        )

    _publish_deactivation_result(token)
    if errors:
        _report_cleanup_errors(tuple(errors[1:]), action="deactivation")
        raise errors[0]


def _shutdown_host() -> None:
    result = shutdown_web_host()
    if result.teardown_failed:
        raise RuntimeError("Nexus Web Host runtime teardown remains incomplete.")


def _stop_new_host_events(
    errors: list[RuntimeError],
    token: HostActivationToken,
    event_token: WebHostEventBridgeToken | None,
) -> None:
    if not token.event_bridge_cleanup_pending or event_token is None:
        return
    try:
        stop_web_host_event_bridge(event_token)
    except RuntimeError as exc:
        errors.append(exc)


def _publish_deactivation_result(token: HostActivationToken) -> None:
    if token.cleanup_complete:
        token.activation_committed = False
        if _activation_state.token is token:
            _activation_state.token = None
        _activation_state.failed_activation = False
        return
    _activation_state.token = token
    _activation_state.failed_activation = not token.activation_committed


def get_web_host_activation_token() -> HostActivationToken | None:
    """Return the committed or failed residual token for diagnostics/tests."""

    return _activation_state.token


def install_web_host_downloader_activity() -> None:
    """Register the downloader controller as the last failable activation stage.

    Disk-job recovery is deliberately not part of this stage's success
    condition: the controller only records ``recovery_pending`` here, and the
    first pump on the existing timer performs the actual scan.
    """

    from ..draw_loop import get_web_host_draw_loop_state
    from ..runtime_downloader import new_runtime_downloader_controller

    state = get_web_host_draw_loop_state()
    if state.downloader is not None:
        raise RuntimeError("Nexus Web downloader activity is already installed.")
    controller = new_runtime_downloader_controller()
    state.downloader = controller
    try:
        controller.prepare_recovery()
    except RuntimeError:
        state.downloader = None
        raise


def notify_web_host_downloader_client_bound() -> None:
    """Wake the process downloader after one public plugin binding commits."""

    from ..draw_loop import get_web_host_draw_loop_state, register_web_host_draw_loop

    state = get_web_host_draw_loop_state()
    downloader = state.downloader
    if downloader is not None and downloader.notify_client_bound():
        register_web_host_draw_loop(state=state)


def notify_web_host_downloader_runtime_package_required() -> None:
    """Wake the downloader after a later event confirms package repair is required."""

    from ..draw_loop import get_web_host_draw_loop_state, register_web_host_draw_loop

    state = get_web_host_draw_loop_state()
    downloader = state.downloader
    if downloader is not None and downloader.notify_runtime_package_required():
        register_web_host_draw_loop(state=state)


def stop_web_host_downloader_activity() -> None:
    """Stop the downloader controller following the deactivation ladder."""

    from ...backend.runtime_downloader.picker import uninstall_runtime_zip_picker
    from ..draw_loop import get_web_host_draw_loop_state

    state = get_web_host_draw_loop_state()
    downloader = state.downloader
    errors: list[RuntimeError] = []
    try:
        uninstall_runtime_zip_picker()
    except RuntimeError as exc:
        errors.append(exc)
    if downloader is not None:
        try:
            downloader.stop_for_host_deactivation()
        except RuntimeError as exc:
            errors.append(exc)
        else:
            state.downloader = None
    if errors:
        for cleanup_error in errors[1:]:
            errors[0].add_note(f"Additional downloader cleanup failed: {cleanup_error}")
        raise errors[0]


def web_host_activation_failed() -> bool:
    """Return whether the retained token belongs to a failed activation."""

    return _activation_state.failed_activation


def _capture_failed_stage_residual(token: HostActivationToken, *, active_stage: str) -> None:
    if active_stage == "lifecycle":
        lifecycle_state = get_web_host_lifecycle_state()
        token.lifecycle_cleanup_pending = any(
            handler is not None
            for handler in (
                lifecycle_state.load_pre_handler,
                lifecycle_state.load_post_handler,
                lifecycle_state.load_post_fail_handler,
                lifecycle_state.exit_pre_handler,
            )
        )
        return
    if active_stage == "builtin_state":
        token.builtin_state_cleanup_pending = web_host_builtin_state_cleanup_pending()
        return
    if active_stage == "event_bridge":
        token.event_bridge_token = get_web_host_event_bridge_residual_token()
        token.event_bridge_cleanup_pending = token.event_bridge_token is not None
        return
    if active_stage == "warmup":
        warmup_state = get_web_host_runtime_warmup_state()
        token.warmup_cleanup_pending = warmup_state.timer_registered or warmup_state.policy_installed
        return
    if active_stage == "downloader":
        from ..draw_loop import get_web_host_draw_loop_state

        token.downloader_cleanup_pending = get_web_host_draw_loop_state().downloader is not None


def _run_session_port_cleanup(errors: list[RuntimeError], token: HostActivationToken) -> None:
    port = token.session_port
    if port is None:
        errors.append(RuntimeError("Nexus Web session Host port cleanup token is unavailable."))
        return
    try:
        uninstall_web_session_host_port(port)
    except RuntimeError as exc:
        errors.append(exc)
        return
    token.session_port_cleanup_pending = False
    token.session_port = None


def _rollback_failed_activation(token: HostActivationToken) -> tuple[RuntimeError, ...]:
    token.host_shutdown_pending = False
    try:
        deactivate_web_host(token)
    except RuntimeError as exc:
        return (exc,)
    return ()


def _run_cleanup_stage(
    errors: list[RuntimeError],
    token: HostActivationToken,
    field_name: str,
    cleanup: object,
) -> None:
    if not callable(cleanup):
        raise RuntimeError("Nexus Web Host cleanup stage is not callable.")
    try:
        cleanup()
    except RuntimeError as exc:
        errors.append(exc)
        return
    setattr(token, field_name, False)


def _run_event_bridge_cleanup(
    errors: list[RuntimeError],
    token: HostActivationToken,
    event_token: WebHostEventBridgeToken,
) -> None:
    try:
        uninstall_web_host_event_bridge(event_token)
    except RuntimeError as exc:
        errors.append(exc)
        return
    token.event_bridge_cleanup_pending = False
    token.event_bridge_token = None


def _report_cleanup_errors(errors: tuple[RuntimeError, ...], *, action: str) -> None:
    for index, cleanup_error in enumerate(errors):
        report_exception(
            "WebHostActivation",
            cleanup_error,
            f"Host {action} remains incomplete.",
            throttle_key=f"WebHostActivation:{action.replace(' ', '_')}:{index}",
        )


__all__ = [
    "HostActivationToken",
    "activate_web_host",
    "deactivate_web_host",
    "get_web_host_activation_token",
    "web_host_activation_failed",
]
