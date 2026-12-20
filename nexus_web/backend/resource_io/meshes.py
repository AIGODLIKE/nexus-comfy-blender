"""Blender mesh adapter for Web resource publication."""

from __future__ import annotations

from ...runtime.webui.resource.mesh_adapter import WebResourceMeshAdapter, set_resource_mesh_adapter
from ..environment import require_bpy_module


def install_resource_mesh_adapter() -> None:
    set_resource_mesh_adapter(WebResourceMeshAdapter(current_depsgraph=current_depsgraph))


def current_depsgraph() -> object:
    bpy = require_bpy_module()
    context = getattr(bpy, "context", None)
    evaluated_depsgraph_get = getattr(context, "evaluated_depsgraph_get", None)
    if not callable(evaluated_depsgraph_get):
        raise RuntimeError("Blender evaluated depsgraph is unavailable.")
    return evaluated_depsgraph_get()


__all__ = ["install_resource_mesh_adapter"]
