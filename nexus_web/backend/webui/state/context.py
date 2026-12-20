"""Blender context hints for host-owned WebUI state providers."""

from __future__ import annotations

import contextvars
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import cast

from ....contracts.errors import ignore_exception
from ....contracts.json import JSONValue
from ... import environment


@dataclass(frozen=True, slots=True)
class BlenderStateContextHint:
    """Stable Blender context copied from the Web host window binding."""

    window_token: str
    window_pointer: int
    scene_id: str
    view_layer_id: str
    generation: str


@dataclass(frozen=True, slots=True)
class BlenderStatePollTarget:
    """One builtin state subscription target used by dirty polling."""

    state_key: str
    canonical_key: str
    query: Mapping[str, JSONValue]
    fields: tuple[str, ...]
    connection_epoch: int
    context_hint: BlenderStateContextHint | None = None


@dataclass(frozen=True, slots=True)
class BlenderStateFingerprint:
    """One dirty fingerprint for a concrete builtin state target."""

    target_key: str
    state_key: str
    value: tuple[JSONValue, ...]


_current_blender_state_context: contextvars.ContextVar[BlenderStateContextHint | None] = contextvars.ContextVar(
    "nexus_web_current_blender_state_context",
    default=None,
)


@contextmanager
def bind_blender_state_context_hint(
    hint: BlenderStateContextHint | None,
) -> Iterator[BlenderStateContextHint | None]:
    """Bind the Blender context hint while a builtin provider runs."""

    token = _current_blender_state_context.set(hint)
    try:
        yield hint
    finally:
        _current_blender_state_context.reset(token)


def current_blender_state_context_hint() -> BlenderStateContextHint | None:
    """Return the bound Blender context hint, if any."""

    return _current_blender_state_context.get()


def snapshot_blender_state_context_for_area(
    *,
    window_pointer: int,
    area_pointer: int,
) -> BlenderStateContextHint | None:
    """Resolve one Web host area key to a Blender scene/view-layer hint."""

    bpy = environment.load_bpy_module()
    if bpy is None:
        return None
    try:
        match = _find_window(bpy, window_pointer)
        if match is not None:
            window, token = match
            if _window_has_area(window, area_pointer=area_pointer):
                return _hint_for_window(window, window_token=token, window_pointer=window_pointer)
    except (RuntimeError, TypeError, ReferenceError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to resolve Blender WebUI state context",
            throttle_key="NexusWebBackend:webui_state_context",
        )
    return None


def _find_window(bpy: object, pointer: int) -> tuple[object, str] | None:
    for manager_index, manager in enumerate(_iter_collection_items(_window_managers(bpy))):
        for window_index, window in enumerate(_iter_collection_items(getattr(manager, "windows", ()))):
            if _object_pointer(window) == pointer:
                return window, f"window:{manager_index}:{window_index}"
    return None


def current_action_window(bpy: object) -> object | None:
    """Find the current Blender window for an action without relying on its list index."""

    hint = current_blender_state_context_hint()
    if hint is None:
        return getattr(getattr(bpy, "context", None), "window", None)
    match = _find_window(bpy, hint.window_pointer)
    return match[0] if match is not None else None


def _hint_for_window(window: object, *, window_token: str, window_pointer: int) -> BlenderStateContextHint | None:
    scene = getattr(window, "scene", None)
    view_layer = getattr(window, "view_layer", None)
    if scene is None or view_layer is None:
        return None
    try:
        scene_id = _scene_id(scene)
        view_layer_id = _view_layer_id(scene, view_layer)
    except RuntimeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to read Blender WebUI state identity",
            throttle_key="NexusWebBackend:webui_state_identity",
        )
        return None
    generation = f"{window_token}:{scene_id}:{view_layer_id}"
    return BlenderStateContextHint(
        window_token=window_token,
        window_pointer=window_pointer,
        scene_id=scene_id,
        view_layer_id=view_layer_id,
        generation=generation,
    )


def _window_has_area(window: object, *, area_pointer: int) -> bool:
    screen = getattr(window, "screen", None)
    return any(_object_pointer(area) == area_pointer for area in _iter_collection_items(getattr(screen, "areas", ())))


def _window_managers(bpy: object) -> object:
    return getattr(getattr(bpy, "data", None), "window_managers", ())


def _scene_id(scene: object) -> str:
    return "scene:" + str(_require_session_uid(scene, label="Scene"))


def _view_layer_id(scene: object, view_layer: object) -> str:
    return f"viewlayer:{_scene_id(scene)}:{_name(view_layer)}"


def _name(value: object) -> str:
    return str(getattr(value, "name", ""))


def _require_session_uid(value: object, *, label: str) -> int:
    uid = getattr(value, "session_uid", None)
    if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0:
        return uid
    raise RuntimeError(f"Blender {label} session_uid is not available.")


def _object_pointer(value: object | None) -> int | None:
    if value is None:
        return None
    as_pointer = getattr(value, "as_pointer", None)
    if not callable(as_pointer):
        return None
    try:
        pointer = as_pointer()
    except RuntimeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to read Blender object pointer",
            throttle_key="NexusWebBackend:webui_state_pointer",
        )
        return None
    if not isinstance(pointer, int) or isinstance(pointer, bool) or pointer <= 0:
        return None
    return pointer


def _iter_collection_items(values: object) -> Iterator[object]:
    try:
        return iter(cast(Iterable[object], values))
    except TypeError:
        return iter(())


__all__ = [
    "BlenderStateContextHint",
    "BlenderStateFingerprint",
    "BlenderStatePollTarget",
    "bind_blender_state_context_hint",
    "current_action_window",
    "current_blender_state_context_hint",
    "snapshot_blender_state_context_for_area",
]
