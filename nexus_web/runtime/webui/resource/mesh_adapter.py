"""Optional host adapter for Blender mesh resource publication."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class WebResourceMeshAdapter:
    current_depsgraph: Callable[[], object]


_adapter: WebResourceMeshAdapter | None = None


def set_resource_mesh_adapter(adapter: WebResourceMeshAdapter | None) -> None:
    global _adapter
    _adapter = adapter


def resource_mesh_adapter() -> WebResourceMeshAdapter | None:
    return _adapter


__all__ = [
    "WebResourceMeshAdapter",
    "resource_mesh_adapter",
    "set_resource_mesh_adapter",
]
