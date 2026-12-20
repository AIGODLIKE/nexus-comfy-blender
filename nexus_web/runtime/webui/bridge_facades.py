"""Small WebUI bridge sub-facades shared by public and examples callers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ...contracts.client_context import WebClientContextLike
from ...public import (
    WebEventPayload,
    WebResourceFileKind,
    WebResourceImageFormat,
    WebResourceImageSource,
    WebResourceMeshObjectSource,
    WebResourceMeshSource,
    WebResourceRef,
)
from .event_dispatch import emit_webui_event


@dataclass(frozen=True, slots=True)
class WebUIBridgeEventFacade:
    _client_context: WebClientContextLike
    _require_open: Callable[[], None]

    def emit(self, name: str, payload: WebEventPayload = None) -> None:
        self._require_open()
        self._client_context.require_active(operation="emit WebUI event")
        emit_webui_event(
            plugin_id=self._client_context.plugin_id,
            client_key=self._client_context.client_key,
            name=name,
            payload=payload,
        )


@dataclass(frozen=True, slots=True)
class WebUIBridgeResourceFacade:
    _client_context: WebClientContextLike
    _require_open: Callable[[], None]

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
    ) -> WebResourceRef:
        from .resource.public import register_public_image_resource

        self._require_open()
        return register_public_image_resource(
            client_context=self._client_context,
            key=key,
            mime=mime,
            data=data,
            path=path,
            image=image,
            source=source,
            format=format,
            window_key=window_key,
            ttl_seconds=ttl_seconds,
        )

    def file(
        self,
        key: str,
        *,
        path: Path | str,
        mime: str,
        kind: WebResourceFileKind = "binary",
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef:
        from .resource.public import register_public_file_resource

        self._require_open()
        return register_public_file_resource(
            client_context=self._client_context,
            key=key,
            path=path,
            mime=mime,
            kind=kind,
            window_key=window_key,
            ttl_seconds=ttl_seconds,
        )

    def bytes(
        self,
        key: str,
        *,
        data: bytes | bytearray | memoryview,
        mime: str,
        kind: WebResourceFileKind = "binary",
        window_key: str | None = None,
        ttl_seconds: float | None = None,
    ) -> WebResourceRef:
        from .resource.public import register_public_bytes_resource

        self._require_open()
        return register_public_bytes_resource(
            client_context=self._client_context,
            key=key,
            data=data,
            mime=mime,
            kind=kind,
            window_key=window_key,
            ttl_seconds=ttl_seconds,
        )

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
    ) -> WebResourceRef:
        from .resource.public import register_public_mesh_resource

        self._require_open()
        return register_public_mesh_resource(
            client_context=self._client_context,
            key=key,
            object=object,
            mesh=mesh,
            depsgraph=depsgraph,
            object_matrix=object_matrix,
            max_triangles=max_triangles,
            window_key=window_key,
            ttl_seconds=ttl_seconds,
        )

    def ref(self, key: str, *, window_key: str | None = None) -> WebResourceRef:
        from .resource.public import public_resource_ref

        self._require_open()
        return public_resource_ref(client_context=self._client_context, key=key, window_key=window_key)


__all__ = [
    "WebUIBridgeEventFacade",
    "WebUIBridgeResourceFacade",
]
