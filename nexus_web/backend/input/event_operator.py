"""Blender backend event operator helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from time import monotonic
from types import ModuleType
from typing import Protocol, TypedDict, TypeGuard, cast

from ...contracts.errors import ignore_exception
from ...identity.resolution import shared_namespace
from ...identity.runtime import PYTHON_PACKAGE
from .. import environment, registry

_EventOperatorCallback = Callable[[object, object], set[str]]
_EventOperatorTimerPredicate = Callable[[int], bool]


class _EventTimerOwner(Protocol):
    _nexus_event_timer: object | None
    _nexus_next_timer_sample_at: float


class _WindowRuntime(TypedDict):
    generation: int
    phase: str
    starting_generation: int | None


class _EventOperatorRuntime(TypedDict):
    operator_class: type[object] | None
    owner_token: object | None
    enabled: bool
    callback: _EventOperatorCallback | None
    timer_predicate: _EventOperatorTimerPredicate | None
    windows: dict[int, _WindowRuntime]


_HOST_NAMESPACE = shared_namespace("backend")
_EVENT_OPERATOR_STATE_NAME = "event_operator"
_PHASE_STOPPED = "stopped"
_PHASE_STARTING = "starting"
_PHASE_RUNNING = "running"
_POINTER_SAMPLE_TIMER_SECONDS = 1.0 / 144.0
_EVENT_OPERATOR_OWNER = object()
_local_event_operator_class: type[object] | None = None


def _new_runtime() -> _EventOperatorRuntime:
    return {
        "operator_class": None,
        "owner_token": None,
        "enabled": False,
        "callback": None,
        "timer_predicate": None,
        "windows": {},
    }


def _runtime() -> _EventOperatorRuntime:
    # Local import avoids the backend -> sharing -> backend import cycle.
    from ...sharing import get_or_create_owned_state

    raw: object = get_or_create_owned_state(
        namespace=_HOST_NAMESPACE,
        name=_EVENT_OPERATOR_STATE_NAME,
        state_kind="backend.event_operator",
        state_abi=1,
        factory=_new_runtime,
    )
    if not _is_event_operator_runtime(raw):
        raise RuntimeError("Shared event operator state must be a dictionary.")
    raw.setdefault("operator_class", None)
    raw.setdefault("owner_token", None)
    raw.setdefault("enabled", False)
    raw.setdefault("callback", None)
    raw.setdefault("timer_predicate", None)
    raw.setdefault("windows", {})
    return raw


def _is_event_operator_runtime(value: object) -> TypeGuard[_EventOperatorRuntime]:
    return isinstance(value, dict)


def install_web_host_event_operator(
    callback: _EventOperatorCallback,
    *,
    should_run_timer: _EventOperatorTimerPredicate | None = None,
) -> bool:
    """Register the modal operator class and current callback.

    Target Blender windows are started separately through
    :func:`ensure_web_host_event_operator`.
    """

    global _local_event_operator_class

    module = environment.load_bpy_module()
    if module is None:
        return False
    state = _runtime()
    state["callback"] = callback
    state["timer_predicate"] = should_run_timer
    state["enabled"] = True
    state["owner_token"] = _EVENT_OPERATOR_OWNER
    shared_class = state["operator_class"]
    if shared_class is not None and registry.is_blender_class_registered(shared_class):
        return True
    if shared_class is not None:
        state["operator_class"] = None
        state["windows"].clear()
    local_class = _local_event_operator_class
    if local_class is not None and registry.is_blender_class_registered(local_class):
        state["operator_class"] = local_class
        return True
    if local_class is not None:
        _local_event_operator_class = None
        state["windows"].clear()
    operator_base = getattr(getattr(module, "types", None), "Operator", None)
    if operator_base is None:
        state["enabled"] = False
        raise RuntimeError("Blender operator base type is unavailable.")
    operator_class = _build_event_operator_class(operator_base)
    _register_event_operator_class(state, operator_class)
    return True


def _build_event_operator_class(operator_base: type[object]) -> type[object]:
    """Build the Blender class while keeping install orchestration compact."""

    class NexusWebHostEventOperator(operator_base):  # type: ignore[misc, valid-type]
        bl_idname = f"{PYTHON_PACKAGE}.host_events"
        bl_label = "Nexus Web Host Events"
        bl_options = {"INTERNAL"}

        def modal(self, context: object, event: object) -> set[str]:
            runtime = _runtime()
            window_pointer = int(getattr(self, "_nexus_window_pointer", 0))
            generation = int(getattr(self, "_nexus_generation", 0))
            if not _instance_is_current(runtime, window_pointer=window_pointer, generation=generation):
                _remove_event_timer(self, context)
                return {"CANCELLED"}
            callback = runtime["callback"]
            if callback is None:
                _remove_event_timer(self, context)
                _mark_instance_stopped(runtime, window_pointer=window_pointer, generation=generation)
                return {"CANCELLED"}
            is_timer = str(getattr(event, "type", "")) == "TIMER"
            if is_timer:
                _sync_event_timer(self, context, runtime=runtime, window_pointer=window_pointer)
                if not _timer_sample_due(self):
                    return {"PASS_THROUGH"}
            result = callback(context, event)
            _sync_event_timer(self, context, runtime=runtime, window_pointer=window_pointer)
            if "CANCELLED" in result:
                _remove_event_timer(self, context)
                _mark_instance_stopped(runtime, window_pointer=window_pointer, generation=generation)
            elif is_timer:
                return {"PASS_THROUGH"}
            return result

        def invoke(self, context: object, event: object) -> set[str]:
            del event
            runtime = _runtime()
            window_pointer = _window_pointer_from_context(context)
            window_state = runtime["windows"].get(window_pointer)
            if (
                not runtime["enabled"]
                or window_state is None
                or window_state["phase"] != _PHASE_STARTING
                or window_state["starting_generation"] is None
            ):
                return {"CANCELLED"}
            window_manager = getattr(context, "window_manager", None)
            modal_handler_add = getattr(window_manager, "modal_handler_add", None)
            if not callable(modal_handler_add):
                return {"CANCELLED"}
            generation = window_state["starting_generation"]
            self._nexus_window_pointer = window_pointer
            self._nexus_generation = generation
            self._nexus_event_timer = None
            modal_handler_add(self)
            window_state["generation"] = generation
            window_state["starting_generation"] = None
            window_state["phase"] = _PHASE_RUNNING
            _sync_event_timer(self, context, runtime=runtime, window_pointer=window_pointer)
            return {"RUNNING_MODAL"}

        def cancel(self, context: object) -> None:
            runtime = _runtime()
            window_pointer = int(getattr(self, "_nexus_window_pointer", 0))
            generation = int(getattr(self, "_nexus_generation", 0))
            _remove_event_timer(self, context)
            _mark_instance_stopped(runtime, window_pointer=window_pointer, generation=generation)

    return NexusWebHostEventOperator


def _register_event_operator_class(
    state: _EventOperatorRuntime,
    operator_class: type[object],
) -> None:
    global _local_event_operator_class

    state["operator_class"] = operator_class
    _local_event_operator_class = operator_class
    try:
        registry.register_blender_class(operator_class)
    except (RuntimeError, TypeError) as install_error:
        state["enabled"] = False
        state["callback"] = None
        state["timer_predicate"] = None
        state["windows"].clear()
        try:
            _unregister_event_operator_class(operator_class)
        except RuntimeError as cleanup_error:
            ignore_exception(
                "NexusWebBackend",
                cleanup_error,
                "failed to rollback Web host event operator registration",
                throttle_key="NexusWebBackend:event_operator_rollback",
            )
        else:
            state["operator_class"] = None
            state["owner_token"] = None
            _local_event_operator_class = None
        if isinstance(install_error, RuntimeError):
            raise
        raise RuntimeError("Blender event operator class registration failed.") from install_error


def _unregister_event_operator_class(operator_class: type[object]) -> None:
    try:
        registry.unregister_blender_class(operator_class)
    except RuntimeError as unregister_error:
        try:
            still_registered = registry.is_blender_class_registered(operator_class)
        except RuntimeError as query_error:
            raise unregister_error from query_error
        if still_registered:
            raise unregister_error from None


def ensure_web_host_event_operator(window_pointer: int, *, refront: bool = False) -> bool:
    """Ensure one current modal instance for a specific Blender window."""

    pointer = int(window_pointer)
    if pointer <= 0:
        return False
    module = environment.load_bpy_module()
    state = _runtime()
    if module is None or state["operator_class"] is None or not state["enabled"]:
        return False
    window_state = state["windows"].setdefault(pointer, _new_window_runtime())
    if window_state["phase"] == _PHASE_STARTING:
        return False
    if window_state["phase"] == _PHASE_RUNNING and not refront:
        return True
    previous_phase = window_state["phase"]
    previous_generation = window_state["generation"]
    candidate_generation = previous_generation + 1
    window_state["phase"] = _PHASE_STARTING
    window_state["starting_generation"] = candidate_generation
    started = False
    try:
        started = _start_web_host_event_operator(module, window_pointer=pointer)
    finally:
        committed = started and _start_committed(
            state,
            window_pointer=pointer,
            candidate_generation=candidate_generation,
        )
        if not committed:
            window_state["phase"] = previous_phase
            window_state["generation"] = previous_generation
            window_state["starting_generation"] = None
    return committed


def _start_committed(
    state: _EventOperatorRuntime,
    *,
    window_pointer: int,
    candidate_generation: int,
) -> bool:
    window_state = state["windows"].get(window_pointer)
    return (
        window_state is not None
        and window_state["phase"] == _PHASE_RUNNING
        and window_state["generation"] == candidate_generation
        and window_state["starting_generation"] is None
    )


def bring_web_host_event_operators_to_front(window_pointers: Iterable[int]) -> bool:
    """Refront all requested Web event operators as one layer operation."""

    state = _runtime()
    if state["operator_class"] is None or not state["enabled"]:
        return False
    pointers = tuple(sorted({int(pointer) for pointer in window_pointers if int(pointer) > 0}))
    outcomes = tuple(ensure_web_host_event_operator(pointer, refront=True) for pointer in pointers)
    return all(outcomes)


def reconcile_web_host_event_operator_windows(window_pointers: Iterable[int]) -> bool:
    """Ensure the live target set and retire records for windows no longer used."""

    requested = {int(pointer) for pointer in window_pointers if int(pointer) > 0}
    state = _runtime()
    for pointer in tuple(state["windows"]):
        if pointer not in requested:
            state["windows"].pop(pointer, None)
    outcomes = tuple(ensure_web_host_event_operator(pointer) for pointer in sorted(requested))
    return all(outcomes)


def invalidate_web_host_event_operator_windows() -> None:
    """Invalidate readiness after Blender discards modal handlers."""

    state = _runtime()
    for window_state in state["windows"].values():
        window_state["generation"] += 1
        window_state["phase"] = _PHASE_STOPPED
        window_state["starting_generation"] = None


def web_host_event_operator_window_pointers() -> tuple[int, ...]:
    """Return windows whose current event instance is recorded as running."""

    state = _runtime()
    return tuple(
        sorted(pointer for pointer, window_state in state["windows"].items() if window_state["phase"] == _PHASE_RUNNING)
    )


def _new_window_runtime() -> _WindowRuntime:
    return {
        "generation": 0,
        "phase": _PHASE_STOPPED,
        "starting_generation": None,
    }


def _instance_is_current(
    runtime: _EventOperatorRuntime,
    *,
    window_pointer: int,
    generation: int,
) -> bool:
    if not runtime["enabled"]:
        return False
    window_state = runtime["windows"].get(window_pointer)
    return (
        window_state is not None
        and window_state["phase"] == _PHASE_RUNNING
        and window_state["generation"] == generation
    )


def _mark_instance_stopped(
    runtime: _EventOperatorRuntime,
    *,
    window_pointer: int,
    generation: int,
) -> None:
    window_state = runtime["windows"].get(window_pointer)
    if window_state is None or window_state["generation"] != generation:
        return
    window_state["phase"] = _PHASE_STOPPED
    window_state["starting_generation"] = None


def _sync_event_timer(
    operator: object,
    context: object,
    *,
    runtime: _EventOperatorRuntime,
    window_pointer: int,
) -> None:
    predicate = runtime["timer_predicate"]
    if predicate is None or not predicate(window_pointer):
        _remove_event_timer(operator, context)
        return
    _ensure_event_timer(operator, context)


def _ensure_event_timer(operator: object, context: object) -> None:
    timer_owner = _event_timer_owner(operator)
    if timer_owner._nexus_event_timer is not None:
        return
    window_manager = getattr(context, "window_manager", None)
    event_timer_add = getattr(window_manager, "event_timer_add", None)
    if not callable(event_timer_add):
        return
    try:
        timer_owner._nexus_event_timer = event_timer_add(
            _POINTER_SAMPLE_TIMER_SECONDS,
            window=getattr(context, "window", None),
        )
        timer_owner._nexus_next_timer_sample_at = 0.0
    except (RuntimeError, TypeError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to start Web host pointer sample timer",
            throttle_key="NexusWebBackend:event_operator_timer_start",
        )


def _remove_event_timer(operator: object, context: object) -> None:
    if not hasattr(operator, "_nexus_event_timer"):
        return
    timer_owner = cast(_EventTimerOwner, operator)
    timer = timer_owner._nexus_event_timer
    if timer is None:
        return
    timer_owner._nexus_event_timer = None
    window_manager = getattr(context, "window_manager", None)
    event_timer_remove = getattr(window_manager, "event_timer_remove", None)
    if not callable(event_timer_remove):
        return
    try:
        event_timer_remove(timer)
    except RuntimeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to stop Web host pointer sample timer",
            throttle_key="NexusWebBackend:event_operator_timer_stop",
        )


def _event_timer_owner(operator: object) -> _EventTimerOwner:
    timer_owner = cast(_EventTimerOwner, operator)
    if not hasattr(operator, "_nexus_event_timer"):
        timer_owner._nexus_event_timer = None
    return timer_owner


def _timer_sample_due(operator: object) -> bool:
    # Blender exposes no timer identity on Event. Sample only while our timer
    # is active, bound the rate, and leave timer events available to other tools.
    owner = _event_timer_owner(operator)
    if owner._nexus_event_timer is None:
        return False
    now = monotonic()
    deadline = owner._nexus_next_timer_sample_at or now
    if now < deadline:
        return False
    elapsed_intervals = int((now - deadline) // _POINTER_SAMPLE_TIMER_SECONDS) + 1
    owner._nexus_next_timer_sample_at = deadline + elapsed_intervals * _POINTER_SAMPLE_TIMER_SECONDS
    return True


def _start_web_host_event_operator(module: ModuleType, *, window_pointer: int) -> bool:
    target = _resolve_window(module, window_pointer=window_pointer)
    if target is None:
        return False
    context = getattr(module, "context", None)
    temp_override = getattr(context, "temp_override", None)
    screen = getattr(target, "screen", None)
    if not callable(temp_override) or screen is None:
        return False
    ops_namespace = getattr(getattr(module, "ops", None), "nexus_web", None)
    start_operator = getattr(ops_namespace, "host_events", None)
    if not callable(start_operator):
        return False
    try:
        override = cast(
            AbstractContextManager[object],
            temp_override(window=target, screen=screen),
        )
        with override:
            result = start_operator("INVOKE_DEFAULT")
    except RuntimeError as exc:
        if _operator_poll_context_missing_window(exc):
            return False
        raise
    return _operator_result_contains(result, "RUNNING_MODAL")


def _resolve_window(module: ModuleType, *, window_pointer: int) -> object | None:
    context = getattr(module, "context", None)
    window_manager = getattr(context, "window_manager", None)
    windows = getattr(window_manager, "windows", ())
    if not _is_object_iterable(windows):
        return None
    for window in windows:
        if _window_pointer(window) == window_pointer and getattr(window, "screen", None) is not None:
            return window
    return None


def _is_object_iterable(value: object) -> TypeGuard[Iterable[object]]:
    return isinstance(value, Iterable)


def _window_pointer_from_context(context: object) -> int:
    return _window_pointer(getattr(context, "window", None))


def _window_pointer(window: object | None) -> int:
    as_pointer = getattr(window, "as_pointer", None)
    if not callable(as_pointer):
        return 0
    value = as_pointer()
    if not isinstance(value, int) or isinstance(value, bool):
        return 0
    return int(value)


# INTENTIONAL_LOCAL_COPY: These two tiny Blender operator guards also live in
# resource_file_dialog.py; keeping each backend self-contained avoids a utility module for two call sites.
def _operator_poll_context_missing_window(exc: RuntimeError) -> bool:
    message = str(exc)
    return "poll()" in message and "window" in message


def _operator_result_contains(result: object, expected: str) -> bool:
    if isinstance(result, (set, frozenset)):
        return expected in result
    return False


def uninstall_web_host_event_operator() -> None:
    """Uninstall the modal event operator used by the formal Web host."""

    global _local_event_operator_class

    state = _runtime()
    if state["owner_token"] is not _EVENT_OPERATOR_OWNER:
        return
    operator_class = state["operator_class"]
    state["enabled"] = False
    state["callback"] = None
    state["timer_predicate"] = None
    state["windows"].clear()
    if operator_class is None:
        state["owner_token"] = None
        return
    _unregister_event_operator_class(operator_class)
    state["operator_class"] = None
    state["owner_token"] = None
    if _local_event_operator_class is operator_class:
        _local_event_operator_class = None
