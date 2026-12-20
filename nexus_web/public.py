# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Small public facade types for plugin-authored Nexus Web windows."""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableSequence, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Literal, NotRequired, Protocol, TypeAlias, TypedDict

from .contracts.errors import NexusWebError

WebJSONScalar: TypeAlias = str | int | float | bool | None
WebJSONValue: TypeAlias = WebJSONScalar | list["WebJSONValue"] | dict[str, "WebJSONValue"]


class WebErrorKind(StrEnum):
    """Coarse public error categories for plugin authors."""

    INVALID_INPUT = "invalid_input"
    PERMISSION_DENIED = "permission_denied"
    NOT_FOUND = "not_found"
    ALREADY_EXISTS = "already_exists"
    RESOURCE_EXHAUSTED = "resource_exhausted"
    RUNTIME_MISSING = "runtime_missing"
    RUNTIME_INCOMPATIBLE = "runtime_incompatible"
    HELPER_FAILED = "helper_failed"
    RENDER_FAILED = "render_failed"
    NAVIGATION_BLOCKED = "navigation_blocked"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True, slots=True)
class WebErrorInfo:
    """Small public error payload."""

    kind: WebErrorKind
    message: str
    hint: str | None = None


class WebOperationError(NexusWebError):
    """Raised by public facade operations that cannot return a result object."""

    info: WebErrorInfo
    kind: WebErrorKind
    hint: str | None

    def __init__(self, info: WebErrorInfo) -> None:
        self.info = info
        self.kind = info.kind
        self.hint = info.hint
        super().__init__(info.message)


@dataclass(frozen=True, slots=True)
class WebTakenResource:
    """Temporary resource file returned by ``WebBridgeContext.resource.take``."""

    resource_id: str
    path: Path
    mime: str
    byte_length: int


class WebBridgeActionResource(Protocol):
    """Action-scoped uploaded resource access."""

    def take(self, resource_id: str) -> WebTakenResource: ...


class _UnavailableActionResource:
    def take(self, resource_id: str) -> WebTakenResource:
        del resource_id
        raise WebOperationError(
            WebErrorInfo(
                WebErrorKind.RUNTIME_MISSING,
                "Web action resources are only available while a Web bridge action is running.",
            )
        )


_UNAVAILABLE_ACTION_RESOURCE = _UnavailableActionResource()


def _unavailable_action_resource() -> WebBridgeActionResource:
    return _UNAVAILABLE_ACTION_RESOURCE


@dataclass(frozen=True, slots=True)
class WebWindowState:
    """Small current browser/window state exposed to plugin authors."""

    status: str
    url: str | None
    title: str | None
    loading: bool
    can_go_back: bool
    can_go_forward: bool
    error: WebErrorKind | None
    message: str
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class WebRuntimeStatus:
    """Small runtime availability state exposed to plugin authors."""

    available: bool
    status: str
    reason: str
    hint: str | None = None
    can_retry: bool = False


@dataclass(frozen=True, slots=True)
class WebWindowOpenResult:
    """Small result returned by ``WebPlugin.open_window``."""

    ok: bool
    window_key: str
    state: WebWindowState | None
    error: WebErrorKind | None = None
    message: str = ""
    hint: str | None = None
    logical_window_key: str | None = None
    instances: tuple[WebWindowInstance, ...] = ()


@dataclass(frozen=True, slots=True)
class WebAreaSummary:
    """Public, pointer-free summary of one Blender Area target."""

    area_type: str | None
    space_type: str | None
    tree_type: str | None
    is_current: bool = False


WebWindowInstanceAction: TypeAlias = Literal["opened", "reused"]


@dataclass(frozen=True, slots=True)
class WebWindowInstance:
    """Per-instance result for a target-aware ``open_window`` call."""

    ok: bool
    logical_window_key: str
    window_key: str
    state: WebWindowState | None
    target_index: int
    target: WebAreaSummary | None
    action: WebWindowInstanceAction | None = None
    error: WebErrorKind | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class WebWindowCloseInstance:
    """Per-instance result for a logical-window close call."""

    ok: bool
    logical_window_key: str
    window_key: str
    closed: bool
    error: WebErrorKind | None = None
    message: str = ""
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class WebWindowCloseResult:
    """Small result returned by ``WebPlugin.close_window``."""

    ok: bool
    window_key: str
    closed: bool
    error: WebErrorKind | None = None
    message: str = ""
    hint: str | None = None
    logical_window_key: str | None = None
    instances: tuple[WebWindowCloseInstance, ...] = ()


@dataclass(frozen=True, slots=True)
class WebBridgeContext:
    """Small public context passed to a Web bridge action handler."""

    origin: str
    user_initiated: bool = True
    window_key: str | None = None
    resource: WebBridgeActionResource = field(default_factory=_unavailable_action_resource, compare=False, repr=False)


WebBridgeActionHandler: TypeAlias = Callable[[WebJSONValue, WebBridgeContext], WebJSONValue]
WebEventPayload: TypeAlias = WebJSONValue
WebResourceImageFormat: TypeAlias = Literal["bytes", "rgba32f"]
WebResourceFileKind: TypeAlias = Literal["binary", "text"]
WebResourceRef: TypeAlias = dict[str, WebJSONValue]
WebStateShape: TypeAlias = Literal["item", "list"]
WebStateSensitivity: TypeAlias = Literal["safe_metadata", "user_content"]
WebStateFieldType: TypeAlias = Literal["string", "number", "integer", "boolean", "object", "array", "null"]


class WebStateFieldSchema(TypedDict):
    """Public field schema returned by ``state.describe``."""

    type: NotRequired[WebStateFieldType]
    nullable: NotRequired[bool]
    enum: NotRequired[tuple[WebJSONScalar, ...]]
    sensitivity: NotRequired[WebStateSensitivity]
    permissions: NotRequired[tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class WebStateQuery:
    """Host-normalized query passed to a Web state provider."""

    fields: tuple[str, ...]
    filter: Mapping[str, WebJSONValue]
    sort: tuple[WebJSONValue, ...]
    limit: int | None
    raw: Mapping[str, WebJSONValue]


@dataclass(frozen=True, slots=True)
class WebStateContext:
    """Small public context passed to a Web state provider."""

    origin: str
    window_key: str | None = None


WebStateHandler: TypeAlias = Callable[[WebStateQuery, WebStateContext], WebJSONValue]


class WebBridgeEvent(Protocol):
    """Public event sub-facade exposed as ``WebBridge.event``."""

    def emit(self, name: str, payload: WebEventPayload = None) -> None: ...


class WebBridgeState(Protocol):
    """Public state sub-facade exposed as ``WebBridge.state``."""

    def __call__(
        self,
        key: str,
        handler: WebStateHandler | None = None,
        *,
        shape: WebStateShape = "item",
        fields: Mapping[str, WebStateFieldSchema] | None = None,
        default_fields: tuple[str, ...] = (),
        filterable: tuple[str, ...] = (),
        sortable: tuple[str, ...] = (),
        default_limit: int | None = None,
        max_limit: int | None = None,
        permissions: tuple[str, ...] = ("nexus_web.state.plugin.read",),
        sensitivity: WebStateSensitivity = "safe_metadata",
    ) -> WebStateHandler | Callable[[WebStateHandler], WebStateHandler]: ...

    def invalidate(self, key: str) -> None: ...


class WebResourceImagePixels(Protocol):
    """Pixel buffer shape accepted by ``WebBridge.resource.image``."""

    def __len__(self) -> int: ...

    def foreach_get(self, target: MutableSequence[float]) -> None: ...


class WebResourceImageSource(Protocol):
    """Image-like source accepted by the high-performance ``rgba32f`` path."""

    @property
    def size(self) -> Sequence[int]: ...

    @property
    def pixels(self) -> WebResourceImagePixels: ...


class WebResourceMeshSource(Protocol):
    """Evaluated Blender mesh-like source accepted by ``WebBridge.resource.mesh``."""

    @property
    def vertices(self) -> object: ...

    @property
    def loops(self) -> object: ...

    @property
    def loop_triangles(self) -> object: ...

    @property
    def corner_normals(self) -> object: ...

    @property
    def uv_layers(self) -> object: ...

    def calc_loop_triangles(self) -> None: ...


class WebResourceMeshObjectSource(Protocol):
    """Blender object-like source accepted by ``WebBridge.resource.mesh``."""

    @property
    def matrix_world(self) -> object: ...

    def evaluated_get(self, depsgraph: object) -> object: ...
    def to_mesh(self) -> object: ...
    def to_mesh_clear(self) -> None: ...


class WebBridgeResource(Protocol):
    """Public resource sub-facade exposed as ``WebBridge.resource``."""

    def image(
        self,
        key: str,
        *,
        mime: str = "application/octet-stream",
        data: bytes | bytearray | memoryview | None = None,
        path: Path | str | None = None,
        image: WebResourceImageSource | None = None,
        source: WebResourceImageSource | None = None,
        format: WebResourceImageFormat = "bytes",
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef: ...

    def file(
        self,
        key: str,
        *,
        path: Path | str,
        mime: str,
        kind: WebResourceFileKind = "binary",
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef: ...

    def bytes(
        self,
        key: str,
        *,
        data: bytes | bytearray | memoryview,
        mime: str,
        kind: WebResourceFileKind = "binary",
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef: ...

    def mesh(
        self,
        key: str,
        *,
        object: WebResourceMeshObjectSource | None = None,
        mesh: WebResourceMeshSource | None = None,
        depsgraph: object | None = None,
        object_matrix: object | None = None,
        max_triangles: int = 500_000,
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef: ...

    def ref(self, key: str, *, window_key: str | None = None) -> WebResourceRef: ...


class WebBridge(Protocol):
    """Small public bridge facade for registering trusted local actions."""

    @property
    def event(self) -> WebBridgeEvent: ...

    @property
    def resource(self) -> WebBridgeResource: ...

    @property
    def state(self) -> WebBridgeState: ...

    def action(
        self,
        name: str,
        handler: WebBridgeActionHandler | None = None,
        *,
        invalidates: tuple[str, ...] = (),
        permissions: tuple[str, ...] = ("nexus_web.action.plugin.call",),
        state_guard_keys: tuple[str, ...] = (),
    ) -> WebBridgeActionHandler | Callable[[WebBridgeActionHandler], WebBridgeActionHandler]: ...

    def remove_action(self, name: str) -> None: ...

    def dispose(self) -> None: ...


__all__ = [
    "WebAreaSummary",
    "WebBridge",
    "WebBridgeActionHandler",
    "WebBridgeActionResource",
    "WebBridgeContext",
    "WebBridgeEvent",
    "WebBridgeResource",
    "WebBridgeState",
    "WebErrorInfo",
    "WebErrorKind",
    "WebEventPayload",
    "WebJSONScalar",
    "WebJSONValue",
    "WebOperationError",
    "WebResourceFileKind",
    "WebResourceImageFormat",
    "WebResourceImagePixels",
    "WebResourceImageSource",
    "WebResourceMeshObjectSource",
    "WebResourceMeshSource",
    "WebResourceRef",
    "WebRuntimeStatus",
    "WebStateContext",
    "WebStateFieldSchema",
    "WebStateFieldType",
    "WebStateHandler",
    "WebStateQuery",
    "WebStateSensitivity",
    "WebStateShape",
    "WebTakenResource",
    "WebWindowCloseInstance",
    "WebWindowCloseResult",
    "WebWindowInstance",
    "WebWindowInstanceAction",
    "WebWindowOpenResult",
    "WebWindowState",
]
