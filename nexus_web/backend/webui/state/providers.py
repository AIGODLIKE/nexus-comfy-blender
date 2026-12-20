"""Builtin Blender state providers for the WebUI bridge."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from ....contracts.json import JSONValue
from ....public import (
    WebStateContext,
    WebStateFieldSchema,
    WebStateHandler,
    WebStateQuery,
    WebStateSensitivity,
    WebStateShape,
)
from ...environment import require_bpy_module
from .common import (
    BLENDER_ACTIVE_OBJECT_STATE_KEY,
    BLENDER_CONTEXT_STATE_KEY,
    BLENDER_DEPSGRAPH_STATE_KEYS,
    BLENDER_OBJECT_STATE_KEY,
    BLENDER_OBJECTS_STATE_KEY,
    BLENDER_SELECTION_STATE_KEY,
    BLENDER_STATE_KEYS,
    NEXUS_WEB_STATE_BLENDER_READ,
    NEXUS_WEB_STATE_BLENDER_USER_CONTENT,
    BlenderWebUIStateError,
    active_object,
    context_fields,
    filtered_sorted_items,
    iter_context_objects,
    list_result,
    mode_for_context,
    object_detail_fields,
    object_from_lookup,
    object_item,
    object_list_fields,
    object_lookup_by_id,
    object_selected,
    query_string,
    query_string_list,
    resolve_blender_context,
    scene_id_for,
    view_layer_id_for,
)
from .context import BlenderStatePollTarget
from .fingerprints import state_dirty_fingerprints
from .watchers import (
    install_blender_webui_state_watchers as _install_blender_webui_state_watchers,
)
from .watchers import (
    uninstall_blender_webui_state_watchers,
)


@dataclass(frozen=True, slots=True)
class BlenderWebUIStateProviderSpec:
    """Runtime-neutral declaration for one builtin Blender state provider."""

    key: str
    handler: WebStateHandler
    shape: WebStateShape
    fields: Mapping[str, WebStateFieldSchema]
    default_fields: tuple[str, ...]
    filterable: tuple[str, ...] = ()
    sortable: tuple[str, ...] = ()
    default_limit: int | None = None
    max_limit: int | None = None
    query_keys: tuple[str, ...] = ()
    required_query_any: tuple[str, ...] = ()
    max_query_list_lengths: Mapping[str, int] | None = None
    permissions: tuple[str, ...] = (NEXUS_WEB_STATE_BLENDER_READ,)
    sensitivity: WebStateSensitivity = "safe_metadata"


_OBJECT_DETAIL_DEFAULT_FIELDS: tuple[str, ...] = (
    "id",
    "type",
    "location",
    "rotation",
    "rotationMode",
    "rotationEffective",
    "scale",
    "visible",
    "selected",
)


def blender_webui_state_provider_specs() -> tuple[BlenderWebUIStateProviderSpec, ...]:
    """Return the builtin provider declarations for host injection."""

    return (
        BlenderWebUIStateProviderSpec(
            key=BLENDER_CONTEXT_STATE_KEY,
            handler=_context_state,
            shape="item",
            fields=context_fields(),
            default_fields=("sceneId", "viewLayerId", "mode", "windowId"),
            query_keys=("sceneId", "viewLayerId"),
        ),
        BlenderWebUIStateProviderSpec(
            key=BLENDER_SELECTION_STATE_KEY,
            handler=_selection_state,
            shape="list",
            fields=object_list_fields(),
            default_fields=("id", "type"),
            filterable=("type", "visible", "active", "selected"),
            sortable=("id", "type"),
            default_limit=100,
            max_limit=1000,
            query_keys=("sceneId", "viewLayerId"),
        ),
        BlenderWebUIStateProviderSpec(
            key=BLENDER_ACTIVE_OBJECT_STATE_KEY,
            handler=_active_object_state,
            shape="item",
            fields=object_detail_fields(),
            default_fields=_OBJECT_DETAIL_DEFAULT_FIELDS,
            query_keys=("sceneId", "viewLayerId"),
        ),
        BlenderWebUIStateProviderSpec(
            key=BLENDER_OBJECTS_STATE_KEY,
            handler=_objects_state,
            shape="list",
            fields=object_list_fields(),
            default_fields=("id", "type"),
            filterable=("type", "visible", "active", "selected"),
            sortable=("id", "type"),
            default_limit=100,
            max_limit=1000,
            query_keys=("sceneId", "viewLayerId"),
        ),
        BlenderWebUIStateProviderSpec(
            key=BLENDER_OBJECT_STATE_KEY,
            handler=_object_state,
            shape="item",
            fields=object_detail_fields(),
            default_fields=_OBJECT_DETAIL_DEFAULT_FIELDS,
            default_limit=100,
            max_limit=1000,
            query_keys=("id", "ids", "sceneId", "viewLayerId"),
            required_query_any=("id", "ids"),
            max_query_list_lengths={"ids": 1000},
        ),
    )


def install_blender_webui_state_watchers(
    mark_dirty: Callable[[tuple[str, ...]], None],
    *,
    poll_targets: Callable[[], tuple[BlenderStatePollTarget, ...]] | None = None,
    should_poll: Callable[[], bool] | None = None,
) -> bool:
    """Install lightweight Blender dirty markers for builtin WebUI states."""

    return _install_blender_webui_state_watchers(
        mark_dirty,
        dirty_fingerprints=state_dirty_fingerprints,
        depsgraph_state_keys=BLENDER_DEPSGRAPH_STATE_KEYS,
        state_keys=BLENDER_STATE_KEYS,
        poll_targets=poll_targets,
        should_poll=should_poll,
    )


def _context_state(query: WebStateQuery, context: WebStateContext) -> JSONValue:
    del context
    bpy = require_bpy_module()
    resolved = resolve_blender_context(bpy, query.raw)
    return {
        "item": {
            "sceneId": scene_id_for(resolved.scene),
            "viewLayerId": view_layer_id_for(resolved.scene, resolved.view_layer),
            "mode": mode_for_context(resolved.view_layer),
            "windowId": resolved.window_id,
        }
    }


def _selection_state(query: WebStateQuery, context: WebStateContext) -> JSONValue:
    del context
    bpy = require_bpy_module()
    resolved = resolve_blender_context(bpy, query.raw)
    items = [
        object_item(obj, resolved=resolved)
        for obj in iter_context_objects(resolved)
        if object_selected(obj, resolved=resolved)
    ]
    return list_result(filtered_sorted_items(items, query=query))


def _active_object_state(query: WebStateQuery, context: WebStateContext) -> JSONValue:
    del context
    bpy = require_bpy_module()
    resolved = resolve_blender_context(bpy, query.raw)
    active = active_object(resolved.view_layer)
    return {"item": None if active is None else object_item(active, resolved=resolved, detail=True)}


def _objects_state(query: WebStateQuery, context: WebStateContext) -> JSONValue:
    del context
    bpy = require_bpy_module()
    resolved = resolve_blender_context(bpy, query.raw)
    items = [object_item(obj, resolved=resolved) for obj in iter_context_objects(resolved)]
    return list_result(filtered_sorted_items(items, query=query))


def _object_state(query: WebStateQuery, context: WebStateContext) -> JSONValue:
    del context
    bpy = require_bpy_module()
    resolved = resolve_blender_context(bpy, query.raw)
    lookup = object_lookup_by_id(resolved)
    raw_ids = query_string_list(query.raw, "ids")
    if raw_ids is not None:
        items: list[dict[str, JSONValue]] = []
        missing_ids: list[JSONValue] = []
        for object_id in raw_ids:
            obj = object_from_lookup(lookup, object_id)
            if obj is None:
                missing_ids.append(object_id)
                continue
            items.append(object_item(obj, resolved=resolved, detail=True))
        result = list_result(items)
        if missing_ids:
            result["missingIds"] = missing_ids
        return {"item": result}
    single_id = query_string(query.raw, "id")
    if single_id is None:
        raise BlenderWebUIStateError("invalid_query", "blender.object requires id or ids.")
    obj = object_from_lookup(lookup, single_id)
    if obj is None:
        raise BlenderWebUIStateError("state_not_found", "Blender object id is not available.")
    return {"item": object_item(obj, resolved=resolved, detail=True)}


__all__ = [
    "BLENDER_ACTIVE_OBJECT_STATE_KEY",
    "BLENDER_CONTEXT_STATE_KEY",
    "BLENDER_DEPSGRAPH_STATE_KEYS",
    "BLENDER_OBJECTS_STATE_KEY",
    "BLENDER_OBJECT_STATE_KEY",
    "BLENDER_SELECTION_STATE_KEY",
    "BLENDER_STATE_KEYS",
    "BlenderWebUIStateError",
    "BlenderWebUIStateProviderSpec",
    "NEXUS_WEB_STATE_BLENDER_READ",
    "NEXUS_WEB_STATE_BLENDER_USER_CONTENT",
    "blender_webui_state_provider_specs",
    "install_blender_webui_state_watchers",
    "uninstall_blender_webui_state_watchers",
]
