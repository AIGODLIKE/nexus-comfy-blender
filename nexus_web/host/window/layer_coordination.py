"""Cross-host viewport layer coordination for Nexus UI Web."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypedDict, TypeGuard

from ...contracts.errors import ignore_exception
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from ...sharing.cross_host import get_cross_host_value, set_cross_host_value

VIEWPORT_LAYER_TOP_KEY = "nexus_viewport_cohost.top"
WEB_REASSERT_KEY = "nexus_viewport_cohost.reassert.web"
CORE_REASSERT_KEY = "nexus_viewport_cohost.reassert.core"
WEB_LAYER = "web"
CORE_LAYER = "core"

_HOST_NAMESPACE = shared_namespace("host")
_LAYER_STATE_NAME = "layer_coordination"
_WEB_CAPABILITY_OWNER = object()


class _LayerState(TypedDict):
    ordering_dirty: bool
    reasserting: bool


class _CapabilityRecord(TypedDict):
    owner_token: object
    callback: Callable[[], bool]


@dataclass(frozen=True, slots=True)
class WebLayerRaiseResult:
    """Outcome of one Web-layer activation transaction."""

    previous: str | None
    success: bool
    already_on_top: bool = False
    raised_draw: bool = False
    fronted_operators: bool = False
    rolled_back_peer: bool = False


def _new_layer_state() -> _LayerState:
    return {"ordering_dirty": False, "reasserting": False}


def _layer_state() -> _LayerState:
    raw: object = get_or_create_owned_state(
        namespace=_HOST_NAMESPACE,
        name=_LAYER_STATE_NAME,
        state_kind="host.layer_coordination",
        state_abi=1,
        factory=_new_layer_state,
    )
    if not _is_layer_state(raw):
        raise RuntimeError("Shared layer coordination state must be a dictionary.")
    raw.setdefault("ordering_dirty", False)
    raw.setdefault("reasserting", False)
    return raw


def _is_layer_state(value: object) -> TypeGuard[_LayerState]:
    return isinstance(value, dict)


def _read_top() -> str | None:
    value = get_cross_host_value(VIEWPORT_LAYER_TOP_KEY)
    return value if isinstance(value, str) and value in {CORE_LAYER, WEB_LAYER} else None


def _write_top(value: str) -> None:
    set_cross_host_value(VIEWPORT_LAYER_TOP_KEY, value)


def _capability_callback(key: str) -> Callable[[], bool] | None:
    raw = get_cross_host_value(key)
    if not _is_str_object_dict(raw):
        return None
    callback = raw.get("callback")
    return callback if _is_reassert_callback(callback) else None


def publish_web_layer_capability() -> None:
    """Publish the current Web reassert callback under the neutral contract."""

    current = get_cross_host_value(WEB_REASSERT_KEY)
    if _is_str_object_dict(current) and current.get("owner_token") is _WEB_CAPABILITY_OWNER:
        current["callback"] = reassert_web_layer
        return
    capability: _CapabilityRecord = {
        "owner_token": _WEB_CAPABILITY_OWNER,
        "callback": reassert_web_layer,
    }
    set_cross_host_value(WEB_REASSERT_KEY, capability)


def unpublish_web_layer_capability() -> None:
    """Clear only the capability published by this module generation."""

    raw = get_cross_host_value(WEB_REASSERT_KEY)
    if not _is_str_object_dict(raw) or raw.get("owner_token") is not _WEB_CAPABILITY_OWNER:
        return
    set_cross_host_value(WEB_REASSERT_KEY, None)


def _active_web_window_pointers() -> tuple[int, ...]:
    from ..draw_loop import get_web_host_draw_loop_state
    from .registry import get_web_window_registry

    pointers = {
        record.area_key.window_pointer
        for record in get_web_window_registry().list_records()
        if record.session_id is not None and record.area_key is not None
    }
    try:
        downloader = get_web_host_draw_loop_state().downloader
    except RuntimeError:
        downloader = None
    try:
        if downloader is not None and downloader.has_active_work():
            panel = downloader.panel_state()
            if panel is not None and panel.window_pointer > 0:
                pointers.add(panel.window_pointer)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostLayer",
            exc,
            "failed to read runtime downloader activity while collecting Web windows",
            throttle_key="WebHostLayer:downloader_windows",
        )
    return tuple(sorted(pointers))


def _raise_draw() -> bool:
    from ..draw_loop import raise_web_host_draw_layer

    return raise_web_host_draw_layer()


def _front_operators(window_pointers: tuple[int, ...]) -> bool:
    from ...backend import bring_web_host_event_operators_to_front

    return bring_web_host_event_operators_to_front(window_pointers)


def reassert_web_layer(
    *,
    active_window_pointers: Callable[[], tuple[int, ...]] = _active_web_window_pointers,
    raise_draw: Callable[[], bool] = _raise_draw,
    front_operators: Callable[[tuple[int, ...]], bool] = _front_operators,
) -> bool:
    """Reassert the whole Web layer without changing logical ownership."""

    state = _layer_state()
    state["reasserting"] = True
    try:
        window_pointers = active_window_pointers()
        if not window_pointers:
            return True
        raised = raise_draw()
        fronted = front_operators(window_pointers)
        return raised and fronted
    finally:
        state["reasserting"] = False


def ensure_web_layer_on_top(
    *,
    read_top: Callable[[], str | None] = _read_top,
    write_top: Callable[[str], None] = _write_top,
    reassert: Callable[[], bool] = reassert_web_layer,
    read_peer: Callable[[], Callable[[], bool] | None] | None = None,
    publish: Callable[[], None] = publish_web_layer_capability,
) -> WebLayerRaiseResult:
    """Activate Web only after its actual draw/event order has converged."""

    publish()
    state = _layer_state()
    previous = read_top()
    if previous == WEB_LAYER and not state["ordering_dirty"]:
        return WebLayerRaiseResult(previous=previous, success=True, already_on_top=True)
    peer_callback = _capability_callback(CORE_REASSERT_KEY) if read_peer is None else read_peer()
    rollback_peer = peer_callback if previous == CORE_LAYER else None
    needs_reassert = state["ordering_dirty"] or previous == CORE_LAYER or peer_callback is not None
    if needs_reassert:
        try:
            converged = reassert()
        except (RuntimeError, TypeError):
            state["ordering_dirty"] = True
            _call_reassert(rollback_peer)
            raise
        if not converged:
            state["ordering_dirty"] = True
            rolled_back = _call_reassert(rollback_peer)
            return WebLayerRaiseResult(
                previous=previous,
                success=False,
                rolled_back_peer=rolled_back,
            )
    try:
        write_top(WEB_LAYER)
    except (RuntimeError, TypeError):
        state["ordering_dirty"] = True
        _call_reassert(rollback_peer)
        raise
    state["ordering_dirty"] = False
    return WebLayerRaiseResult(
        previous=previous,
        success=True,
        raised_draw=needs_reassert,
        fronted_operators=needs_reassert,
    )


def restore_declared_layer_after_web_registration(
    *,
    read_top: Callable[[], str | None] = _read_top,
    read_peer: Callable[[], Callable[[], bool] | None] | None = None,
    publish: Callable[[], None] = publish_web_layer_capability,
) -> bool:
    """Restore the declared peer after a Web handler registration changed order."""

    publish()
    state = _layer_state()
    if state["reasserting"]:
        return True
    state["ordering_dirty"] = True
    declared = read_top()
    if declared in {None, WEB_LAYER}:
        state["ordering_dirty"] = False
        return True
    peer_callback = _capability_callback(CORE_REASSERT_KEY) if read_peer is None else read_peer()
    restored = _call_reassert(peer_callback)
    state["ordering_dirty"] = not restored
    return restored


def web_layer_ordering_dirty() -> bool:
    return _layer_state()["ordering_dirty"]


def _call_reassert(callback: Callable[[], bool] | None) -> bool:
    if callback is None:
        return False
    try:
        return bool(callback())
    except (RuntimeError, TypeError) as exc:
        from ...contracts.errors import ignore_exception

        ignore_exception(
            "WebHostLayerCoordination",
            exc,
            "failed to reassert peer viewport layer",
            throttle_key="WebHostLayerCoordination:peer_reassert",
        )
        return False


def _is_str_object_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _is_reassert_callback(value: object) -> TypeGuard[Callable[[], bool]]:
    return callable(value)


__all__ = [
    "CORE_LAYER",
    "CORE_REASSERT_KEY",
    "VIEWPORT_LAYER_TOP_KEY",
    "WEB_LAYER",
    "WEB_REASSERT_KEY",
    "WebLayerRaiseResult",
    "ensure_web_layer_on_top",
    "publish_web_layer_capability",
    "reassert_web_layer",
    "restore_declared_layer_after_web_registration",
    "unpublish_web_layer_capability",
    "web_layer_ordering_dirty",
]
