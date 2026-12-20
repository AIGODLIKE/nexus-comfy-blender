"""Blender mesh resource export for trusted Web resource reads."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import import_module
from operator import index as _index
from typing import Protocol, SupportsIndex, TypeGuard, cast

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue
from ....public import WebResourceMeshObjectSource, WebResourceMeshSource
from .float32 import (
    Float32PlanarPlan,
    Float32PlanarSegment,
    Float32ResourcePolicy,
    Float32ResourceTarget,
    register_float32_planar_resource,
)
from .ledger import WebResourceLedger
from .mesh_adapter import resource_mesh_adapter
from .types import DEFAULT_RESOURCE_TTL_SECONDS, WebResourceBinding, WebResourceIssue

MESH_RESOURCE_KIND = "mesh"
MESH_RESOURCE_MIME = "application/octet-stream"
DEFAULT_MESH_MAX_TRIANGLES = 500_000
_POSITION_COMPONENTS = 3
_NORMAL_COMPONENTS = 3
_UV_COMPONENTS = 2
_MESH_META_KEY = "meshMeta"
_BLENDER_DATA_ERRORS = (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError)


class _NumpyArray(Protocol):
    @property
    def shape(self) -> tuple[int, ...]: ...

    def reshape(self, shape: tuple[int, ...]) -> object: ...


class _IndexArray(Protocol):
    def min(self) -> object: ...
    def max(self) -> object: ...


class _NumpyModule(Protocol):
    float32: object
    int64: object

    def empty(self, shape: int | tuple[int, ...], dtype: object) -> _NumpyArray: ...
    def take(self, a: object, indices: object, axis: int = 0, out: object | None = None) -> object: ...


class _ForeachCollection(Protocol):
    def __len__(self) -> int: ...
    def foreach_get(self, attribute: str, target: object) -> None: ...


class _UvLayer(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def data(self) -> _ForeachCollection: ...


class _UvLayers(Protocol):
    @property
    def active(self) -> _UvLayer | None: ...


class _MeshLike(Protocol):
    @property
    def vertices(self) -> _ForeachCollection: ...

    @property
    def loops(self) -> _ForeachCollection: ...

    @property
    def loop_triangles(self) -> _ForeachCollection: ...

    @property
    def corner_normals(self) -> _ForeachCollection: ...

    @property
    def uv_layers(self) -> _UvLayers: ...

    def calc_loop_triangles(self) -> None: ...


class _MeshObjectLike(Protocol):
    @property
    def matrix_world(self) -> object: ...

    def evaluated_get(self, depsgraph: object) -> object: ...
    def to_mesh(self) -> object: ...
    def to_mesh_clear(self) -> None: ...


class _ReshapableTarget(Protocol):
    def reshape(self, shape: tuple[int, ...]) -> object: ...


@dataclass(frozen=True, slots=True)
class _MeshExportContext:
    np: _NumpyModule
    vertices: _ForeachCollection
    loops: _ForeachCollection
    corner_normals: _ForeachCollection
    uv_data: _ForeachCollection
    triangle_loop_indices: object
    source_vertex_count: int
    source_loop_count: int
    output_count: int

    def segments(self) -> tuple[Float32PlanarSegment, ...]:
        return (
            Float32PlanarSegment("position", _POSITION_COMPONENTS, self.output_count, self.fill_positions),
            Float32PlanarSegment("normal", _NORMAL_COMPONENTS, self.output_count, self.fill_normals),
            Float32PlanarSegment("uv", _UV_COMPONENTS, self.output_count, self.fill_uvs),
        )

    def fill_positions(self, target: object) -> None:
        try:
            positions = self.np.empty((self.source_vertex_count, _POSITION_COMPONENTS), dtype=self.np.float32)
            _foreach_get(self.vertices, "co", positions.reshape((self.source_vertex_count * _POSITION_COMPONENTS,)))
            loop_vertex_indices = self.np.empty(self.source_loop_count, dtype=self.np.int64)
            _foreach_get(self.loops, "vertex_index", loop_vertex_indices)
            _validate_index_array(
                loop_vertex_indices,
                upper_bound=self.source_vertex_count,
                label="vertex indices",
            )
            expanded_vertex_indices = self.np.take(loop_vertex_indices, self.triangle_loop_indices, axis=0)
            self.np.take(
                positions,
                expanded_vertex_indices,
                axis=0,
                out=_target_view(target, self.output_count, _POSITION_COMPONENTS),
            )
        except IndexError as exc:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh position indices are invalid."
            ) from exc

    def fill_normals(self, target: object) -> None:
        try:
            normals = self.np.empty((self.source_loop_count, _NORMAL_COMPONENTS), dtype=self.np.float32)
            _foreach_get(self.corner_normals, "vector", normals.reshape((self.source_loop_count * _NORMAL_COMPONENTS,)))
            self.np.take(
                normals,
                self.triangle_loop_indices,
                axis=0,
                out=_target_view(target, self.output_count, _NORMAL_COMPONENTS),
            )
        except IndexError as exc:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh normal indices are invalid."
            ) from exc

    def fill_uvs(self, target: object) -> None:
        try:
            uvs = self.np.empty((self.source_loop_count, _UV_COMPONENTS), dtype=self.np.float32)
            _foreach_get(self.uv_data, "uv", uvs.reshape((self.source_loop_count * _UV_COMPONENTS,)))
            self.np.take(
                uvs,
                self.triangle_loop_indices,
                axis=0,
                out=_target_view(target, self.output_count, _UV_COMPONENTS),
            )
        except IndexError as exc:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh UV indices are invalid."
            ) from exc


@dataclass(frozen=True, slots=True)
class _MeshExportPlan:
    metadata: dict[str, JSONValue]
    segments: tuple[Float32PlanarSegment, ...]


def register_mesh_resource(
    *,
    ledger: WebResourceLedger,
    binding: WebResourceBinding,
    resource_id: str,
    mesh_object: WebResourceMeshObjectSource | None,
    mesh: WebResourceMeshSource | None,
    depsgraph: object | None,
    object_matrix: object | None,
    max_triangles: int = DEFAULT_MESH_MAX_TRIANGLES,
    ttl_seconds: float = DEFAULT_RESOURCE_TTL_SECONDS,
) -> WebResourceIssue:
    """Publish one Blender mesh snapshot as a planar float32 resource."""

    if (mesh_object is None) == (mesh is None):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web mesh resource requires exactly one object or mesh source.",
        )
    normalized_max_triangles = _positive_int(max_triangles, label="max_triangles")
    if mesh_object is not None:
        if object_matrix is not None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "Web mesh object resource owns object_matrix.",
            )
        return _register_object_mesh(
            ledger=ledger,
            binding=binding,
            resource_id=resource_id,
            mesh_object=mesh_object,
            depsgraph=depsgraph,
            max_triangles=normalized_max_triangles,
            ttl_seconds=ttl_seconds,
        )
    return _register_source_mesh(
        ledger=ledger,
        binding=binding,
        resource_id=resource_id,
        mesh=cast(WebResourceMeshSource, mesh),
        object_matrix=object_matrix,
        max_triangles=normalized_max_triangles,
        ttl_seconds=ttl_seconds,
    )


def _register_object_mesh(
    *,
    ledger: WebResourceLedger,
    binding: WebResourceBinding,
    resource_id: str,
    mesh_object: WebResourceMeshObjectSource,
    depsgraph: object | None,
    max_triangles: int,
    ttl_seconds: float,
) -> WebResourceIssue:
    evaluated_object = _evaluated_object(mesh_object, depsgraph)
    evaluated_mesh = _object_to_mesh(evaluated_object)
    issue: WebResourceIssue | None = None
    export_error: WebSessionError | None = None
    try:
        issue = _register_source_mesh(
            ledger=ledger,
            binding=binding,
            resource_id=resource_id,
            mesh=cast(WebResourceMeshSource, evaluated_mesh),
            object_matrix=_object_matrix(evaluated_object),
            max_triangles=max_triangles,
            ttl_seconds=ttl_seconds,
        )
        return issue
    except WebSessionError as exc:
        export_error = exc
        raise
    finally:
        try:
            _clear_object_mesh(evaluated_object)
        except WebSessionError as exc:
            if issue is not None:
                ledger.revoke_resource(binding=binding, resource_id=resource_id)
            if export_error is None:
                raise
            export_error.add_note(str(exc))


def _register_source_mesh(
    *,
    ledger: WebResourceLedger,
    binding: WebResourceBinding,
    resource_id: str,
    mesh: WebResourceMeshSource,
    object_matrix: object | None,
    max_triangles: int,
    ttl_seconds: float,
) -> WebResourceIssue:
    plan = _mesh_export_plan(mesh=mesh, object_matrix=object_matrix, max_triangles=max_triangles)
    return register_float32_planar_resource(
        Float32ResourceTarget(
            ledger=ledger,
            binding=binding,
            resource_id=resource_id,
        ),
        Float32PlanarPlan(
            metadata_key=_MESH_META_KEY,
            metadata=plan.metadata,
            segments=plan.segments,
        ),
        policy=Float32ResourcePolicy(
            kind=MESH_RESOURCE_KIND,
            mime=MESH_RESOURCE_MIME,
            ttl_seconds=ttl_seconds,
        ),
    )


def _mesh_export_plan(
    *, mesh: WebResourceMeshSource, object_matrix: object | None, max_triangles: int
) -> _MeshExportPlan:
    context, uv_layer, triangle_count = _mesh_export_context(mesh=mesh, max_triangles=max_triangles)
    metadata: dict[str, JSONValue] = {
        "triangleCount": triangle_count,
        "loopCount": context.output_count,
        "vertexCount": context.output_count,
        "coordinateSystem": "blender-z-up",
        "uvLayerName": _uv_layer_name(uv_layer),
    }
    if object_matrix is not None:
        metadata["objectMatrix"] = _matrix16(object_matrix)
    return _MeshExportPlan(metadata=metadata, segments=context.segments())


def _mesh_export_context(
    *,
    mesh: WebResourceMeshSource,
    max_triangles: int,
) -> tuple[_MeshExportContext, _UvLayer, int]:
    mesh_like = cast(_MeshLike, mesh)
    # Blender mesh reads must be triggered by an explicit user action on the main thread.
    # This exporter never schedules timers or state-provider callbacks.
    _calc_loop_triangles(mesh_like)
    vertices = _foreach_collection(_mesh_attribute(mesh_like, "vertices", label="vertices"), label="vertices")
    loops = _foreach_collection(_mesh_attribute(mesh_like, "loops", label="loops"), label="loops")
    loop_triangles = _foreach_collection(
        _mesh_attribute(mesh_like, "loop_triangles", label="loop_triangles"),
        label="loop_triangles",
    )
    corner_normals = _foreach_collection(
        _mesh_attribute(mesh_like, "corner_normals", label="corner_normals"),
        label="corner_normals",
    )
    uv_layer = _active_uv_layer(_mesh_attribute(mesh_like, "uv_layers", label="uv layers"))
    uv_data = _foreach_collection(_mesh_attribute(uv_layer, "data", label="uv data"), label="uv data")
    triangle_count = _validate_mesh_counts(
        vertices=vertices,
        loops=loops,
        loop_triangles=loop_triangles,
        corner_normals=corner_normals,
        uv_data=uv_data,
        max_triangles=max_triangles,
    )
    output_count = triangle_count * 3
    np = _numpy()
    triangle_loop_indices = np.empty(output_count, dtype=np.int64)
    _foreach_get(loop_triangles, "loops", triangle_loop_indices)
    _validate_index_array(triangle_loop_indices, upper_bound=len(loops), label="triangle loop indices")
    return (
        _MeshExportContext(
            np=np,
            vertices=vertices,
            loops=loops,
            corner_normals=corner_normals,
            uv_data=uv_data,
            triangle_loop_indices=triangle_loop_indices,
            source_vertex_count=len(vertices),
            source_loop_count=len(loops),
            output_count=output_count,
        ),
        uv_layer,
        triangle_count,
    )


def _validate_mesh_counts(
    *,
    vertices: _ForeachCollection,
    loops: _ForeachCollection,
    loop_triangles: _ForeachCollection,
    corner_normals: _ForeachCollection,
    uv_data: _ForeachCollection,
    max_triangles: int,
) -> int:
    triangle_count = len(loop_triangles)
    if triangle_count <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh resource has no triangles.")
    if triangle_count > max_triangles:
        raise WebSessionError(
            WebSessionErrorCode.RESOURCE_BUDGET_EXCEEDED,
            "Web mesh resource triangle count exceeds max_triangles.",
        )
    if len(loops) <= 0 or len(vertices) <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh resource is empty.")
    _require_collection_length(corner_normals, len(loops), label="corner_normals")
    _require_collection_length(uv_data, len(loops), label="uv data")
    return triangle_count


def _numpy() -> _NumpyModule:
    try:
        numpy_module = import_module("numpy")
    except ModuleNotFoundError as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh resources require numpy.") from exc
    return cast(_NumpyModule, numpy_module)


def _evaluated_object(mesh_object: WebResourceMeshObjectSource, depsgraph: object | None) -> _MeshObjectLike:
    mesh_object_like = cast(_MeshObjectLike, mesh_object)
    graph = depsgraph if depsgraph is not None else _current_depsgraph()
    try:
        evaluated = mesh_object_like.evaluated_get(graph)
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object evaluation failed."
        ) from exc
    return cast(_MeshObjectLike, evaluated)


def _current_depsgraph() -> object:
    adapter = resource_mesh_adapter()
    if adapter is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web mesh resource depsgraph is required outside Blender.",
        )
    try:
        return adapter.current_depsgraph()
    except (ReferenceError, RuntimeError, TypeError, ValueError) as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web mesh resource depsgraph is unavailable.",
        ) from exc


def _object_to_mesh(mesh_object: _MeshObjectLike) -> object:
    try:
        return mesh_object.to_mesh()
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object to_mesh failed.") from exc


def _clear_object_mesh(mesh_object: _MeshObjectLike) -> None:
    try:
        mesh_object.to_mesh_clear()
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object to_mesh_clear failed."
        ) from exc


def _object_matrix(mesh_object: _MeshObjectLike) -> list[JSONValue]:
    try:
        return _matrix16(mesh_object.matrix_world)
    except WebSessionError:
        raise
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid."
        ) from exc


def _matrix16(value: object) -> list[JSONValue]:
    candidate = _to_4x4(value)
    try:
        rows = list(cast(Sequence[object], candidate))
    except TypeError as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid."
        ) from exc
    if len(rows) == 16 and all(_is_number(item) for item in rows):
        return [_number(item) for item in rows]
    if len(rows) != 4:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid.")
    values: list[JSONValue] = []
    for row in rows:
        try:
            columns = list(cast(Sequence[object], row))
        except TypeError as exc:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid."
            ) from exc
        if len(columns) != 4:
            raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid.")
        values.extend(_number(item) for item in columns)
    return values


def _to_4x4(value: object) -> object:
    to_4x4 = getattr(value, "to_4x4", None)
    if callable(to_4x4):
        return to_4x4()
    return value


def _calc_loop_triangles(mesh: _MeshLike) -> None:
    try:
        mesh.calc_loop_triangles()
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh triangulation failed.") from exc


def _foreach_collection(value: object, *, label: str) -> _ForeachCollection:
    collection = cast(_ForeachCollection, value)
    try:
        foreach_get = collection.foreach_get
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} is invalid.") from exc
    if not callable(foreach_get):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} is invalid.")
    try:
        length = len(collection)
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} is invalid.") from exc
    if length < 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} is invalid.")
    return collection


def _foreach_get(collection: _ForeachCollection, attribute: str, target: object) -> None:
    try:
        collection.foreach_get(attribute, target)
    except (AttributeError, LookupError, ReferenceError, RuntimeError, TypeError, ValueError) as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh data extraction failed.") from exc


def _active_uv_layer(uv_layers: object) -> _UvLayer:
    try:
        active = cast(_UvLayers, uv_layers).active
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh uv layers are invalid.") from exc
    if active is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "目标网格没有 UV,无法预览贴图。",
        )
    return active


def _uv_layer_name(uv_layer: _UvLayer) -> str:
    name = getattr(uv_layer, "name", "")
    return name if isinstance(name, str) else ""


def _require_collection_length(collection: _ForeachCollection, expected: int, *, label: str) -> None:
    if len(collection) != expected:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} length is invalid.")


def _mesh_attribute(source: object, attribute: str, *, label: str) -> object:
    try:
        return getattr(source, attribute)
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} is invalid.") from exc


def _validate_index_array(indices: object, *, upper_bound: int, label: str) -> None:
    try:
        array = cast(_IndexArray, indices)
        minimum = _index_scalar(array.min())
        maximum = _index_scalar(array.max())
    except _BLENDER_DATA_ERRORS as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} are invalid.") from exc
    if minimum < 0 or maximum >= upper_bound:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} are invalid.")


def _index_scalar(value: object) -> int:
    if isinstance(value, bool):
        raise TypeError("boolean index is invalid")
    return _index(cast(SupportsIndex, value))


def _target_view(target: object, count: int, components: int) -> object:
    try:
        return cast(_ReshapableTarget, target).reshape((count, components))
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh float32 target is invalid."
        ) from exc


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web mesh {label} is invalid.")
    return value


def _number(value: object) -> float:
    if not _is_number(value):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid.")
    try:
        number = float(value)
    except OverflowError as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid."
        ) from exc
    if not math.isfinite(number):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web mesh object matrix is invalid.")
    return number


def _is_number(value: object) -> TypeGuard[int | float]:
    return not isinstance(value, bool) and isinstance(value, int | float)


__all__ = [
    "DEFAULT_MESH_MAX_TRIANGLES",
    "MESH_RESOURCE_KIND",
    "MESH_RESOURCE_MIME",
    "register_mesh_resource",
]
