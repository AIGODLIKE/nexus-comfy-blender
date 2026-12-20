"""Plugin-bound public resource facade helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ._public_conversion import raise_web_operation_error
from .public import (
    WebBridgeResource,
    WebResourceFileKind,
    WebResourceImageFormat,
    WebResourceImageSource,
    WebResourceMeshObjectSource,
    WebResourceMeshSource,
    WebResourceRef,
)


class _Bridge(Protocol):
    @property
    def resource(self) -> WebBridgeResource: ...


@dataclass(frozen=True, slots=True)
class WebBridgeResourceFacade:
    _get_bridge: Callable[[], _Bridge]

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
        try:
            return self._get_bridge().resource.image(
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
        except (RuntimeError, TypeError, ValueError) as exc:
            raise_web_operation_error(exc)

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
        try:
            return self._get_bridge().resource.file(
                key=key,
                path=path,
                mime=mime,
                kind=kind,
                window_key=window_key,
                ttl_seconds=ttl_seconds,
            )
        except (RuntimeError, TypeError, ValueError) as exc:
            raise_web_operation_error(exc)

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
        try:
            return self._get_bridge().resource.bytes(
                key=key,
                data=data,
                mime=mime,
                kind=kind,
                window_key=window_key,
                ttl_seconds=ttl_seconds,
            )
        except (RuntimeError, TypeError, ValueError) as exc:
            raise_web_operation_error(exc)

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
        try:
            return self._get_bridge().resource.mesh(
                key=key,
                object=object,
                mesh=mesh,
                depsgraph=depsgraph,
                object_matrix=object_matrix,
                max_triangles=max_triangles,
                window_key=window_key,
                ttl_seconds=ttl_seconds,
            )
        except (RuntimeError, TypeError, ValueError) as exc:
            raise_web_operation_error(exc)

    def ref(self, key: str, *, window_key: str | None = None) -> WebResourceRef:
        try:
            return self._get_bridge().resource.ref(key, window_key=window_key)
        except (RuntimeError, TypeError, ValueError) as exc:
            raise_web_operation_error(exc)


__all__ = ["WebBridgeResourceFacade"]
