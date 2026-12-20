"""Internal float32 resource writers for explicit Blender-side read actions."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Final, Protocol, cast

from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue
from .ledger import WebResourceLedger
from .types import DEFAULT_RESOURCE_TTL_SECONDS, WebResourceBinding, WebResourceIssue

_FLOAT32_BYTES = 4
_FLOAT32_DTYPE = "<f4"
_FLOAT32_KIND = "float32"
_FLOAT32_MIME = "application/octet-stream"
_FLOAT32_EXTRA_FIELDS = frozenset(("encoding", "byteOrder", "valueCount"))
_FLOAT32_PLANAR_METADATA_FIELDS = frozenset(("encoding", "byteOrder", "arrays"))


class _DTypeLike(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def itemsize(self) -> int: ...

    @property
    def byteorder(self) -> str: ...


class _ArrayFlagsLike(Protocol):
    @property
    def c_contiguous(self) -> bool: ...


class _Closeable(Protocol):
    def close(self) -> None: ...


class _MemmapTarget(Protocol):
    @property
    def dtype(self) -> _DTypeLike: ...

    @property
    def flags(self) -> _ArrayFlagsLike: ...

    @property
    def shape(self) -> tuple[int, ...]: ...

    @property
    def nbytes(self) -> int: ...

    @property
    def _mmap(self) -> _Closeable | None: ...

    def __len__(self) -> int: ...
    def flush(self) -> None: ...


class _MemmapArrayTarget(Protocol):
    @property
    def dtype(self) -> _DTypeLike: ...

    @property
    def flags(self) -> _ArrayFlagsLike: ...

    @property
    def shape(self) -> tuple[int, ...]: ...

    @property
    def nbytes(self) -> int: ...

    def __len__(self) -> int: ...


class _SliceableMemmapTarget(_MemmapTarget, Protocol):
    def __getitem__(self, key: slice) -> _MemmapArrayTarget: ...


class Float32ForeachSource(Protocol):
    """Minimal Blender-like source contract used by the internal direct writer."""

    def foreach_get(self, attribute: str, target: _MemmapTarget) -> None: ...


_MemmapFactory = Callable[[Path, str, str, tuple[int, ...]], _MemmapTarget]
Float32PlanarFill = Callable[[object], None]


@dataclass(frozen=True, slots=True)
class Float32PlanarSegment:
    """One float32 segment in a planar resource payload."""

    name: str
    components: int
    count: int
    fill: Float32PlanarFill


@dataclass(frozen=True, slots=True)
class Float32ResourceTarget:
    """Ledger identity for one float32 resource."""

    ledger: WebResourceLedger
    binding: WebResourceBinding
    resource_id: str


@dataclass(frozen=True, slots=True)
class Float32ResourcePolicy:
    """Publication policy for one float32 resource."""

    kind: str
    mime: str
    ttl_seconds: float = DEFAULT_RESOURCE_TTL_SECONDS
    extra: Mapping[str, JSONValue] | None = None


@dataclass(frozen=True, slots=True)
class Float32ForeachPlan:
    """Blender foreach source and shape for one float32 payload."""

    source: Float32ForeachSource
    attribute: str
    value_count: int


@dataclass(frozen=True, slots=True)
class Float32PlanarPlan:
    """Metadata and segments for one planar float32 payload."""

    metadata_key: str
    metadata: Mapping[str, JSONValue]
    segments: tuple[Float32PlanarSegment, ...]


_DEFAULT_FLOAT32_RESOURCE_POLICY: Final = Float32ResourcePolicy(
    kind=_FLOAT32_KIND,
    mime=_FLOAT32_MIME,
)


@dataclass(frozen=True, slots=True)
class _PlanarLayout:
    segments: tuple[Float32PlanarSegment, ...]
    total_values: int
    byte_length: int
    extra: dict[str, JSONValue]


def register_float32_foreach_resource(
    target: Float32ResourceTarget,
    plan: Float32ForeachPlan,
    *,
    policy: Float32ResourcePolicy = _DEFAULT_FLOAT32_RESOURCE_POLICY,
    memmap_factory: _MemmapFactory | None = None,
) -> WebResourceIssue:
    """Publish a float32 resource by letting ``foreach_get`` fill a file-backed memmap."""

    normalized_attribute = _required_text(plan.attribute, label="attribute")
    normalized_count = _positive_int(plan.value_count, label="value_count")
    byte_length = normalized_count * _FLOAT32_BYTES
    if _FLOAT32_EXTRA_FIELDS.intersection(policy.extra or {}):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web float32 resource metadata is owned by the direct writer.",
        )
    payload_extra: dict[str, JSONValue] = {
        "encoding": "float32",
        "byteOrder": "little",
        "valueCount": normalized_count,
    }
    payload_extra.update(policy.extra or {})
    factory = memmap_factory or _numpy_memmap

    def write_float32(path: Path) -> None:
        memmap_target = factory(path, _FLOAT32_DTYPE, "w+", (normalized_count,))
        try:
            _validate_memmap(memmap_target, expected_values=normalized_count, expected_bytes=byte_length)
            # Blender data access must be triggered by an explicit user action on the main thread.
            # This helper only fills the file target and never schedules timers or state callbacks.
            plan.source.foreach_get(normalized_attribute, memmap_target)
            _validate_memmap(memmap_target, expected_values=normalized_count, expected_bytes=byte_length)
        finally:
            _close_memmap(memmap_target)

    return target.ledger.register_data_file(
        binding=target.binding,
        resource_id=target.resource_id,
        kind=policy.kind,
        mime=policy.mime,
        byte_length=byte_length,
        writer=write_float32,
        ttl_seconds=policy.ttl_seconds,
        extra=payload_extra,
    )


def register_float32_planar_resource(
    target: Float32ResourceTarget,
    plan: Float32PlanarPlan,
    *,
    policy: Float32ResourcePolicy,
    memmap_factory: _MemmapFactory | None = None,
) -> WebResourceIssue:
    """Publish a multi-segment float32 resource in one planar binary payload."""

    layout = _planar_layout(
        metadata_key=plan.metadata_key,
        metadata=plan.metadata,
        segments=plan.segments,
        extra=policy.extra,
    )
    writer = _planar_writer(layout, memmap_factory or _numpy_memmap)

    return target.ledger.register_data_file(
        binding=target.binding,
        resource_id=target.resource_id,
        kind=policy.kind,
        mime=policy.mime,
        byte_length=layout.byte_length,
        writer=writer,
        ttl_seconds=policy.ttl_seconds,
        extra=layout.extra,
    )


def _planar_layout(
    *,
    metadata_key: str,
    metadata: Mapping[str, JSONValue],
    segments: tuple[Float32PlanarSegment, ...],
    extra: Mapping[str, JSONValue] | None,
) -> _PlanarLayout:
    normalized_metadata_key = _required_text(metadata_key, label="metadata_key")
    if (
        normalized_metadata_key in (extra or {})
        or _FLOAT32_PLANAR_METADATA_FIELDS.intersection(metadata)
        or _FLOAT32_PLANAR_METADATA_FIELDS.intersection(extra or {})
    ):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web float32 planar metadata is owned by the direct writer.",
        )
    normalized_segments = tuple(_normalized_segment(segment) for segment in segments)
    if not normalized_segments:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web float32 planar segments are required.")
    arrays, total_values, byte_length = _planar_arrays(normalized_segments)
    payload_metadata: dict[str, JSONValue] = {"encoding": "float32-planar", "byteOrder": "little"}
    payload_metadata.update(metadata)
    payload_metadata["arrays"] = arrays
    payload_extra: dict[str, JSONValue] = {normalized_metadata_key: payload_metadata}
    payload_extra.update(extra or {})
    return _PlanarLayout(
        segments=normalized_segments,
        total_values=total_values,
        byte_length=byte_length,
        extra=payload_extra,
    )


def _planar_arrays(segments: tuple[Float32PlanarSegment, ...]) -> tuple[list[JSONValue], int, int]:
    arrays: list[JSONValue] = []
    byte_offset = 0
    total_values = 0
    for segment in segments:
        value_count = segment.components * segment.count
        byte_length = value_count * _FLOAT32_BYTES
        arrays.append(
            {
                "name": segment.name,
                "dtype": "float32",
                "components": segment.components,
                "byteOffset": byte_offset,
                "byteLength": byte_length,
                "count": segment.count,
            }
        )
        byte_offset += byte_length
        total_values += value_count
    return arrays, total_values, byte_offset


def _planar_writer(layout: _PlanarLayout, factory: _MemmapFactory) -> Callable[[Path], None]:
    def write_planar(path: Path) -> None:
        target = factory(path, _FLOAT32_DTYPE, "w+", (layout.total_values,))
        try:
            _validate_memmap(target, expected_values=layout.total_values, expected_bytes=layout.byte_length)
            _fill_planar_segments(target, layout.segments)
            _validate_memmap(target, expected_values=layout.total_values, expected_bytes=layout.byte_length)
        finally:
            _close_memmap(target)

    return write_planar


def _fill_planar_segments(target: _MemmapTarget, segments: tuple[Float32PlanarSegment, ...]) -> None:
    offset = 0
    sliceable = cast(_SliceableMemmapTarget, target)
    for segment in segments:
        value_count = segment.components * segment.count
        segment_target = sliceable[offset : offset + value_count]
        expected_bytes = value_count * _FLOAT32_BYTES
        _validate_float32_array(segment_target, expected_values=value_count, expected_bytes=expected_bytes)
        segment.fill(segment_target)
        _validate_float32_array(segment_target, expected_values=value_count, expected_bytes=expected_bytes)
        offset += value_count


def _numpy_memmap(path: Path, dtype: str, mode: str, shape: tuple[int, ...]) -> _MemmapTarget:
    try:
        numpy_module = import_module("numpy")
    except ModuleNotFoundError as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web float32 resources require numpy.",
        ) from exc
    numpy_namespace = cast(Mapping[str, object], vars(numpy_module))
    raw_memmap = numpy_namespace["memmap"]
    memmap = cast(Callable[..., object], raw_memmap)
    return cast(_MemmapTarget, memmap(path, dtype=dtype, mode=mode, shape=shape))


def _validate_memmap(target: _MemmapTarget, *, expected_values: int, expected_bytes: int) -> None:
    _validate_float32_array(target, expected_values=expected_values, expected_bytes=expected_bytes)


def _validate_float32_array(target: _MemmapArrayTarget, *, expected_values: int, expected_bytes: int) -> None:
    if len(target) != expected_values or target.shape != (expected_values,) or target.nbytes != expected_bytes:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web float32 resource target length does not match resourceRef.",
        )
    if target.dtype.name != "float32" or target.dtype.itemsize != _FLOAT32_BYTES:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web float32 resource target must use float32 storage.",
        )
    if target.dtype.byteorder not in ("<", "=") or (target.dtype.byteorder == "=" and sys.byteorder != "little"):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web float32 resource target must use little-endian storage.",
        )
    if not target.flags.c_contiguous:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web float32 resource target must be C-contiguous.",
        )


def _close_memmap(target: _MemmapTarget) -> None:
    try:
        target.flush()
    finally:
        mmap_object = target._mmap
        if mmap_object is not None:
            mmap_object.close()


def _required_text(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web float32 resource {label} is invalid.")
    normalized = value.strip()
    if not normalized or "\0" in normalized:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web float32 resource {label} is invalid.")
    return normalized


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web float32 resource {label} is invalid.")
    return value


def _non_negative_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web float32 resource {label} is invalid.")
    return value


def _normalized_segment(segment: Float32PlanarSegment) -> Float32PlanarSegment:
    return Float32PlanarSegment(
        name=_required_text(segment.name, label="segment name"),
        components=_positive_int(segment.components, label="segment components"),
        count=_non_negative_int(segment.count, label="segment count"),
        fill=segment.fill,
    )


__all__ = [
    "Float32ForeachPlan",
    "Float32ForeachSource",
    "Float32PlanarFill",
    "Float32PlanarPlan",
    "Float32PlanarSegment",
    "Float32ResourcePolicy",
    "Float32ResourceTarget",
    "register_float32_foreach_resource",
    "register_float32_planar_resource",
]
