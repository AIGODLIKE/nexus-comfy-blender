"""Blender resource input/output adapters."""

from .clipboard import read_clipboard_bitmap_png
from .external_file_clipboard import current_clipboard_file_paths
from .file_dialog import (
    install_resource_file_dialog,
    invoke_pick_directory,
    invoke_pick_files,
    invoke_save_file,
    uninstall_resource_file_dialog,
)
from .images import install_resource_image_adapter
from .meshes import install_resource_mesh_adapter

__all__ = [
    "current_clipboard_file_paths",
    "install_resource_file_dialog",
    "install_resource_image_adapter",
    "install_resource_mesh_adapter",
    "invoke_pick_directory",
    "invoke_pick_files",
    "invoke_save_file",
    "read_clipboard_bitmap_png",
    "uninstall_resource_file_dialog",
]
