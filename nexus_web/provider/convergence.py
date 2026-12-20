"""Cold-start provider convergence coordinated through one Blender timer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, TypeGuard, cast

from ..backend.registry import is_timer_registered, register_timer, unregister_timer
from ..contracts.errors import PROVIDER_CANDIDATE_NOT_REGISTERED_MESSAGE, WebRuntimeUnavailableError, report_exception
from ..contracts.thread_affinity import assert_main_thread
from ..identity.resolution import current_owner_id
from ..sharing import process_control_table
from . import registry as provider_registry
from .election import binding_requires_restart
from .hooks import ProviderRecoverySnapshot, WebProviderHook
from .payload_validation import required_int

_CONTROL_KEY: Final = "provider_convergence_v1"
_MARKER: Final = "nexus_web.provider_convergence"
_SCHEMA_VERSION: Final = 1
_TICK_INTERVAL_SECONDS: Final = 0.05
_STABLE_TICKS_REQUIRED: Final = 2
_MAX_TICKS: Final = 8
_TimerCallback = Callable[[], float | None]


def _owner_id() -> str:
    return current_owner_id(package_name=__package__, module_name=__name__)


def _new_state() -> dict[str, object]:
    return {
        "marker": _MARKER,
        "schema_version": _SCHEMA_VERSION,
        "callbacks": {},
        "timer_callback": None,
        "observed_revision": None,
        "stable_ticks": 0,
        "elapsed_ticks": 0,
    }


def _callbacks_are_valid(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    callbacks = cast(dict[object, object], value)
    for owner, items in callbacks.items():
        if not isinstance(owner, str) or not owner or not isinstance(items, list):
            return False
        if not all(callable(callback) for callback in cast(list[object], items)):
            return False
    return True


def _is_timer_callback(value: object) -> TypeGuard[_TimerCallback]:
    return callable(value)


def _is_state(value: object) -> TypeGuard[dict[str, object]]:
    if not isinstance(value, dict):
        return False
    state = cast(dict[str, object], value)
    observed = state.get("observed_revision")
    return (
        state.get("marker") == _MARKER
        and state.get("schema_version") == _SCHEMA_VERSION
        and _callbacks_are_valid(state.get("callbacks"))
        and (state.get("timer_callback") is None or _is_timer_callback(state.get("timer_callback")))
        and (observed is None or type(observed) is int)
        and type(state.get("stable_ticks")) is int
        and type(state.get("elapsed_ticks")) is int
    )


def _state() -> dict[str, object]:
    control = process_control_table()
    raw = control.get(_CONTROL_KEY)
    if raw is None:
        created = _new_state()
        control.setdefault(_CONTROL_KEY, created)
        raw = control[_CONTROL_KEY]
    if not _is_state(raw):
        raise RuntimeError("Nexus Web provider convergence slot is invalid.")
    return raw


def defer_until_converged(callback: Callable[[], None], *, owner_id: str | None = None) -> bool:
    """Run now when ready, otherwise queue until the cold-start election settles."""

    assert_main_thread("ProviderConvergence", "defer_until_converged")
    owner = _owner_id() if owner_id is None else _normalize_owner(owner_id)
    status = provider_start_status(owner_id=owner)
    if status == "ready":
        callback()
        return True
    if status == "restart_required":
        report_exception(
            "ProviderConvergence",
            RuntimeError("Restart Blender to enable the newer NexusUI Web provider."),
            "A newer Nexus Web provider will become active after Blender restarts.",
            throttle_key=f"ProviderConvergence:restart:{owner}",
        )
        return False
    state = _state()
    callbacks = cast(dict[str, list[Callable[[], None]]], state["callbacks"])
    callbacks.setdefault(owner, []).append(callback)
    _ensure_timer(state)
    return False


def cancel_deferred_start(*, owner_id: str | None = None) -> None:
    """Remove callbacks owned by one facade copy and retire an empty timer."""

    assert_main_thread("ProviderConvergence", "cancel_deferred_start")
    owner = _owner_id() if owner_id is None else _normalize_owner(owner_id)
    state = _state()
    callbacks = cast(dict[str, list[Callable[[], None]]], state["callbacks"])
    callbacks.pop(owner, None)
    if callbacks:
        return
    timer_callback = state.get("timer_callback")
    if _is_timer_callback(timer_callback) and is_timer_registered(timer_callback):
        unregister_timer(timer_callback)
    state["timer_callback"] = None
    _reset_observation(state)


def _ensure_timer(state: dict[str, object]) -> None:
    existing = state.get("timer_callback")
    if _is_timer_callback(existing) and is_timer_registered(existing):
        if not getattr(existing, "_nexus_convergence_persistent", False):
            # An older copy can register the shared timer first. Preserve its
            # callback and accumulated observations when making it persistent.
            unregister_timer(existing)
            register_timer(existing, first_interval=0.0, persistent=True)
            vars(existing)["_nexus_convergence_persistent"] = True
        return

    def timer_callback() -> float | None:
        return _tick(state)

    state["timer_callback"] = timer_callback
    _reset_observation(state)
    register_timer(timer_callback, first_interval=0.0, persistent=True)
    vars(timer_callback)["_nexus_convergence_persistent"] = True


def _tick(state: dict[str, object]) -> float | None:
    try:
        registry = provider_registry._registry()
        revision = required_int(registry, "registry_revision")
        observed = state.get("observed_revision")
        state["elapsed_ticks"] = _state_count(state, "elapsed_ticks") + 1
        if observed == revision:
            state["stable_ticks"] = _state_count(state, "stable_ticks") + 1
        else:
            state["observed_revision"] = revision
            state["stable_ticks"] = 0
        if (
            _state_count(state, "stable_ticks") < _STABLE_TICKS_REQUIRED
            and _state_count(state, "elapsed_ticks") < _MAX_TICKS
        ):
            return _TICK_INTERVAL_SECONDS
        converge(reason="cold_start_stable")
        _drain_callbacks(state)
    except (RuntimeError, ValueError, TypeError) as exc:
        report_exception(
            "ProviderConvergence",
            exc,
            "Nexus Web provider cold-start convergence failed.",
            throttle_key="ProviderConvergence:tick",
        )
        cast(dict[str, list[Callable[[], None]]], state["callbacks"]).clear()
    state["timer_callback"] = None
    _reset_observation(state)
    return None


def _drain_callbacks(state: dict[str, object]) -> None:
    callbacks = cast(dict[str, list[Callable[[], None]]], state["callbacks"])
    pending = tuple(callbacks.items())
    callbacks.clear()
    for owner, owner_callbacks in pending:
        status = provider_start_status(owner_id=owner)
        if status != "ready":
            report_exception(
                "ProviderConvergence",
                RuntimeError("Restart Blender to enable the newer NexusUI Web provider."),
                "A newer Nexus Web provider was enabled after active clients were bound.",
                throttle_key=f"ProviderConvergence:restart:{owner}",
            )
            continue
        for callback in tuple(owner_callbacks):
            try:
                callback()
            except (RuntimeError, ValueError, TypeError) as exc:
                report_exception(
                    "ProviderConvergence",
                    exc,
                    "Nexus Web deferred client registration failed.",
                    throttle_key=f"ProviderConvergence:callback:{owner}",
                )


def _reset_observation(state: dict[str, object]) -> None:
    state["observed_revision"] = None
    state["stable_ticks"] = 0
    state["elapsed_ticks"] = 0


def _state_count(state: dict[str, object], key: str) -> int:
    value = state[key]
    if type(value) is not int:
        raise RuntimeError("Nexus Web provider convergence counter is invalid.")
    return value


def _normalize_owner(owner_id: str) -> str:
    normalized = str(owner_id).strip()
    if not normalized or "\0" in normalized:
        raise RuntimeError("Nexus Web provider owner_id is invalid.")
    return normalized


def register_deferred(*, owner_id: str | None = None) -> ProviderRecoverySnapshot:
    """Register a cold-start candidate without activating an interim winner."""

    return provider_registry.register(owner_id=owner_id, defer_activation=True)


def mark_extension_exiting() -> None:
    """Record that Blender is exiting, so unregister stays quiet at teardown.

    The foreign-client refusal protects live plugins when one copy is removed
    manually. During process exit every client dies with the process, so the
    refusal would only print noise while Blender disables extensions.
    """

    assert_main_thread("ProviderRegistry", "mark_extension_exiting")
    provider_registry._registry()["extension_exiting"] = True


def converge(*, reason: str = "cold_start") -> ProviderRecoverySnapshot:
    """Elect the best compatible candidate and publish the bind decision."""

    return provider_registry._converge_registry(reason=reason)


def provider_start_status(*, owner_id: str | None = None) -> str:
    """Return the startup state for one facade copy."""

    assert_main_thread("ProviderRegistry", "provider_start_status")
    owner = _owner_id() if owner_id is None else _normalize_owner(owner_id)
    registry = provider_registry._registry()
    candidate = provider_registry._candidate_for_owner(registry, owner)
    if candidate is None:
        raise RuntimeError(PROVIDER_CANDIDATE_NOT_REGISTERED_MESSAGE)
    provider_registry._select_active_candidate(tuple(provider_registry._candidates(registry).values()))
    if registry.get("convergence_state") != "converged":
        return "waiting"
    active_owner = registry.get("active_owner_id")
    if not isinstance(active_owner, str):
        return "waiting"
    active = provider_registry._candidate_for_owner(registry, active_owner)
    if active is None or not provider_registry._is_compatible_candidate(active):
        return "restart_required"
    if binding_requires_restart(candidate, active):
        return "restart_required"
    return "ready"


def require_bind_provider() -> WebProviderHook:
    """Resolve the active provider only after this facade may safely bind."""

    status = provider_start_status()
    if status == "waiting":
        raise WebRuntimeUnavailableError("Nexus Web provider candidates are still converging.")
    if status == "restart_required":
        raise WebRuntimeUnavailableError("Restart Blender to enable the newer NexusUI Web provider.")
    return provider_registry.require_current_provider()


__all__ = [
    "mark_extension_exiting",
    "cancel_deferred_start",
    "converge",
    "defer_until_converged",
    "provider_start_status",
    "register_deferred",
    "require_bind_provider",
]
