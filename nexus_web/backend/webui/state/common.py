"""Shared Blender state projection helpers for builtin WebUI providers."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Protocol, cast

from ....contracts.json import JSONValue
from ....public import WebStateFieldSchema, WebStateQuery
from ... import environment
from .context import BlenderStateContextHint, current_blender_state_context_hint

NEXUS_WEB_STATE_BLENDER_READ = "nexus_web.state.blender.read"
NEXUS_WEB_STATE_BLENDER_USER_CONTENT = "nexus_web.state.blender.user_content"
BLENDER_CONTEXT_STATE_KEY = "blender.context"
BLENDER_SELECTION_STATE_KEY = "blender.selection"
BLENDER_ACTIVE_OBJECT_STATE_KEY = "blender.activeObject"
BLENDER_OBJECTS_STATE_KEY = "blender.objects"
BLENDER_OBJECT_STATE_KEY = "blender.object"
BLENDER_STATE_KEYS: tuple[str, ...] = (
    BLENDER_ACTIVE_OBJECT_STATE_KEY,
    BLENDER_CONTEXT_STATE_KEY,
    BLENDER_OBJECT_STATE_KEY,
    BLENDER_OBJECTS_STATE_KEY,
    BLENDER_SELECTION_STATE_KEY,
)
BLENDER_DEPSGRAPH_STATE_KEYS: tuple[str, ...] = (
    BLENDER_ACTIVE_OBJECT_STATE_KEY,
    BLENDER_OBJECT_STATE_KEY,
    BLENDER_OBJECTS_STATE_KEY,
    BLENDER_SELECTION_STATE_KEY,
)
_OBJECT_TYPES: tuple[str, ...] = (
    "MESH",
    "CURVE",
    "SURFACE",
    "META",
    "FONT",
    "CURVES",
    "POINTCLOUD",
    "VOLUME",
    "GPENCIL",  # Legacy Grease Pencil identifier.
    "GREASEPENCIL",
    "ARMATURE",
    "LATTICE",
    "EMPTY",
    "LIGHT",
    "LIGHT_PROBE",
    "CAMERA",
    "SPEAKER",
)
EULER_ROTATION_MODES: tuple[str, ...] = ("XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX")
ROTATION_MODES: tuple[str, ...] = (*EULER_ROTATION_MODES, "QUATERNION", "AXIS_ANGLE")
_ROTATION_MODE_SET: frozenset[str] = frozenset(ROTATION_MODES)


class _SizedIndexable(Protocol):
    def __len__(self) -> int: ...

    def __getitem__(self, index: int) -> object: ...


class BlenderWebUIStateError(RuntimeError):
    """Structured state-provider error raised behind the backend boundary."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ResolvedBlenderContext:
    """One explicit Blender scene/view-layer target for a WebUI state query."""

    scene: object
    view_layer: object
    window_id: str | None


def resolve_blender_context(bpy: object, query: Mapping[str, JSONValue]) -> ResolvedBlenderContext:
    """Resolve query overrides plus the host-bound context hint."""

    hint = current_blender_state_context_hint()
    raw_scene_id, scene_id, view_layer_id = context_query_ids(query, hint)
    scene = require_scene(bpy, scene_id, raw_scene_id=raw_scene_id, hint=hint)
    view_layer = require_view_layer(scene, view_layer_id)
    return ResolvedBlenderContext(
        scene=scene,
        view_layer=view_layer,
        window_id=window_token_for_context(hint, scene=scene, view_layer=view_layer),
    )


def context_query_ids(
    query: Mapping[str, JSONValue],
    hint: BlenderStateContextHint | None,
) -> tuple[str | None, str | None, str | None]:
    """Return raw scene id plus effective scene and view-layer ids."""

    raw_scene_id = query_string(query, "sceneId")
    raw_view_layer_id = query_string(query, "viewLayerId")
    scene_id = raw_scene_id or (hint.scene_id if hint is not None else None)
    view_layer_id = raw_view_layer_id
    if view_layer_id is None and hint is not None and scene_id == hint.scene_id:
        view_layer_id = hint.view_layer_id
    if raw_view_layer_id is not None and raw_scene_id is None and hint is None:
        raise BlenderWebUIStateError("invalid_query", "Blender viewLayerId requires a bound or explicit sceneId.")
    return raw_scene_id, scene_id, view_layer_id


def require_scene(
    bpy: object,
    scene_id: str | None,
    *,
    raw_scene_id: str | None,
    hint: BlenderStateContextHint | None,
) -> object:
    """Return an available Blender scene or raise a structured provider error."""

    scene = scene_by_id(bpy, scene_id)
    if scene is not None:
        return scene
    if raw_scene_id is None and hint is None:
        raise BlenderWebUIStateError("state_not_found", "Blender context is not bound to this Web window.")
    raise BlenderWebUIStateError("state_not_found", "Blender scene is not available.")


def require_view_layer(scene: object, view_layer_id: str | None) -> object:
    """Return an available Blender view layer or raise a structured provider error."""

    view_layer = view_layer_by_id(scene, view_layer_id)
    if view_layer is None and view_layer_id is not None:
        raise BlenderWebUIStateError("state_not_found", "Blender view layer is not available.")
    if view_layer is None:
        view_layer = first_item(getattr(scene, "view_layers", ()))
    if view_layer is None:
        raise BlenderWebUIStateError("state_not_found", "Blender view layer is not available.")
    return view_layer


def window_token_for_context(
    hint: BlenderStateContextHint | None,
    *,
    scene: object,
    view_layer: object,
) -> str | None:
    """Return the host-bound window token only when it matches the resolved context."""

    resolved_scene_id = scene_id_for(scene)
    resolved_view_layer_id = view_layer_id_for(scene, view_layer)
    return (
        hint.window_token
        if hint is not None and hint.scene_id == resolved_scene_id and hint.view_layer_id == resolved_view_layer_id
        else None
    )


def iter_context_objects(resolved: ResolvedBlenderContext) -> tuple[object, ...]:
    """Return objects from the resolved view layer only."""

    return tuple(iter_collection(getattr(resolved.view_layer, "objects", ())))


def scene_by_id(bpy: object, scene_id: str | None) -> object | None:
    if scene_id is None:
        return None
    for scene in iter_collection(getattr(getattr(bpy, "data", None), "scenes", ())):
        if scene_id_for(scene) == scene_id:
            return scene
    return None


def view_layer_by_id(scene: object, view_layer_id: str | None) -> object | None:
    if view_layer_id is None:
        return None
    for view_layer in iter_collection(getattr(scene, "view_layers", ())):
        if view_layer_id_for(scene, view_layer) == view_layer_id:
            return view_layer
    return None


def object_lookup_by_id(resolved: ResolvedBlenderContext) -> dict[str, object]:
    return {f"obj:{uid}": obj for obj in iter_context_objects(resolved) if (uid := session_uid(obj)) is not None}


def object_from_lookup(lookup: Mapping[str, object], object_id: str) -> object | None:
    if object_id_session_uid(object_id) is None:
        return None
    return lookup.get(object_id)


def object_item(obj: object, *, resolved: ResolvedBlenderContext, detail: bool = False) -> dict[str, JSONValue]:
    item: dict[str, JSONValue] = {
        "id": object_id(obj),
        "name": name(obj),
        "type": object_type(obj),
        "selected": object_selected(obj, resolved=resolved),
        "visible": object_visible(obj, resolved=resolved),
        "active": active_object(resolved.view_layer) is obj,
    }
    if detail:
        mode = object_rotation_mode(obj)
        item["location"] = vector3(getattr(obj, "location", None))
        item["rotation"] = vector3(getattr(obj, "rotation_euler", None))
        item["rotationMode"] = mode
        item["rotationEffective"] = list(object_rotation_effective(obj, mode=mode))
        item["scale"] = vector3(getattr(obj, "scale", None))
    return item


def filtered_sorted_items(items: list[dict[str, JSONValue]], *, query: WebStateQuery) -> list[dict[str, JSONValue]]:
    filtered = filtered_items(items, query=query)
    return sorted_items(filtered, query=query)


def filtered_items(items: list[dict[str, JSONValue]], *, query: WebStateQuery) -> list[dict[str, JSONValue]]:
    filters = query.filter
    if not filters:
        return items
    result = items
    for key, expected in filters.items():
        result = [item for item in result if item.get(key) == expected]
    return result


def sorted_items(items: list[dict[str, JSONValue]], *, query: WebStateQuery) -> list[dict[str, JSONValue]]:
    result = list(items)
    for entry in reversed(query.sort):
        if isinstance(entry, str):
            result.sort(key=item_sorter(entry))
        elif isinstance(entry, dict):
            field = entry.get("field")
            direction = entry.get("direction")
            if isinstance(field, str):
                result.sort(key=item_sorter(field), reverse=direction == "desc")
    return result


def item_sorter(field: str) -> Callable[[dict[str, JSONValue]], tuple[int, int | float | str]]:
    return lambda item: item_sort_value(item, field)


def item_sort_value(item: dict[str, JSONValue], field: str) -> tuple[int, int | float | str]:
    value = item.get(field)
    if field == "id" and isinstance(value, str):
        uid = object_id_session_uid(value)
        if uid is not None:
            return (0, uid)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (1, float(value))
    return (2, str(value or ""))


def list_result(items: list[dict[str, JSONValue]]) -> dict[str, JSONValue]:
    json_items = [cast(JSONValue, item) for item in items]
    ids: list[JSONValue] = [item["id"] for item in items if isinstance(item.get("id"), str)]
    return {"items": json_items, "ids": ids}


def context_fields() -> dict[str, WebStateFieldSchema]:
    return {
        "sceneId": {"type": "string", "nullable": False},
        "viewLayerId": {"type": "string", "nullable": False},
        "mode": {"type": "string", "nullable": False},
        "windowId": {"type": "string", "nullable": True},
    }


def object_list_fields() -> dict[str, WebStateFieldSchema]:
    return {
        "id": {"type": "string", "nullable": False},
        "name": {
            "type": "string",
            "nullable": False,
            "sensitivity": "user_content",
            "permissions": (NEXUS_WEB_STATE_BLENDER_USER_CONTENT,),
        },
        "type": {"type": "string", "nullable": False, "enum": _OBJECT_TYPES},
        "selected": {"type": "boolean", "nullable": False},
        "visible": {"type": "boolean", "nullable": False},
        "active": {"type": "boolean", "nullable": False},
    }


def object_detail_fields() -> dict[str, WebStateFieldSchema]:
    fields = object_list_fields()
    fields.update(
        {
            "location": {"type": "array", "nullable": False},
            "rotation": {"type": "array", "nullable": False},
            "rotationMode": {"type": "string", "nullable": False, "enum": ROTATION_MODES},
            "rotationEffective": {"type": "array", "nullable": False},
            "scale": {"type": "array", "nullable": False},
        }
    )
    return fields


def object_selected(obj: object, *, resolved: ResolvedBlenderContext) -> bool:
    select_get = getattr(obj, "select_get", None)
    if not callable(select_get):
        return False
    try:
        return bool(select_get(view_layer=resolved.view_layer))
    except TypeError as exc:
        raise BlenderWebUIStateError("provider_failed", "Blender object selection requires view-layer lookup.") from exc


def object_visible(obj: object, *, resolved: ResolvedBlenderContext) -> bool:
    visible_get = getattr(obj, "visible_get", None)
    if not callable(visible_get):
        return True
    try:
        return bool(visible_get(view_layer=resolved.view_layer))
    except TypeError as exc:
        raise BlenderWebUIStateError(
            "provider_failed", "Blender object visibility requires view-layer lookup."
        ) from exc


def active_object(view_layer: object) -> object | None:
    objects = getattr(view_layer, "objects", None)
    return getattr(objects, "active", None)


def mode_for_context(view_layer: object) -> str:
    active = active_object(view_layer)
    mode = getattr(active, "mode", None)
    return str(mode) if mode else "OBJECT"


def object_id(obj: object) -> str:
    return "obj:" + str(require_session_uid(obj, label="Object"))


def object_id_session_uid(object_id: str) -> int | None:
    raw_uid = object_id[4:] if object_id.startswith("obj:") else ""
    return int(raw_uid) if raw_uid.isdecimal() else None


def scene_id_for(scene: object) -> str:
    return "scene:" + str(require_session_uid(scene, label="Scene"))


def view_layer_id_for(scene: object, view_layer: object) -> str:
    return f"viewlayer:{scene_id_for(scene)}:{name(view_layer)}"


def object_type(obj: object) -> str:
    return str(getattr(obj, "type", "UNKNOWN"))


def object_rotation_mode(obj: object) -> str:
    raw = getattr(obj, "rotation_mode", None)
    if raw is None or raw == "":
        return "XYZ"
    mode = str(raw)
    if mode in _ROTATION_MODE_SET:
        return mode
    raise BlenderWebUIStateError("provider_failed", "Blender object rotation mode is unsupported.")


def object_rotation_effective(obj: object, *, mode: str | None = None) -> tuple[float, float, float]:
    resolved_mode = object_rotation_mode(obj) if mode is None else mode
    if resolved_mode in EULER_ROTATION_MODES:
        raw = vector3(getattr(obj, "rotation_euler", None))
        return (float(cast(float, raw[0])), float(cast(float, raw[1])), float(cast(float, raw[2])))
    if resolved_mode == "QUATERNION":
        return quaternion_to_xyz_euler(exact_vector4(getattr(obj, "rotation_quaternion", None)))
    if resolved_mode == "AXIS_ANGLE":
        return axis_angle_to_xyz_euler(exact_vector4(getattr(obj, "rotation_axis_angle", None)))
    raise BlenderWebUIStateError("provider_failed", "Blender object rotation mode is unsupported.")


def quaternion_to_xyz_euler(raw: tuple[float, float, float, float]) -> tuple[float, float, float]:
    quaternion_cls = _mathutils_attr("Quaternion")
    quaternion = cast(Callable[[tuple[float, float, float, float]], object], quaternion_cls)(raw)
    return _call_to_xyz_euler(quaternion)


def axis_angle_to_xyz_euler(raw: tuple[float, float, float, float]) -> tuple[float, float, float]:
    angle, axis_x, axis_y, axis_z = raw
    quaternion_cls = _mathutils_attr("Quaternion")
    quaternion = cast(Callable[[tuple[float, float, float], float], object], quaternion_cls)(
        (axis_x, axis_y, axis_z), angle
    )
    return _call_to_xyz_euler(quaternion)


def xyz_euler_to_quaternion(angles: tuple[float, float, float]) -> tuple[float, float, float, float]:
    return exact_vector4(_xyz_euler_quaternion(angles))


def xyz_euler_to_axis_angle(angles: tuple[float, float, float]) -> tuple[float, float, float, float]:
    quaternion = _xyz_euler_quaternion(angles)
    to_axis_angle = getattr(quaternion, "to_axis_angle", None)
    if not callable(to_axis_angle):
        raise BlenderWebUIStateError("provider_failed", "Blender mathutils Quaternion.to_axis_angle is unavailable.")
    axis_and_angle = cast(tuple[object, object], to_axis_angle())
    axis = exact_vector3(axis_and_angle[0])
    angle = _finite_component(axis_and_angle[1])
    return (angle, axis[0], axis[1], axis[2])


def exact_vector3(value: object) -> tuple[float, float, float]:
    items = _exact_float_tuple(value, 3)
    return (items[0], items[1], items[2])


def exact_vector4(value: object) -> tuple[float, float, float, float]:
    items = _exact_float_tuple(value, 4)
    return (items[0], items[1], items[2], items[3])


def _mathutils_attr(name: str) -> object:
    module = environment.load_mathutils_module()
    attr = getattr(module, name, None) if module is not None else None
    if not callable(attr):
        raise BlenderWebUIStateError("provider_failed", "Blender mathutils is unavailable for rotation conversion.")
    return attr


def _call_to_xyz_euler(quaternion: object) -> tuple[float, float, float]:
    to_euler = getattr(quaternion, "to_euler", None)
    if not callable(to_euler):
        raise BlenderWebUIStateError("provider_failed", "Blender mathutils Quaternion.to_euler is unavailable.")
    return exact_vector3(to_euler("XYZ"))


def _xyz_euler_quaternion(angles: tuple[float, float, float]) -> object:
    euler_cls = _mathutils_attr("Euler")
    euler = cast(Callable[[tuple[float, float, float], str], object], euler_cls)(angles, "XYZ")
    to_quaternion = getattr(euler, "to_quaternion", None)
    if not callable(to_quaternion):
        raise BlenderWebUIStateError("provider_failed", "Blender mathutils Euler.to_quaternion is unavailable.")
    return to_quaternion()


def _exact_float_tuple(value: object, size: int) -> tuple[float, ...]:
    items = _sequence_items(value)
    if items is None or len(items) != size:
        raise BlenderWebUIStateError("provider_failed", "Blender rotation value is unavailable.")
    return tuple(_finite_component(item) for item in items)


def _sequence_items(value: object) -> list[object] | None:
    if isinstance(value, str | bytes):
        return None
    if isinstance(value, Iterable):
        return list(cast(Iterable[object], value))
    if hasattr(value, "__len__") and hasattr(value, "__getitem__"):
        sequence = cast(_SizedIndexable, value)
        return [sequence[index] for index in range(len(sequence))]
    return None


def _finite_component(item: object) -> float:
    if isinstance(item, bool) or not isinstance(item, (int, float)):
        raise BlenderWebUIStateError("provider_failed", "Blender rotation value is unavailable.")
    number = float(item)
    if not math.isfinite(number):
        raise BlenderWebUIStateError("provider_failed", "Blender rotation value is not finite.")
    return number


def name(value: object) -> str:
    return str(getattr(value, "name", ""))


def vector3(value: object) -> list[JSONValue]:
    indexed = vector3_from_index(value)
    if indexed is not None:
        return indexed
    if isinstance(value, Iterable) and not isinstance(value, str | bytes):
        numbers: list[JSONValue] = []
        for item in cast(Iterable[object], value):
            if isinstance(item, (int, float)) and not isinstance(item, bool):
                numbers.append(float(item))
            if len(numbers) >= 3:
                break
        while len(numbers) < 3:
            numbers.append(0.0)
        return numbers
    return [0.0, 0.0, 0.0]


def vector3_from_index(value: object) -> list[JSONValue] | None:
    get_item = getattr(value, "__getitem__", None)
    if not callable(get_item):
        return None
    numbers: list[JSONValue] = []
    for index in range(3):
        try:
            item = get_item(index)
        except (TypeError, IndexError, KeyError):
            return None
        if not isinstance(item, (int, float)) or isinstance(item, bool):
            return None
        numbers.append(float(item))
    return numbers


def session_uid(value: object) -> int | None:
    uid = getattr(value, "session_uid", None)
    if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0:
        return uid
    return None


def require_session_uid(value: object, *, label: str) -> int:
    uid = session_uid(value)
    if uid is None:
        raise BlenderWebUIStateError("state_not_found", f"Blender {label} session_uid is not available.")
    return uid


def query_string(query: Mapping[str, JSONValue], key: str) -> str | None:
    value = query.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise BlenderWebUIStateError("invalid_query", f"Blender state query {key} must be a string.")
    return value


def query_string_list(query: Mapping[str, JSONValue], key: str) -> tuple[str, ...] | None:
    value = query.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        raise BlenderWebUIStateError("invalid_query", f"Blender state query {key} must be an array.")
    strings: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise BlenderWebUIStateError("invalid_query", f"Blender state query {key} entries must be strings.")
        strings.append(item)
    return tuple(dict.fromkeys(strings))


def first_item(values: object) -> object | None:
    for item in iter_collection(values):
        return item
    return None


def iter_collection(values: object) -> tuple[object, ...]:
    return tuple(iter_collection_items(values))


def iter_collection_items(values: object) -> Iterator[object]:
    try:
        return iter(cast(Iterable[object], values))
    except TypeError:
        return iter(())


__all__ = [
    "BLENDER_ACTIVE_OBJECT_STATE_KEY",
    "BLENDER_CONTEXT_STATE_KEY",
    "BLENDER_DEPSGRAPH_STATE_KEYS",
    "BLENDER_OBJECTS_STATE_KEY",
    "BLENDER_OBJECT_STATE_KEY",
    "BLENDER_SELECTION_STATE_KEY",
    "BLENDER_STATE_KEYS",
    "BlenderWebUIStateError",
    "EULER_ROTATION_MODES",
    "NEXUS_WEB_STATE_BLENDER_READ",
    "NEXUS_WEB_STATE_BLENDER_USER_CONTENT",
    "ROTATION_MODES",
    "ResolvedBlenderContext",
    "active_object",
    "axis_angle_to_xyz_euler",
    "context_fields",
    "exact_vector3",
    "exact_vector4",
    "filtered_sorted_items",
    "iter_collection_items",
    "iter_context_objects",
    "list_result",
    "mode_for_context",
    "object_detail_fields",
    "object_from_lookup",
    "object_id",
    "object_id_session_uid",
    "object_item",
    "object_list_fields",
    "object_lookup_by_id",
    "object_rotation_effective",
    "object_rotation_mode",
    "object_selected",
    "object_type",
    "object_visible",
    "quaternion_to_xyz_euler",
    "query_string",
    "query_string_list",
    "resolve_blender_context",
    "scene_id_for",
    "session_uid",
    "view_layer_id_for",
    "xyz_euler_to_axis_angle",
    "xyz_euler_to_quaternion",
]
