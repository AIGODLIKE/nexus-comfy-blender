"""Blender runtime ZIP picker adapter."""

from __future__ import annotations

import secrets
from pathlib import Path

from ...runtime_downloader.controller import DownloaderController
from .. import environment
from ..registry import is_blender_class_registered, register_blender_class, unregister_blender_class

_picker_callbacks: dict[str, object] = {}
_picker_operator_class: type[object] | None = None


def open_runtime_zip_picker(on_choice: object) -> bool:
    global _picker_operator_class
    parts = environment.load_bpy_module()
    if parts is None:
        return False
    if _picker_operator_class is None:
        operator_class = _make_zip_picker_operator(parts)
        if operator_class is None:
            return False
        _register_runtime_zip_picker_class(operator_class)
    token = secrets.token_hex(8)
    _picker_callbacks[token] = on_choice
    context = getattr(parts, "context", None)
    if getattr(context, "window", None) is None or getattr(context, "window_manager", None) is None:
        _picker_callbacks.pop(token, None)
        return False
    ops_namespace = getattr(getattr(parts, "ops", None), "nexus_web", None)
    operator_callable = getattr(ops_namespace, "runtime_zip_picker", None)
    if not callable(operator_callable):
        _picker_callbacks.pop(token, None)
        return False
    result = operator_callable("INVOKE_DEFAULT", operation_id=token)
    if not (isinstance(result, (set, frozenset)) and "RUNNING_MODAL" in result):
        _picker_callbacks.pop(token, None)
        return False
    return True


def _make_zip_picker_operator(module: object) -> type[object] | None:
    type_namespace = getattr(module, "types", None)
    props = getattr(module, "props", None)
    operator_base = getattr(type_namespace, "Operator", None)
    string_property = getattr(props, "StringProperty", None)
    if not isinstance(operator_base, type) or not callable(string_property):
        return None
    annotations: dict[str, object] = {
        "operation_id": string_property(options={"HIDDEN", "SKIP_SAVE"}),
        "filepath": string_property(subtype="FILE_PATH"),
        "filter_glob": string_property(default="*.zip", options={"HIDDEN"}),
    }

    def invoke(self: object, context: object, event: object) -> set[str]:
        del event
        fileselect_add = getattr(getattr(context, "window_manager", None), "fileselect_add", None)
        if not callable(fileselect_add):
            return {"CANCELLED"}
        fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self: object, context: object) -> set[str]:
        del context
        _finish_zip_picker(getattr(self, "operation_id", ""), str(getattr(self, "filepath", "") or ""))
        return {"FINISHED"}

    def cancel(self: object, context: object) -> None:
        del context
        _finish_zip_picker(getattr(self, "operation_id", ""), "")

    namespace: dict[str, object] = {
        "bl_idname": "nexus_web.runtime_zip_picker",
        "bl_label": "Nexus Runtime ZIP",
        "bl_options": {"INTERNAL"},
        "__annotations__": annotations,
        "invoke": invoke,
        "execute": execute,
        "cancel": cancel,
    }
    return type("NEXUS_WEB_OT_runtime_zip_picker", (operator_base,), namespace)


def _finish_zip_picker(operation_id: str, filepath: str) -> None:
    callback = _picker_callbacks.pop(str(operation_id or ""), None)
    if not callable(callback):
        return
    callback(Path(filepath) if filepath else None)


def _register_runtime_zip_picker_class(operator_class: type[object]) -> None:
    global _picker_operator_class
    _picker_operator_class = operator_class
    try:
        register_blender_class(operator_class)
    except (RuntimeError, TypeError) as install_error:
        error = (
            install_error
            if isinstance(install_error, RuntimeError)
            else RuntimeError("Blender runtime ZIP picker registration failed.")
        )
        try:
            _unregister_runtime_zip_picker_class(operator_class)
        except RuntimeError as cleanup_error:
            error.add_note(f"Runtime ZIP picker registration rollback failed: {cleanup_error}")
        else:
            _picker_operator_class = None
        if error is install_error:
            raise
        raise error from install_error


def _unregister_runtime_zip_picker_class(operator_class: type[object]) -> None:
    try:
        unregister_blender_class(operator_class)
    except RuntimeError as unregister_error:
        try:
            still_registered = is_blender_class_registered(operator_class)
        except RuntimeError as query_error:
            raise unregister_error from query_error
        if still_registered:
            raise unregister_error from None


def uninstall_runtime_zip_picker() -> None:
    global _picker_operator_class
    _picker_callbacks.clear()
    operator_class = _picker_operator_class
    if operator_class is None:
        return
    _unregister_runtime_zip_picker_class(operator_class)
    _picker_operator_class = None


def open_downloader_zip_picker(downloader: DownloaderController) -> None:
    from ...contracts.errors import ignore_exception

    def on_zip_chosen(path: Path | None) -> None:
        if path is None:
            return
        try:
            downloader.request_local_install(path)
        except RuntimeError as exc:
            ignore_exception(
                "NexusWebBackend",
                exc,
                "failed to start a local runtime ZIP install",
                throttle_key="NexusWebBackend:downloader_local_install",
            )

    try:
        opened = open_runtime_zip_picker(on_zip_chosen)
    except RuntimeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to open the runtime ZIP picker",
            throttle_key="NexusWebBackend:downloader_zip_picker",
        )
        return
    if not opened:
        ignore_exception(
            "NexusWebBackend",
            RuntimeError("runtime ZIP picker could not open without a live window"),
            "runtime ZIP picker was not opened",
            throttle_key="NexusWebBackend:downloader_zip_picker_closed",
        )


__all__ = ["open_downloader_zip_picker", "open_runtime_zip_picker", "uninstall_runtime_zip_picker"]
