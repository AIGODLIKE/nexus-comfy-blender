"""Registration lifecycle for Web host draw handlers and timers."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ..window.registry import WebWindowRecord, WebWindowRegistry
from .port import GatewayWebHostLoopPort
from .runtime import (
    active_area_keys,
    resolve_loop_backend,
    web_host_draw_handler,
    web_host_pump_timer_tick,
)
from .state import WebHostDrawLoopState, clear_loop_fields, get_web_host_draw_loop_state
from .types import DrawCallback, TimerCallback, WebHostLoopBackend, WebHostLoopPort

_PUMP_INTERVAL_SECONDS = 0.05


def tag_closed_record_areas_redraw(
    closed_records: Iterable[WebWindowRecord],
    *,
    backend: WebHostLoopBackend | None = None,
) -> None:
    """Force-tag the areas of just-closed records so the torn-down layer clears.

    Forced because teardown is a one-shot correctness event: a rate-gated tag
    would leave the closed window's last frame visible until unrelated input."""
    area_keys = tuple(dict.fromkeys(record.area_key for record in closed_records if record.area_key is not None))
    if not area_keys:
        return
    active_backend = backend
    if active_backend is None:
        from .backend import BlenderWebHostLoopBackend

        active_backend = BlenderWebHostLoopBackend()
    try:
        active_backend.tag_bindable_redraw(area_keys, force=True)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to tag area redraw after closing Web windows",
            throttle_key="WebHostDrawLoop:close_redraw",
        )


@dataclass(slots=True)
class _DrawLoopRegistrationSnapshot:
    """Pre-registration snapshot of the mutable draw-loop registration fields.

    Blender draw-handler registration is not an atomic transaction, so a failed
    ``register_web_host_draw_loop`` must hand back the exact field values that
    existed before it started mutating shared state. Capturing them in one object
    keeps the restore field set in lockstep with what register touches.
    """

    backend: WebHostLoopBackend | None
    runtime: WebHostLoopPort | None
    registry: WebWindowRegistry | None
    draw_handlers: dict[str, object]
    draw_callback: DrawCallback | None
    timer_registered: bool
    timer_callback: TimerCallback | None

    @classmethod
    def capture(cls, state: WebHostDrawLoopState) -> _DrawLoopRegistrationSnapshot:
        return cls(
            backend=state.backend,
            runtime=state.runtime,
            registry=state.registry,
            draw_handlers=dict(state.draw_handlers),
            draw_callback=state.draw_callback,
            timer_registered=state.timer_registered,
            timer_callback=state.timer_callback,
        )

    def restore(self, state: WebHostDrawLoopState) -> None:
        state.backend = self.backend
        state.runtime = self.runtime
        state.registry = self.registry
        state.draw_handlers = self.draw_handlers
        state.draw_callback = self.draw_callback
        state.timer_registered = self.timer_registered
        state.timer_callback = self.timer_callback


def register_web_host_draw_loop(
    *,
    backend: WebHostLoopBackend | None = None,
    runtime: WebHostLoopPort | None = None,
    registry: WebWindowRegistry | None = None,
    state: WebHostDrawLoopState | None = None,
) -> WebHostDrawLoopState:
    """Register the formal Web host draw handler and helper event timer."""

    active_state = get_web_host_draw_loop_state() if state is None else state
    snapshot = _DrawLoopRegistrationSnapshot.capture(active_state)
    active_backend = resolve_loop_backend(active_state, backend)
    new_draw_handlers: dict[str, object] = {}
    new_timer_callback: TimerCallback | None = None
    try:
        active_state.runtime = runtime
        active_state.registry = registry
        if active_state.registry is not None:
            from ..window.area_lifecycle import reconcile_current_web_host_area_layout

            reconcile_current_web_host_area_layout(registry=active_state.registry, backend=active_backend)
        if not active_state.draw_handlers:
            if active_state.draw_callback is None:
                active_state.draw_callback = lambda: web_host_draw_handler(active_state)
            active_state.draw_handlers = active_backend.add_bindable_draw_handlers(active_state.draw_callback)
            new_draw_handlers = active_state.draw_handlers
        if active_state.timer_callback is None:

            def pump_timer() -> float | None:
                if active_state.timer_callback is not pump_timer:
                    return None
                return web_host_pump_timer_tick(active_state)

            active_state.timer_callback = pump_timer
        # blender silently drops non-persistent timers across a file load, so our
        # own timer_registered flag can lie -- re-check against blender and re-register
        # if it's gone. reuse the same callback object or unregister won't find it.
        timer_registered = active_backend.is_timer_registered(active_state.timer_callback)
        if not active_state.timer_registered or not timer_registered:
            active_backend.register_timer(
                active_state.timer_callback, first_interval=_PUMP_INTERVAL_SECONDS, persistent=True
            )
            active_state.timer_registered = True
            new_timer_callback = active_state.timer_callback
        active_backend.tag_bindable_redraw(active_area_keys(active_state.registry))
    except RuntimeError:
        _rollback_failed_draw_loop_registration(
            active_backend,
            active_state,
            snapshot=snapshot,
            new_draw_handlers=new_draw_handlers,
            new_timer_callback=new_timer_callback,
        )
        raise
    if new_draw_handlers:
        from ..window.layer_coordination import restore_declared_layer_after_web_registration

        restore_declared_layer_after_web_registration()
    return active_state


def resume_draw_loop_after_file_load(
    *, backend: WebHostLoopBackend | None, runtime: WebHostLoopPort | None, registry: WebWindowRegistry | None
) -> None:
    """Restore the loop when background work survived the file switch."""

    state = get_web_host_draw_loop_state()
    active_runtime = GatewayWebHostLoopPort() if runtime is None else runtime
    resume_downloader = state.downloader.resume_after_file_load if state.downloader is not None else None
    if needs_background_loop(active_runtime, resume_downloader):
        register_web_host_draw_loop(backend=backend, runtime=runtime, registry=registry, state=state)


def needs_background_loop(runtime: WebHostLoopPort, downloader_work: Callable[[], bool] | None) -> bool:
    """Check downloader and GPU cleanup work before starting or stopping the loop."""

    try:
        # A file-load notification must reach the downloader even when a draw is pending.
        return (downloader_work is not None and downloader_work()) or runtime.needs_lifecycle_draw_context()
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebHostLifecycle",
            exc,
            "deferring the background work check to the next Web host tick",
            throttle_key="WebHostLifecycle:background_work",
        )
        return True


def _rollback_failed_draw_loop_registration(
    backend: WebHostLoopBackend,
    state: WebHostDrawLoopState,
    *,
    snapshot: _DrawLoopRegistrationSnapshot,
    new_draw_handlers: dict[str, object],
    new_timer_callback: TimerCallback | None,
) -> None:
    if new_timer_callback is not None:
        try:
            backend.unregister_timer(new_timer_callback)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to rollback Web host event timer registration",
                throttle_key="WebHostDrawLoop:rollback_timer",
            )
    if new_draw_handlers:
        try:
            backend.remove_bindable_draw_handlers(new_draw_handlers)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to rollback Web host draw handler registration",
                throttle_key="WebHostDrawLoop:rollback_draw_handler",
            )
    snapshot.restore(state)


def unregister_web_host_draw_loop(
    *,
    backend: WebHostLoopBackend | None = None,
    state: WebHostDrawLoopState | None = None,
) -> WebHostDrawLoopState:
    """Unregister the formal Web host draw handler and helper event timer."""

    active_state = get_web_host_draw_loop_state() if state is None else state
    active_backend = resolve_loop_backend(active_state, backend)
    if active_state.draw_handlers:
        try:
            active_backend.remove_bindable_draw_handlers(active_state.draw_handlers)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to remove Web host draw handler",
                throttle_key="WebHostDrawLoop:unregister_draw_handler",
            )
        active_state.draw_handlers = {}
        active_state.draw_callback = None
    timer_callback = active_state.timer_callback
    timer_is_registered = False
    if timer_callback is not None and active_state.timer_registered:
        try:
            timer_is_registered = active_backend.is_timer_registered(timer_callback)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to query Web host event timer",
                throttle_key="WebHostDrawLoop:is_timer_registered",
            )
    if timer_callback is not None and active_state.timer_registered and timer_is_registered:
        try:
            active_backend.unregister_timer(timer_callback)
        except RuntimeError as exc:
            ignore_exception(
                "WebHostDrawLoop",
                exc,
                "failed to unregister Web host event timer",
                throttle_key="WebHostDrawLoop:unregister_timer",
            )
    clear_loop_fields(active_state)
    return active_state


def raise_web_host_draw_layer(
    *,
    backend: WebHostLoopBackend | None = None,
    state: WebHostDrawLoopState | None = None,
) -> bool:
    """Re-register the Web draw handlers so they paint above other handlers.

    Delegates the generation-aware re-register to the backend, which adds the
    fresh handlers on top while keeping the draw-handler generation stable so the
    just-added handlers are not neutralised by the removal of the previous ones.
    Returns whether the handlers were re-registered (False when nothing is
    registered yet, or when the re-register failed).
    """

    active_state = get_web_host_draw_loop_state() if state is None else state
    callback = active_state.draw_callback
    if not active_state.draw_handlers or callback is None:
        return False
    active_backend = resolve_loop_backend(active_state, backend)
    previous_handlers = active_state.draw_handlers
    try:
        new_handlers = active_backend.raise_bindable_draw_handlers(callback, previous_handlers)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostDrawLoop",
            exc,
            "failed to re-register Web host draw handlers for layer raise",
            throttle_key="WebHostDrawLoop:raise",
        )
        return False
    active_state.draw_handlers = new_handlers
    active_backend.tag_bindable_redraw(active_area_keys(active_state.registry))
    return True


__all__ = [
    "raise_web_host_draw_layer",
    "register_web_host_draw_loop",
    "unregister_web_host_draw_loop",
]
