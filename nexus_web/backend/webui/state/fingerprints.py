"""Dirty fingerprints for builtin Blender WebUI state subscriptions."""

from __future__ import annotations

from ....contracts.json import JSONValue
from .common import (
    BLENDER_ACTIVE_OBJECT_STATE_KEY,
    BLENDER_CONTEXT_STATE_KEY,
    BLENDER_OBJECT_STATE_KEY,
    BLENDER_SELECTION_STATE_KEY,
    BlenderWebUIStateError,
    ResolvedBlenderContext,
    active_object,
    iter_collection_items,
    mode_for_context,
    name,
    object_from_lookup,
    object_id,
    object_lookup_by_id,
    object_rotation_mode,
    object_selected,
    object_type,
    object_visible,
    query_string,
    query_string_list,
    resolve_blender_context,
    scene_id_for,
    view_layer_id_for,
)
from .context import BlenderStateFingerprint, BlenderStatePollTarget, bind_blender_state_context_hint

_DIRTY_FINGERPRINT_OBJECT_LIMIT = 1000
_FINGERPRINT_OVERFLOW_MARKER = "__nexus_webui_fingerprint_overflow__"


def state_dirty_fingerprints(
    bpy: object,
    targets: tuple[BlenderStatePollTarget, ...],
) -> tuple[BlenderStateFingerprint, ...]:
    """Return one bounded dirty fingerprint per builtin subscription target."""

    seen: set[str] = set()
    fingerprints: list[BlenderStateFingerprint] = []
    for target in targets:
        target_key = dirty_target_key(target)
        if target_key in seen:
            continue
        seen.add(target_key)
        try:
            with bind_blender_state_context_hint(target.context_hint):
                resolved = resolve_blender_context(bpy, target.query)
                value = _fingerprint_for_target(target, resolved=resolved)
        except BlenderWebUIStateError as exc:
            value = ("error", exc.code, exc.message)
        except (ReferenceError, RuntimeError):
            value = ("error", "provider_failed")
        fingerprints.append(BlenderStateFingerprint(target_key=target_key, state_key=target.state_key, value=value))
    return tuple(fingerprints)


def dirty_target_key(target: BlenderStatePollTarget) -> str:
    """Return the dirty-polling identity for one subscription target."""

    hint_key = target.context_hint.generation if target.context_hint is not None else "-"
    return f"{target.connection_epoch}\0{target.state_key}\0{target.canonical_key}\0{hint_key}"


def _fingerprint_for_target(
    target: BlenderStatePollTarget,
    *,
    resolved: ResolvedBlenderContext,
) -> tuple[JSONValue, ...]:
    if target.state_key == BLENDER_CONTEXT_STATE_KEY:
        return _context_fingerprint(resolved)
    if target.state_key == BLENDER_SELECTION_STATE_KEY:
        return _selection_fingerprint(resolved)
    if target.state_key == BLENDER_ACTIVE_OBJECT_STATE_KEY:
        return _active_object_fingerprint(resolved)
    if target.state_key == BLENDER_OBJECT_STATE_KEY:
        return _object_target_fingerprint(target, resolved=resolved)
    return _objects_fingerprint(target, resolved=resolved)


def _context_fingerprint(resolved: ResolvedBlenderContext) -> tuple[JSONValue, ...]:
    return (
        scene_id_for(resolved.scene),
        view_layer_id_for(resolved.scene, resolved.view_layer),
        mode_for_context(resolved.view_layer),
        resolved.window_id,
    )


def _selection_fingerprint(resolved: ResolvedBlenderContext) -> tuple[JSONValue, ...]:
    bits: list[JSONValue] = []
    for index, obj in enumerate(iter_collection_items(getattr(resolved.view_layer, "objects", ()))):
        if index >= _DIRTY_FINGERPRINT_OBJECT_LIMIT:
            bits.extend((_FINGERPRINT_OVERFLOW_MARKER, _DIRTY_FINGERPRINT_OBJECT_LIMIT))
            break
        if object_selected(obj, resolved=resolved):
            bits.append(object_id(obj))
    return tuple(bits)


def _active_object_fingerprint(resolved: ResolvedBlenderContext) -> tuple[JSONValue, ...]:
    active = active_object(resolved.view_layer)
    if active is None:
        return (None, mode_for_context(resolved.view_layer), None)
    return (object_id(active), mode_for_context(resolved.view_layer), object_rotation_mode(active))


def _object_target_fingerprint(
    target: BlenderStatePollTarget,
    *,
    resolved: ResolvedBlenderContext,
) -> tuple[JSONValue, ...]:
    lookup = object_lookup_by_id(resolved)
    ids = query_string_list(target.query, "ids")
    if ids is None:
        single = query_string(target.query, "id")
        ids = () if single is None else (single,)
    bits: list[JSONValue] = []
    for index, object_id_value in enumerate(ids):
        if index >= _DIRTY_FINGERPRINT_OBJECT_LIMIT:
            bits.extend((_FINGERPRINT_OVERFLOW_MARKER, _DIRTY_FINGERPRINT_OBJECT_LIMIT))
            break
        obj = object_from_lookup(lookup, object_id_value)
        bits.extend(
            (
                object_id_value,
                None if obj is None else list(_object_fingerprint_bits(obj, resolved=resolved, target=target)),
            )
        )
    return tuple(bits)


def _objects_fingerprint(
    target: BlenderStatePollTarget,
    *,
    resolved: ResolvedBlenderContext,
) -> tuple[JSONValue, ...]:
    objects = iter_collection_items(getattr(resolved.view_layer, "objects", ()))
    bits: list[JSONValue] = [scene_id_for(resolved.scene), view_layer_id_for(resolved.scene, resolved.view_layer)]
    active = active_object(resolved.view_layer)
    selected_bits: list[JSONValue] = []
    visible_bits: list[JSONValue] = []
    for index, obj in enumerate(objects):
        if index >= _DIRTY_FINGERPRINT_OBJECT_LIMIT:
            bits.extend((_FINGERPRINT_OVERFLOW_MARKER, _DIRTY_FINGERPRINT_OBJECT_LIMIT))
            break
        bits.append(list(_object_fingerprint_bits(obj, resolved=resolved, target=target)))
        if _target_reads_field(target, "selected") and object_selected(obj, resolved=resolved):
            selected_bits.append(object_id(obj))
        if _target_reads_field(target, "visible") and object_visible(obj, resolved=resolved):
            visible_bits.append(object_id(obj))
    if _target_reads_field(target, "selected"):
        bits.append(list(selected_bits))
    if _target_reads_field(target, "visible"):
        bits.append(list(visible_bits))
    if _target_reads_field(target, "active"):
        bits.append(object_id(active) if active is not None else None)
    return tuple(bits)


def _object_fingerprint_bits(
    obj: object,
    *,
    resolved: ResolvedBlenderContext,
    target: BlenderStatePollTarget,
) -> tuple[JSONValue, ...]:
    bits: list[JSONValue] = [object_id(obj)]
    if _target_reads_field(target, "type"):
        bits.append(object_type(obj))
    if _target_reads_field(target, "name"):
        bits.append(name(obj))
    if _target_reads_field(target, "selected"):
        bits.append(object_selected(obj, resolved=resolved))
    if _target_reads_field(target, "visible"):
        bits.append(object_visible(obj, resolved=resolved))
    if _target_reads_field(target, "active"):
        bits.append(active_object(resolved.view_layer) is obj)
    if _target_reads_field(target, "rotationMode") or _target_reads_field(target, "rotationEffective"):
        bits.append(object_rotation_mode(obj))
    return tuple(bits)


def _target_reads_field(target: BlenderStatePollTarget, field: str) -> bool:
    if field in target.fields:
        return True
    filter_value = target.query.get("filter")
    if isinstance(filter_value, dict) and field in filter_value:
        return True
    sort_value = target.query.get("sort")
    return _sort_reads_field(sort_value, field)


def _sort_reads_field(value: JSONValue, field: str) -> bool:
    if not isinstance(value, list):
        return False
    for item in value:
        if item == field:
            return True
        if isinstance(item, dict) and item.get("field") == field:
            return True
    return False


__all__ = [
    "dirty_target_key",
    "state_dirty_fingerprints",
]
