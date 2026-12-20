"""Builtin Blender WebUI actions that mutate Blender state."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType
from typing import cast

from ...contracts.json import JSONValue
from ...public import WebStateQuery
from .. import registry
from ..environment import require_bpy_module
from .state.common import (
    BLENDER_ACTIVE_OBJECT_STATE_KEY,
    BLENDER_OBJECT_STATE_KEY,
    BLENDER_OBJECTS_STATE_KEY,
    BLENDER_SELECTION_STATE_KEY,
    BlenderWebUIStateError,
    ResolvedBlenderContext,
    active_object,
    filtered_sorted_items,
    iter_context_objects,
    object_from_lookup,
    object_id,
    object_item,
    object_lookup_by_id,
    object_selected,
    query_string,
    query_string_list,
    resolve_blender_context,
)
from .state.context import current_action_window

BLENDER_OBJECT_SELECT_ACTION = "blender.object.select"
BLENDER_OBJECT_DELETE_ACTION = "blender.object.delete"
_OBJECT_ACTION_GUARD_KEYS: tuple[str, ...] = (
    BLENDER_ACTIVE_OBJECT_STATE_KEY,
    BLENDER_OBJECTS_STATE_KEY,
    BLENDER_OBJECT_STATE_KEY,
    BLENDER_SELECTION_STATE_KEY,
)


_operator_class: type[object] | None = None
_authorized_write: Callable[[], object] | None = None


@dataclass(frozen=True, slots=True)
class BlenderWebUIActionContext:
    """Backend action context translated from the runtime state guard."""

    state_key: str
    query: Mapping[str, JSONValue]
    member_ids: frozenset[str]


@dataclass(frozen=True, slots=True)
class BlenderWebUIActionSpec:
    """Runtime-neutral declaration for one builtin Blender action."""

    name: str
    handler: BlenderWebUIActionHandler
    invalidates: tuple[str, ...]
    allowed_state_keys: tuple[str, ...]


BlenderWebUIActionHandler = Callable[[JSONValue, BlenderWebUIActionContext], JSONValue | Callable[[], JSONValue]]


def blender_webui_action_specs() -> tuple[BlenderWebUIActionSpec, ...]:
    """Return the builtin action declarations for host injection."""

    return (
        BlenderWebUIActionSpec(
            name=BLENDER_OBJECT_SELECT_ACTION,
            handler=_select_object_action,
            invalidates=(
                BLENDER_ACTIVE_OBJECT_STATE_KEY,
                BLENDER_OBJECTS_STATE_KEY,
                BLENDER_SELECTION_STATE_KEY,
            ),
            allowed_state_keys=_OBJECT_ACTION_GUARD_KEYS,
        ),
        BlenderWebUIActionSpec(
            name=BLENDER_OBJECT_DELETE_ACTION,
            handler=_delete_object_action,
            invalidates=(
                BLENDER_ACTIVE_OBJECT_STATE_KEY,
                BLENDER_OBJECTS_STATE_KEY,
                BLENDER_OBJECT_STATE_KEY,
                BLENDER_SELECTION_STATE_KEY,
            ),
            allowed_state_keys=_OBJECT_ACTION_GUARD_KEYS,
        ),
    )


def _select_object_action(payload: JSONValue, context: BlenderWebUIActionContext) -> JSONValue:
    _bpy, resolved, obj = _resolve_guarded_object(_payload_object_id(payload), context)
    for candidate in iter_context_objects(resolved):
        _select_set(candidate, False, resolved=resolved)
    _select_set(obj, True, resolved=resolved)
    _set_active_object(resolved, obj)
    return {"id": object_id(obj), "selected": True}


def _delete_object_action(payload: JSONValue, context: BlenderWebUIActionContext) -> Callable[[], JSONValue]:
    target_id = _payload_object_id(payload)
    _resolve_guarded_object(target_id, context)

    def execute() -> JSONValue:
        bpy, resolved, obj = _resolve_guarded_object(target_id, context)
        _delete_with_undo(bpy, resolved, obj)
        return {"id": target_id, "deleted": True}

    return execute


def _execute_object_delete(_operator: object, _context: object) -> set[str]:
    global _authorized_write
    write, _authorized_write = _authorized_write, None
    if write is None:
        return {"CANCELLED"}
    write()
    return {"FINISHED"}


def register_object_delete_operator() -> None:
    global _operator_class
    if _operator_class is not None:
        return
    bpy = require_bpy_module()
    operator_class = type(
        "NEXUS_WEB_OT_delete_object",
        (bpy.types.Operator,),
        {
            "bl_idname": "nexus_web.delete_object",
            "bl_label": "Delete Web Object",
            "bl_options": {"INTERNAL", "UNDO"},
            "execute": _execute_object_delete,
        },
    )
    # The host rollback must own the class even if Blender raises after registering it.
    _operator_class = operator_class
    try:
        registry.register_blender_class(operator_class)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Blender could not register the object delete operator.") from exc


def unregister_object_delete_operator() -> None:
    global _operator_class
    if _operator_class is None:
        return
    try:
        registry.unregister_blender_class(_operator_class)
    except (RuntimeError, TypeError, ValueError) as exc:
        if registry.is_blender_class_registered(_operator_class):
            raise RuntimeError("Blender could not unregister the object delete operator.") from exc
    _operator_class = None


def _delete_with_undo(bpy: object, resolved: ResolvedBlenderContext, obj: object) -> None:
    context = getattr(bpy, "context", None)
    window = current_action_window(bpy)
    if window is None:
        raise BlenderWebUIStateError("state_not_found", "The Blender window for this deletion is unavailable.")
    wm = getattr(context, "window_manager", None)
    override = getattr(context, "temp_override", None)
    if not callable(override) or getattr(wm, "is_interface_locked", False):
        raise BlenderWebUIStateError("provider_failed", "Blender is not ready to delete objects.")
    if not getattr(obj, "is_editable", False) or getattr(obj, "mode", None) != "OBJECT":
        raise BlenderWebUIStateError("provider_failed", "The target must be editable and in Object Mode.")
    objects = getattr(getattr(bpy, "data", None), "objects", None)
    remove = getattr(objects, "remove", None)
    operator = getattr(getattr(getattr(bpy, "ops", None), "nexus_web", None), "delete_object", None)
    if not callable(remove) or not callable(operator):
        raise BlenderWebUIStateError("provider_failed", "The Blender delete operator is unavailable.")

    try:
        with cast(
            AbstractContextManager[object],
            override(window=window, scene=resolved.scene, view_layer=resolved.view_layer),
        ):
            if getattr(context, "mode", None) != "OBJECT":
                raise BlenderWebUIStateError("provider_failed", "Blender deletion requires Object Mode.")
            _call_delete_operator(operator, partial(remove, obj, do_unlink=True))
    except ReferenceError as exc:
        raise BlenderWebUIStateError("state_not_found", "The Blender object or window is no longer available.") from exc
    except BlenderWebUIStateError:
        raise
    except (TypeError, RuntimeError) as exc:
        raise BlenderWebUIStateError("provider_failed", "Blender could not delete the object.") from exc


def _call_delete_operator(operator: Callable[..., object], write: Callable[[], object]) -> None:
    global _authorized_write
    if _authorized_write is not None:
        raise BlenderWebUIStateError("provider_failed", "A guarded deletion is already running.")
    _authorized_write = write
    try:
        # Blender disables operator undo for Python callers unless explicitly requested.
        result = operator("EXEC_DEFAULT", True)
        if result != {"FINISHED"} or _authorized_write is not None:
            raise BlenderWebUIStateError("provider_failed", "Blender cancelled the deletion.")
    finally:
        _authorized_write = None


def _resolve_guarded_object(
    object_id_value: str,
    context: BlenderWebUIActionContext,
) -> tuple[object, ResolvedBlenderContext, object]:
    if object_id_value not in context.member_ids:
        raise BlenderWebUIStateError("resync_required", "Blender object action source snapshot is stale.")
    if not _guard_allows_object_id(object_id_value, context):
        raise BlenderWebUIStateError("resync_required", "Blender object action state guard is stale.")
    bpy = require_bpy_module()
    resolved = resolve_blender_context(bpy, context.query)
    obj = object_from_lookup(object_lookup_by_id(resolved), object_id_value)
    if obj is None:
        raise BlenderWebUIStateError("state_not_found", "Blender object id is not available.")
    if not _object_matches_guard_semantics(obj, object_id_value, context=context, resolved=resolved):
        raise BlenderWebUIStateError("resync_required", "Blender object action state guard is stale.")
    return bpy, resolved, obj


def _payload_object_id(payload: JSONValue) -> str:
    if not isinstance(payload, dict):
        raise BlenderWebUIStateError("invalid_params", "Blender object action payload must be an object.")
    value = payload.get("id")
    if not isinstance(value, str) or not value:
        raise BlenderWebUIStateError("invalid_params", "Blender object action id is required.")
    return value


def _guard_allows_object_id(object_id_value: str, context: BlenderWebUIActionContext) -> bool:
    if context.state_key == BLENDER_OBJECT_STATE_KEY:
        single_id = query_string(context.query, "id")
        if single_id is not None:
            return single_id == object_id_value
        ids = query_string_list(context.query, "ids")
        return ids is not None and object_id_value in ids
    return context.state_key in {
        BLENDER_ACTIVE_OBJECT_STATE_KEY,
        BLENDER_OBJECTS_STATE_KEY,
        BLENDER_SELECTION_STATE_KEY,
    }


def _object_matches_guard_semantics(
    obj: object,
    object_id_value: str,
    *,
    context: BlenderWebUIActionContext,
    resolved: ResolvedBlenderContext,
) -> bool:
    if context.state_key == BLENDER_OBJECT_STATE_KEY:
        return True
    if context.state_key == BLENDER_ACTIVE_OBJECT_STATE_KEY:
        return active_object(resolved.view_layer) is obj
    if context.state_key == BLENDER_SELECTION_STATE_KEY and not object_selected(obj, resolved=resolved):
        return False
    items = [object_item(candidate, resolved=resolved) for candidate in _guard_candidate_objects(context, resolved)]
    query = _query_from_guard(context.query)
    projected = filtered_sorted_items(items, query=query)
    limited = projected if query.limit is None else projected[: query.limit]
    return any(item.get("id") == object_id_value for item in limited)


def _guard_candidate_objects(
    context: BlenderWebUIActionContext, resolved: ResolvedBlenderContext
) -> tuple[object, ...]:
    objects = iter_context_objects(resolved)
    if context.state_key != BLENDER_SELECTION_STATE_KEY:
        return objects
    return tuple(obj for obj in objects if object_selected(obj, resolved=resolved))


def _query_from_guard(raw: Mapping[str, JSONValue]) -> WebStateQuery:
    raw_filter = raw.get("filter")
    filters = cast(dict[str, JSONValue], raw_filter) if isinstance(raw_filter, dict) else {}
    raw_sort = raw.get("sort")
    sort = tuple(cast(list[JSONValue], raw_sort)) if isinstance(raw_sort, list) else ()
    raw_limit = raw.get("limit")
    limit = raw_limit if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0 else None
    return WebStateQuery(
        fields=(),
        filter=MappingProxyType(filters),
        sort=sort,
        limit=limit,
        raw=MappingProxyType(dict(raw)),
    )


def _select_set(obj: object, selected: bool, *, resolved: ResolvedBlenderContext) -> None:
    select_set = getattr(obj, "select_set", None)
    if not callable(select_set):
        raise BlenderWebUIStateError("provider_failed", "Blender object selection is unavailable.")
    try:
        select_set(selected, view_layer=resolved.view_layer)
    except ReferenceError as exc:
        raise BlenderWebUIStateError("state_not_found", "Blender object id is not available.") from exc
    except TypeError as exc:
        raise BlenderWebUIStateError("provider_failed", "Blender object selection requires view-layer lookup.") from exc


def _set_active_object(resolved: ResolvedBlenderContext, obj: object) -> None:
    objects = getattr(resolved.view_layer, "objects", None)
    if objects is None:
        raise BlenderWebUIStateError("provider_failed", "Blender active object target is unavailable.")
    try:
        objects.active = obj
    except AttributeError as exc:
        raise BlenderWebUIStateError("provider_failed", "Blender active object target is unavailable.") from exc


__all__ = [
    "BLENDER_OBJECT_DELETE_ACTION",
    "BLENDER_OBJECT_SELECT_ACTION",
    "BlenderWebUIActionContext",
    "BlenderWebUIActionHandler",
    "BlenderWebUIActionSpec",
    "blender_webui_action_specs",
    "register_object_delete_operator",
    "unregister_object_delete_operator",
]
