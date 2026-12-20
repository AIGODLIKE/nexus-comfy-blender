"""Blender file/directory/save dialog operators for Resource IO.

Mirrors the dynamic-class pattern in ``external_file_drop.py``: Blender
operator classes are built at runtime via ``type(name, (bases,), namespace)``
because the base class and property factories only exist once ``bpy`` is
available. Unlike file drop (driven entirely by native drag events), these
operators show a real file browser via ``window_manager.fileselect_add``, so
opening one and reading back the user's choice always requires a live
Blender window; that path has not been exercised outside source review.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...identity.runtime import PYTHON_PACKAGE
from ..environment import load_bpy_module, require_bpy_module
from ..registry import (
    is_blender_class_registered,
    register_blender_class,
    unregister_blender_class,
)


@dataclass(frozen=True, slots=True)
class _DialogRegistrationParts:
    operator_base: type[object]
    bool_property: Callable[..., object]
    string_property: Callable[..., object]
    collection_property: Callable[..., object]
    file_list_element: object


@dataclass(frozen=True, slots=True)
class _DialogKindSpec:
    """Static shape for one of the four dialog operators.

    No "kind" tag travels in the result payload: ``host/resource_io/operations.py``'s
    ``OperationKind`` already distinguishes ``pick_files`` / ``import_directory`` /
    ``pick_save_target`` / ``pick_save_directory`` (a directory pick can mean
    either of the latter two), and the caller that started the operation
    already knows which one it asked for. Backend only ever reports raw paths
    and completed/cancelled status.

    ``directory``/``filepath`` are declared without HIDDEN/SKIP_SAVE (matching
    the working ``examples`` file-select precedent) because those flags only
    affect generic redo-panel UI generation, not the dedicated file-browser
    widgets that read these property names by convention. ``files`` keeps the
    HIDDEN/SKIP_SAVE pair every multi-file Blender import operator uses.
    ``include_check_existing`` is separated from ``include_filepath`` so the
    single-file open dialog never triggers save-style overwrite checks.
    """

    operator_name: str
    idname: str
    class_name: str
    label: str
    include_directory: bool
    include_files: bool
    include_filepath: bool
    include_check_existing: bool
    include_filter_glob: bool
    reject_directory_filepath: bool = False


_PICK_FILE_SPEC = _DialogKindSpec(
    operator_name="resource_pick_file",
    idname=f"{PYTHON_PACKAGE}.resource_pick_file",
    class_name="NEXUS_WEB_OT_resource_pick_file",
    label="Nexus Web Pick File",
    include_directory=False,
    include_files=False,
    include_filepath=True,
    include_check_existing=False,
    include_filter_glob=True,
    reject_directory_filepath=True,
)
_PICK_FILES_SPEC = _DialogKindSpec(
    operator_name="resource_pick_files",
    idname=f"{PYTHON_PACKAGE}.resource_pick_files",
    class_name="NEXUS_WEB_OT_resource_pick_files",
    label="Nexus Web Pick Files",
    include_directory=True,
    include_files=True,
    include_filepath=False,
    include_check_existing=False,
    include_filter_glob=True,
)
_PICK_DIRECTORY_SPEC = _DialogKindSpec(
    operator_name="resource_pick_directory",
    idname=f"{PYTHON_PACKAGE}.resource_pick_directory",
    class_name="NEXUS_WEB_OT_resource_pick_directory",
    label="Nexus Web Pick Directory",
    include_directory=True,
    include_files=False,
    include_filepath=False,
    include_check_existing=False,
    include_filter_glob=False,
)
_SAVE_FILE_SPEC = _DialogKindSpec(
    operator_name="resource_save_file",
    idname=f"{PYTHON_PACKAGE}.resource_save_file",
    class_name="NEXUS_WEB_OT_resource_save_file",
    label="Nexus Web Save File",
    include_directory=False,
    include_files=False,
    include_filepath=True,
    include_check_existing=True,
    include_filter_glob=True,
)
_DIALOG_SPECS: tuple[_DialogKindSpec, ...] = (
    _PICK_FILE_SPEC,
    _PICK_FILES_SPEC,
    _PICK_DIRECTORY_SPEC,
    _SAVE_FILE_SPEC,
)

DialogCompletion = Callable[[tuple[str, ...] | None], None]
_installed_dialog_classes: tuple[type[object], ...] | None = None
_pending_dialog_callbacks: dict[str, DialogCompletion] = {}


def install_resource_file_dialog() -> bool:
    """Register the pick-files / pick-directory / save-file operators.

    Registration itself is unit tested with a fake ``bpy`` module; actually
    driving ``invoke_pick_files`` / ``invoke_pick_directory`` / ``invoke_save_file``
    against a real window and reading the user's choice back requires a live
    Blender session and is left to real-machine verification.
    """

    global _installed_dialog_classes
    if _installed_dialog_classes is not None:
        if len(_installed_dialog_classes) == len(_DIALOG_SPECS):
            return True
        uninstall_resource_file_dialog()
    parts = _dialog_registration_parts()
    if parts is None:
        return False
    classes = tuple(_make_dialog_operator_class(parts, spec) for spec in _DIALOG_SPECS)
    _register_dialog_classes(classes)
    return True


def uninstall_resource_file_dialog() -> None:
    """Cancel pending operations, then unregister the dialog operators."""

    global _installed_dialog_classes
    classes = _installed_dialog_classes
    errors = _cancel_pending_dialogs()
    remaining = list(classes or ())
    if classes is None:
        if errors:
            raise errors[0]
        return
    for operator_class in reversed(classes):
        try:
            _unregister_dialog_class(operator_class)
        except RuntimeError as exc:
            errors.append(exc)
            continue
        remaining.remove(operator_class)
        _installed_dialog_classes = tuple(remaining) or None
    if errors:
        for cleanup_error in errors[1:]:
            errors[0].add_note(f"Additional Resource IO dialog cleanup failed: {cleanup_error}")
        raise errors[0]


def _cancel_pending_dialogs() -> list[RuntimeError]:
    errors: list[RuntimeError] = []
    for operation_id in tuple(_pending_dialog_callbacks):
        callback = _pending_dialog_callbacks.pop(operation_id, None)
        if callback is None:
            continue
        try:
            callback(None)
        except RECOVERABLE_EXCEPTIONS as exc:
            error = (
                exc
                if isinstance(exc, RuntimeError)
                else RuntimeError("Resource IO dialog cancellation callback failed.")
            )
            if error is not exc:
                error.__cause__ = exc
            errors.append(error)
    return errors


def _dialog_registration_parts() -> _DialogRegistrationParts | None:
    module = load_bpy_module()
    if module is None:
        return None
    type_namespace = getattr(module, "types", None)
    props = getattr(module, "props", None)
    operator_base = getattr(type_namespace, "Operator", None)
    bool_property = getattr(props, "BoolProperty", None)
    string_property = getattr(props, "StringProperty", None)
    collection_property = getattr(props, "CollectionProperty", None)
    file_list_element = getattr(type_namespace, "OperatorFileListElement", None)
    if (
        not isinstance(operator_base, type)
        or not callable(bool_property)
        or not callable(string_property)
        or not callable(collection_property)
        or file_list_element is None
    ):
        return None
    return _DialogRegistrationParts(
        operator_base=operator_base,
        bool_property=bool_property,
        string_property=string_property,
        collection_property=collection_property,
        file_list_element=file_list_element,
    )


def _make_dialog_operator_class(parts: _DialogRegistrationParts, spec: _DialogKindSpec) -> type[object]:
    annotations: dict[str, object] = {
        "operation_id": parts.string_property(options={"HIDDEN", "SKIP_SAVE"}),
    }
    if spec.include_directory:
        annotations["directory"] = parts.string_property(subtype="DIR_PATH")
    if spec.include_check_existing:
        annotations["check_existing"] = parts.bool_property(default=True, options={"HIDDEN", "SKIP_SAVE"})
    if spec.include_filepath:
        annotations["filepath"] = parts.string_property(subtype="FILE_PATH")
    if spec.include_files:
        annotations["files"] = parts.collection_property(
            type=parts.file_list_element,
            options={"HIDDEN", "SKIP_SAVE"},
        )
    if spec.include_filter_glob:
        annotations["filter_glob"] = parts.string_property(options={"HIDDEN"})

    def invoke(self: object, context: object, event: object) -> set[str]:
        del event
        return _invoke_fileselect(self, context)

    def execute(self: object, context: object) -> set[str]:
        del context
        return _finish_dialog_operator(self, spec=spec)

    def cancel(self: object, context: object) -> None:
        del context
        _cancel_dialog_operator(self)

    namespace: dict[str, object] = {
        "bl_idname": spec.idname,
        "bl_label": spec.label,
        "bl_options": {"INTERNAL"},
        "__annotations__": annotations,
        "invoke": invoke,
        "execute": execute,
        "cancel": cancel,
    }
    return type(spec.class_name, (parts.operator_base,), namespace)


def _register_dialog_classes(classes: tuple[type[object], ...]) -> None:
    global _installed_dialog_classes

    registered = list(_installed_dialog_classes or ())
    try:
        for operator_class in classes:
            if operator_class in registered:
                continue
            registered.append(operator_class)
            _installed_dialog_classes = tuple(registered)
            register_blender_class(operator_class)
    except RuntimeError:
        for operator_class in tuple(reversed(registered)):
            try:
                _unregister_dialog_class(operator_class)
            except RuntimeError as exc:
                ignore_exception(
                    "NexusWebBackend",
                    exc,
                    "failed to rollback Resource IO dialog operator registration",
                    throttle_key="NexusWebBackend:resource_dialog_rollback",
                )
                continue
            registered.remove(operator_class)
            _installed_dialog_classes = tuple(registered) or None
        raise
    _installed_dialog_classes = tuple(registered)


def _unregister_dialog_class(operator_class: type[object]) -> None:
    try:
        unregister_blender_class(operator_class)
    except RuntimeError as unregister_error:
        try:
            still_registered = is_blender_class_registered(operator_class)
        except RuntimeError as query_error:
            raise unregister_error from query_error
        if still_registered:
            raise unregister_error from None


def _invoke_fileselect(operator: object, context: object) -> set[str]:
    window_manager = getattr(context, "window_manager", None)
    fileselect_add = getattr(window_manager, "fileselect_add", None)
    if not callable(fileselect_add):
        return {"CANCELLED"}
    fileselect_add(operator)
    return {"RUNNING_MODAL"}


def _finish_dialog_operator(operator: object, *, spec: _DialogKindSpec) -> set[str]:
    operation_id = _operator_operation_id(operator)
    if operation_id:
        paths = _operator_selected_paths(operator, spec=spec)
        _complete_dialog(operation_id=operation_id, paths=paths)
    return {"FINISHED"}


def _cancel_dialog_operator(operator: object) -> None:
    operation_id = _operator_operation_id(operator)
    if operation_id:
        _complete_dialog(operation_id=operation_id, paths=None)


def _operator_operation_id(operator: object) -> str:
    return str(getattr(operator, "operation_id", "") or "")


def _operator_selected_paths(operator: object, *, spec: _DialogKindSpec) -> tuple[str, ...]:
    if spec.include_files:
        directory = str(getattr(operator, "directory", "") or "")
        names = _collection_item_names(getattr(operator, "files", None))
        return _combine_directory_file_names(directory, names)
    if spec.include_directory:
        directory = str(getattr(operator, "directory", "") or "")
        return (directory,) if directory else ()
    if spec.include_filepath:
        filepath = str(getattr(operator, "filepath", "") or "")
        if not filepath:
            return ()
        if spec.reject_directory_filepath and not _is_selected_file_path(filepath):
            return ()
        return (filepath,)
    return ()


def _is_windows_drive_path(path: str) -> bool:
    return len(path) >= 2 and path[0].isascii() and path[0].isalpha() and path[1] == ":"


def _initial_single_file_path(initial_directory: str | None) -> str:
    """Format an initial directory for a single-file ``filepath`` browser."""

    if not initial_directory:
        return ""
    candidate = (
        str(Path(initial_directory).parent)
        if "\x00" not in initial_directory and os.path.isfile(initial_directory)
        else initial_directory
    )
    if candidate.endswith(("/", "\\")):
        return candidate
    if "\\" in candidate:
        return f"{candidate}\\"
    if "/" in candidate:
        return f"{candidate}/"
    if _is_windows_drive_path(candidate):
        return f"{candidate}\\"
    return f"{candidate}{os.sep}"


def _is_selected_file_path(filepath: str) -> bool:
    """Return True when a single-file open dialog returned a file, not a directory."""

    if not filepath or filepath.endswith(("/", "\\")):
        return False
    if len(filepath) == 2 and _is_windows_drive_path(filepath):
        return False
    if _is_windows_drive_path(filepath) or "\\" in filepath:
        name = PureWindowsPath(filepath).name
    else:
        name = PurePosixPath(filepath).name
    if not name or name in {".", ".."}:
        return False
    return not os.path.isdir(filepath)


def _collection_item_names(raw_files: Iterable[object] | None) -> tuple[str, ...]:
    """Read ``.name`` off each ``OperatorFileListElement``-like item."""

    if raw_files is None:
        return ()
    names: list[str] = []
    for item in raw_files:
        name = str(getattr(item, "name", "") or "")
        if name:
            names.append(name)
    return tuple(names)


def _combine_directory_file_names(directory: str, names: Sequence[str]) -> tuple[str, ...]:
    """Join a picked directory with each picked file name into full paths."""

    if not directory or not names:
        return ()
    base = Path(directory)
    return tuple(str(base / name) for name in names)


def _complete_dialog(*, operation_id: str, paths: tuple[str, ...] | None) -> None:
    callback = _pending_dialog_callbacks.pop(operation_id, None)
    if callback is not None:
        callback(paths)


def invoke_pick_files(
    *,
    operation_id: str,
    on_complete: DialogCompletion,
    filter_glob: str = "",
    initial_directory: str | None = None,
    multiple: bool = True,
) -> bool:
    """Open the multi-file or single-file picker; its callback records the result.

    Requires a live Blender window; not exercised outside source review.
    """

    if multiple:
        return _invoke_dialog_operator(
            _PICK_FILES_SPEC.operator_name,
            operation_id=operation_id,
            on_complete=on_complete,
            directory=initial_directory or "",
            filter_glob=filter_glob,
        )
    return _invoke_dialog_operator(
        _PICK_FILE_SPEC.operator_name,
        operation_id=operation_id,
        on_complete=on_complete,
        filepath=_initial_single_file_path(initial_directory),
        filter_glob=filter_glob,
    )


def invoke_pick_directory(
    *,
    operation_id: str,
    on_complete: DialogCompletion,
    initial_directory: str | None = None,
) -> bool:
    """Open the directory picker; serves both import-from and save-to targets.

    Which of those it serves is host-level intent, not something the backend
    dialog needs to know. Requires a live Blender window; not exercised
    outside source review.
    """

    return _invoke_dialog_operator(
        _PICK_DIRECTORY_SPEC.operator_name,
        operation_id=operation_id,
        on_complete=on_complete,
        directory=initial_directory or "",
    )


def invoke_save_file(
    *,
    operation_id: str,
    on_complete: DialogCompletion,
    filter_glob: str = "",
    initial_filepath: str | None = None,
) -> bool:
    """Open the save-file browser, pre-filled with a suggested file name.

    Blender has no distinct "Save As" dialog semantics; the pre-filled
    ``filepath`` is what makes this feel like one. Requires a live Blender
    window; not exercised outside source review.
    """

    return _invoke_dialog_operator(
        _SAVE_FILE_SPEC.operator_name,
        operation_id=operation_id,
        on_complete=on_complete,
        filepath=initial_filepath or "",
        filter_glob=filter_glob,
    )


def _invoke_dialog_operator(
    operator_name: str,
    *,
    operation_id: str,
    on_complete: DialogCompletion,
    **initial_props: str,
) -> bool:
    if not operation_id or operation_id in _pending_dialog_callbacks:
        return False
    module = require_bpy_module()
    context = getattr(module, "context", None)
    if not _dialog_invoke_context_ready(context):
        return False
    ops_namespace = getattr(getattr(module, "ops", None), PYTHON_PACKAGE, None)
    operator_callable = getattr(ops_namespace, operator_name, None)
    if not callable(operator_callable):
        return False
    _pending_dialog_callbacks[operation_id] = on_complete
    try:
        result = operator_callable("INVOKE_DEFAULT", operation_id=operation_id, **initial_props)
    except RECOVERABLE_EXCEPTIONS as exc:
        _pending_dialog_callbacks.pop(operation_id, None)
        if isinstance(exc, RuntimeError) and _operator_poll_context_missing_window(exc):
            return False
        raise
    if not _operator_result_contains(result, "RUNNING_MODAL"):
        _pending_dialog_callbacks.pop(operation_id, None)
        return False
    return True


def _dialog_invoke_context_ready(context: object) -> bool:
    if getattr(context, "window", None) is None:
        return False
    return getattr(context, "window_manager", None) is not None


# INTENTIONAL_LOCAL_COPY: These two tiny Blender operator guards also live in
# event_operator.py; keeping each backend self-contained avoids a utility module for two call sites.
def _operator_poll_context_missing_window(exc: RuntimeError) -> bool:
    message = str(exc)
    return "poll()" in message and "window" in message


def _operator_result_contains(result: object, expected: str) -> bool:
    if isinstance(result, (set, frozenset)):
        return expected in result
    return False


__all__ = [
    "DialogCompletion",
    "install_resource_file_dialog",
    "invoke_pick_directory",
    "invoke_pick_files",
    "invoke_save_file",
    "uninstall_resource_file_dialog",
]
