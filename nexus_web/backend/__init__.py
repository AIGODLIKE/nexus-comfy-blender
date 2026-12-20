"""Nexus Web backend boundary."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .driver_state import (
    DRIVER_NAMESPACE_UNAVAILABLE_MESSAGE,
    driver_namespace,
)
from .environment import (
    BACKEND_UNAVAILABLE_MESSAGE,
    current_blender_binary_path,
    current_blender_version,
    current_gpu_backend_type,
    load_bpy_module,
    load_gpu_module,
    require_bpy_module,
)
from .input.event_operator import (
    bring_web_host_event_operators_to_front,
    ensure_web_host_event_operator,
    install_web_host_event_operator,
    invalidate_web_host_event_operator_windows,
    reconcile_web_host_event_operator_windows,
    uninstall_web_host_event_operator,
    web_host_event_operator_window_pointers,
)
from .input.pointer import current_pressed_pointer_buttons, current_window_cursor_point
from .registry import (
    append_app_handler,
    is_timer_registered,
    register_blender_class,
    register_timer,
    remove_app_handler,
    unregister_blender_class,
    unregister_timer,
)
from .resource_io.images import install_resource_image_adapter
from .resource_io.meshes import install_resource_mesh_adapter
from .viewport.area import (
    AreaRegionSnapshot,
    BlenderAreaCandidateSnapshot,
    BlenderAreaKeySnapshot,
    BlenderAreaLifecycleSnapshot,
    BlenderAreaPointSnapshot,
    BlenderWindowLifecycleSnapshot,
    area_at_window_point,
    current_context_area_key,
    current_context_area_space_pointers,
    current_window_region_rect_for_area,
    current_window_region_size,
    current_window_region_size_for_area,
    list_area_candidates,
    list_bindable_area_keys,
    list_window_area_lifecycle_snapshots,
    snapshot_area_regions,
)
from .viewport.display import (
    current_display_refresh_hz,
    current_ui_scale,
    current_web_frame_rate,
    current_web_window_display_scale,
    highest_display_refresh_hz,
)
from .viewport.draw import (
    add_bindable_draw_handlers,
    raise_bindable_draw_handlers,
    remove_bindable_draw_handlers,
    run_with_alpha_blend,
    tag_bindable_redraw,
)
from .webui.state.providers import (
    BLENDER_ACTIVE_OBJECT_STATE_KEY,
    BLENDER_CONTEXT_STATE_KEY,
    BLENDER_DEPSGRAPH_STATE_KEYS,
    BLENDER_OBJECT_STATE_KEY,
    BLENDER_OBJECTS_STATE_KEY,
    BLENDER_SELECTION_STATE_KEY,
    BLENDER_STATE_KEYS,
    BlenderWebUIStateError,
    BlenderWebUIStateProviderSpec,
    blender_webui_state_provider_specs,
    install_blender_webui_state_watchers,
    uninstall_blender_webui_state_watchers,
)

if TYPE_CHECKING:
    from .resource_io.external_file_drop import ExternalFileDropPort

install_resource_image_adapter()
install_resource_mesh_adapter()


def current_clipboard_file_paths() -> tuple[Path, ...]:
    from .resource_io.external_file_clipboard import current_clipboard_file_paths as _current

    return _current()


def install_external_file_drop_handler(port: ExternalFileDropPort) -> bool:
    from .resource_io.external_file_drop import install_external_file_drop_handler as _install

    return _install(port)


def uninstall_external_file_drop_handler() -> None:
    from .resource_io.external_file_drop import uninstall_external_file_drop_handler as _uninstall

    _uninstall()


def install_resource_file_dialog() -> bool:
    from .resource_io.file_dialog import install_resource_file_dialog as _install

    return _install()


def uninstall_resource_file_dialog() -> None:
    from .resource_io.file_dialog import uninstall_resource_file_dialog as _uninstall

    _uninstall()


def read_clipboard_bitmap_png() -> bytes | None:
    from .resource_io.clipboard import read_clipboard_bitmap_png as _read

    return _read()


__all__ = [
    "AreaRegionSnapshot",
    "BACKEND_UNAVAILABLE_MESSAGE",
    "BLENDER_ACTIVE_OBJECT_STATE_KEY",
    "BLENDER_CONTEXT_STATE_KEY",
    "BLENDER_DEPSGRAPH_STATE_KEYS",
    "BLENDER_OBJECTS_STATE_KEY",
    "BLENDER_OBJECT_STATE_KEY",
    "BLENDER_SELECTION_STATE_KEY",
    "BLENDER_STATE_KEYS",
    "BlenderAreaKeySnapshot",
    "BlenderAreaLifecycleSnapshot",
    "BlenderAreaCandidateSnapshot",
    "BlenderAreaPointSnapshot",
    "BlenderWindowLifecycleSnapshot",
    "BlenderWebUIStateError",
    "BlenderWebUIStateProviderSpec",
    "DRIVER_NAMESPACE_UNAVAILABLE_MESSAGE",
    "add_bindable_draw_handlers",
    "append_app_handler",
    "blender_webui_state_provider_specs",
    "bring_web_host_event_operators_to_front",
    "current_blender_binary_path",
    "current_blender_version",
    "current_context_area_key",
    "current_context_area_space_pointers",
    "current_display_refresh_hz",
    "current_web_frame_rate",
    "current_gpu_backend_type",
    "current_window_cursor_point",
    "current_pressed_pointer_buttons",
    "current_clipboard_file_paths",
    "highest_display_refresh_hz",
    "current_ui_scale",
    "current_web_window_display_scale",
    "area_at_window_point",
    "current_window_region_rect_for_area",
    "current_window_region_size",
    "current_window_region_size_for_area",
    "driver_namespace",
    "ensure_web_host_event_operator",
    "is_timer_registered",
    "invalidate_web_host_event_operator_windows",
    "install_web_host_event_operator",
    "install_external_file_drop_handler",
    "install_resource_file_dialog",
    "read_clipboard_bitmap_png",
    "uninstall_resource_file_dialog",
    "install_blender_webui_state_watchers",
    "install_resource_image_adapter",
    "install_resource_mesh_adapter",
    "list_bindable_area_keys",
    "list_window_area_lifecycle_snapshots",
    "list_area_candidates",
    "load_bpy_module",
    "load_gpu_module",
    "raise_bindable_draw_handlers",
    "reconcile_web_host_event_operator_windows",
    "register_blender_class",
    "register_timer",
    "remove_app_handler",
    "remove_bindable_draw_handlers",
    "require_bpy_module",
    "run_with_alpha_blend",
    "snapshot_area_regions",
    "tag_bindable_redraw",
    "unregister_blender_class",
    "uninstall_blender_webui_state_watchers",
    "uninstall_external_file_drop_handler",
    "uninstall_web_host_event_operator",
    "unregister_timer",
    "web_host_event_operator_window_pointers",
]
