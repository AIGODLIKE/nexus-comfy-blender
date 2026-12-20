"""Blender FileHandler bridge for Nexus Web external file drops."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from ...contracts.errors import ignore_exception
from ...runtime.input.blender_window import context_window_pointer
from .. import environment, registry
from ..input.pointer import current_window_cursor_point
from ..viewport.area import area_at_window_point, current_context_area_key

_FILE_EXTENSIONS = ".png;.jpg;.jpeg;.webp;.gif;.svg;.hdr;.txt;.md;.json;.csv;.css;.excalidraw"
_FILE_EXTENSION_SET = frozenset(value for value in _FILE_EXTENSIONS.split(";") if value)
_OPERATOR_IDNAME = "nexus_web.external_file_import"
_MISSING_POLL_DROP: Final = object()
_file_drop_operator_class: type[object] | None = None
_file_drop_handler_class: type[object] | None = None
_file_drop_port: ExternalFileDropPort | None = None
_native_file_handler_patches: dict[type[object], _NativeFileHandlerPatch] = {}


@dataclass(frozen=True, slots=True)
class ExternalFileDropAreaPoint:
    window_pointer: int
    area_pointer: int
    x: float
    y: float
    over_blocking_panel: bool = False


@dataclass(frozen=True, slots=True)
class ExternalFileDropProbe:
    coordinates_available: bool
    point: ExternalFileDropAreaPoint | None = None
    blocked_by_blender_ui: bool = False
    window_pointer: int | None = None
    area_pointer: int | None = None
    non_bindable_area: bool = False


class ExternalFileDropPort(Protocol):
    def poll_drop(self, *, probe: ExternalFileDropProbe) -> bool: ...

    def should_suppress_native_drop(self, *, probe: ExternalFileDropProbe) -> bool: ...

    def dispatch_drop(self, *, paths: tuple[Path, ...]) -> bool: ...

    def clear(self) -> None: ...


@dataclass(frozen=True, slots=True)
class _FileDropRegistrationParts:
    operator_base: type[object]
    file_handler_base: type[object]
    string_property: Callable[..., object]
    collection_property: Callable[..., object]
    file_list_element: object


@dataclass(frozen=True, slots=True)
class _NativeFileHandlerPatch:
    raw_poll_drop: object
    installed_poll_drop: object


def install_external_file_drop_handler(port: ExternalFileDropPort) -> bool:
    """Install the Host port before registering Blender file-drop classes."""

    global _file_drop_port
    handler_ready = _reconcile_file_drop_registration()
    previous_port = _file_drop_port
    if previous_port is not None and previous_port is not port:
        previous_port.clear()
    _file_drop_port = port
    if handler_ready:
        _install_native_suppression_or_rollback()
        return True

    parts = _file_drop_registration_parts()
    if parts is None:
        _clear_file_drop_port()
        return False
    operator_class = _make_file_drop_operator_class(parts)
    handler_class = _make_file_drop_handler_class(parts)
    try:
        _register_file_drop_classes(operator_class=operator_class, handler_class=handler_class)
        _install_native_suppression_or_rollback()
    except RuntimeError:
        _clear_file_drop_port()
        raise
    return True


def _reconcile_file_drop_registration() -> bool:
    if _file_drop_operator_class is not None and _file_drop_handler_class is not None:
        registered = registry.is_blender_class_registered(
            _file_drop_operator_class
        ) and registry.is_blender_class_registered(_file_drop_handler_class)
        if registered:
            return True
        uninstall_external_file_drop_handler()
    elif _file_drop_operator_class is not None or _file_drop_handler_class is not None:
        uninstall_external_file_drop_handler()
    return False


def _install_native_suppression_or_rollback() -> None:
    try:
        _install_native_file_handler_suppression()
    except RuntimeError as install_error:
        try:
            uninstall_external_file_drop_handler()
        except RuntimeError as cleanup_error:
            install_error.add_note(f"External file drop rollback failed: {cleanup_error}")
        raise


def _file_drop_registration_parts() -> _FileDropRegistrationParts | None:
    module = environment.load_bpy_module()
    if module is None:
        return None
    type_namespace = getattr(module, "types", None)
    props = getattr(module, "props", None)
    operator_base = getattr(type_namespace, "Operator", None)
    file_handler_base = getattr(type_namespace, "FileHandler", None)
    string_property = getattr(props, "StringProperty", None)
    collection_property = getattr(props, "CollectionProperty", None)
    file_list_element = getattr(type_namespace, "OperatorFileListElement", None)
    if (
        not isinstance(operator_base, type)
        or not isinstance(file_handler_base, type)
        or not callable(string_property)
        or not callable(collection_property)
        or file_list_element is None
    ):
        return None
    return _FileDropRegistrationParts(
        operator_base=operator_base,
        file_handler_base=file_handler_base,
        string_property=string_property,
        collection_property=collection_property,
        file_list_element=file_list_element,
    )


def _make_file_drop_operator_class(parts: _FileDropRegistrationParts) -> type[object]:
    def invoke(self: object, context: object, event: object) -> set[str]:
        port = _file_drop_port
        if port is None:
            return {"CANCELLED"}
        if not port.poll_drop(probe=_drop_probe_from_event(context, event)):
            return {"CANCELLED"}
        return _execute_external_file_import(operator=self)

    def execute(self: object, context: object) -> set[str]:
        _, _, non_bindable_area, blocked_by_region = _probe_context_identity(context)
        if blocked_by_region or non_bindable_area:
            port = _file_drop_port
            if port is not None:
                port.poll_drop(probe=_unavailable_drop_probe(context))
            return {"CANCELLED"}
        return _execute_external_file_import(operator=self)

    namespace: dict[str, object] = {
        "bl_idname": _OPERATOR_IDNAME,
        "bl_label": "Nexus Web External File Import",
        "bl_options": {"INTERNAL"},
        "__annotations__": {
            "filepath": parts.string_property(subtype="FILE_PATH", options={"SKIP_SAVE", "HIDDEN"}),
            "directory": parts.string_property(subtype="DIR_PATH", options={"SKIP_SAVE", "HIDDEN"}),
            "files": parts.collection_property(type=parts.file_list_element, options={"SKIP_SAVE", "HIDDEN"}),
        },
        "invoke": invoke,
        "execute": execute,
    }
    return type("NEXUS_WEB_OT_external_file_import", (parts.operator_base,), namespace)


def _make_file_drop_handler_class(parts: _FileDropRegistrationParts) -> type[object]:
    def poll_drop(cls: type[object], context: object) -> bool:
        del cls
        return _poll_drop(context)

    namespace: dict[str, object] = {
        "bl_idname": "NEXUSWEB_FH_external_files",
        "bl_label": "Nexus Web External Files",
        "bl_import_operator": _OPERATOR_IDNAME,
        "bl_file_extensions": _FILE_EXTENSIONS,
        "poll_drop": classmethod(poll_drop),
    }
    return type("NEXUSWEB_FH_external_files", (parts.file_handler_base,), namespace)


def _register_file_drop_classes(*, operator_class: type[object], handler_class: type[object]) -> None:
    global _file_drop_handler_class
    global _file_drop_operator_class

    try:
        if _file_drop_operator_class is None:
            _file_drop_operator_class = operator_class
            registry.register_blender_class(operator_class)
        if _file_drop_handler_class is None:
            _file_drop_handler_class = handler_class
            registry.register_blender_class(handler_class)
    except RuntimeError:
        if _file_drop_handler_class is not None:
            try:
                _unregister_file_drop_class(_file_drop_handler_class)
            except RuntimeError as exc:
                ignore_exception(
                    "NexusWebBackend",
                    exc,
                    "failed to rollback external file drop handler registration",
                    throttle_key="NexusWebBackend:external_drop_rollback",
                )
            else:
                _file_drop_handler_class = None
        if _file_drop_operator_class is not None:
            try:
                _unregister_file_drop_class(_file_drop_operator_class)
            except RuntimeError as exc:
                ignore_exception(
                    "NexusWebBackend",
                    exc,
                    "failed to rollback external file drop operator registration",
                    throttle_key="NexusWebBackend:external_drop_rollback",
                )
            else:
                _file_drop_operator_class = None
        raise


def uninstall_external_file_drop_handler() -> None:
    """Clear the Host port and unregister Blender file-drop classes."""

    global _file_drop_operator_class
    global _file_drop_handler_class
    handler_class = _file_drop_handler_class
    operator_class = _file_drop_operator_class
    _clear_file_drop_port()
    errors: list[RuntimeError] = []
    try:
        _restore_native_file_handler_suppression()
    except RuntimeError as exc:
        errors.append(exc)
    if handler_class is not None:
        try:
            _unregister_file_drop_class(handler_class)
        except RuntimeError as exc:
            errors.append(exc)
        else:
            _file_drop_handler_class = None
    if operator_class is not None:
        try:
            _unregister_file_drop_class(operator_class)
        except RuntimeError as exc:
            errors.append(exc)
        else:
            _file_drop_operator_class = None
    if errors:
        for cleanup_error in errors[1:]:
            errors[0].add_note(f"Additional external file drop cleanup failed: {cleanup_error}")
        raise errors[0]


def _clear_file_drop_port() -> None:
    global _file_drop_port
    port = _file_drop_port
    _file_drop_port = None
    if port is not None:
        port.clear()


def _unregister_file_drop_class(registered_class: type[object]) -> None:
    try:
        registry.unregister_blender_class(registered_class)
    except RuntimeError as unregister_error:
        try:
            still_registered = registry.is_blender_class_registered(registered_class)
        except RuntimeError as query_error:
            raise unregister_error from query_error
        if still_registered:
            raise unregister_error from None


def _poll_drop(context: object) -> bool:
    port = _file_drop_port
    if port is None:
        return False
    return port.poll_drop(probe=_current_drop_probe(context))


def _should_suppress_native_drop(context: object) -> bool:
    port = _file_drop_port
    if port is None:
        return False
    return port.should_suppress_native_drop(probe=_current_drop_probe(context))


def _install_native_file_handler_suppression() -> None:
    module = environment.load_bpy_module()
    type_namespace = getattr(module, "types", None) if module is not None else None
    if type_namespace is None:
        raise RuntimeError("Blender FileHandler types are unavailable.")
    installed_now: list[type[object]] = []
    for handler_class in _candidate_native_file_handler_classes(type_namespace):
        existing_patch = _native_file_handler_patches.get(handler_class)
        if existing_patch is not None:
            current_poll_drop = vars(handler_class).get("poll_drop", _MISSING_POLL_DROP)
            if current_poll_drop is existing_patch.installed_poll_drop:
                continue
            _native_file_handler_patches.pop(handler_class, None)
        original_poll_drop = getattr(handler_class, "poll_drop", None)
        if not callable(original_poll_drop):
            continue
        raw_poll_drop = vars(handler_class).get("poll_drop", _MISSING_POLL_DROP)
        installed_poll_drop = _make_native_suppression_poll_drop(original_poll_drop)
        try:
            _set_file_handler_poll_drop(
                handler_class,
                installed_poll_drop,
            )
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            install_error = RuntimeError("Failed to patch native Blender file handler poll_drop.")
            try:
                _restore_native_file_handler_patches(tuple(installed_now))
            except RuntimeError as cleanup_error:
                install_error.add_note(f"Partial native file handler rollback failed: {cleanup_error}")
            raise install_error from exc
        _native_file_handler_patches[handler_class] = _NativeFileHandlerPatch(
            raw_poll_drop=raw_poll_drop,
            installed_poll_drop=installed_poll_drop,
        )
        installed_now.append(handler_class)


def _restore_native_file_handler_suppression() -> None:
    _restore_native_file_handler_patches(tuple(_native_file_handler_patches))


def _restore_native_file_handler_patches(handler_classes: tuple[type[object], ...]) -> None:
    errors: list[RuntimeError] = []
    for handler_class in handler_classes:
        patch = _native_file_handler_patches.get(handler_class)
        if patch is None:
            continue
        try:
            current_poll_drop = vars(handler_class).get("poll_drop", _MISSING_POLL_DROP)
            if current_poll_drop is patch.installed_poll_drop:
                if patch.raw_poll_drop is _MISSING_POLL_DROP:
                    _delete_file_handler_poll_drop(handler_class)
                else:
                    _set_file_handler_poll_drop(handler_class, patch.raw_poll_drop)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            if isinstance(exc, RuntimeError):
                errors.append(exc)
            else:
                errors.append(RuntimeError("Failed to restore native Blender file handler poll_drop."))
            continue
        _native_file_handler_patches.pop(handler_class, None)
    if errors:
        for cleanup_error in errors[1:]:
            errors[0].add_note(f"Additional native file handler restore failed: {cleanup_error}")
        raise errors[0]


def _candidate_native_file_handler_classes(type_namespace: object) -> tuple[type[object], ...]:
    candidates: list[type[object]] = []
    for name in dir(type_namespace):
        handler_class = getattr(type_namespace, name, None)
        if not isinstance(handler_class, type):
            continue
        if getattr(handler_class, "bl_import_operator", None) == _OPERATOR_IDNAME:
            continue
        if _handler_extensions_overlap(getattr(handler_class, "bl_file_extensions", None)):
            candidates.append(handler_class)
    return tuple(candidates)


def _handler_extensions_overlap(value: object) -> bool:
    if not isinstance(value, str):
        return False
    return any(item.strip().lower() in _FILE_EXTENSION_SET for item in value.split(";"))


def _make_native_suppression_poll_drop(original_poll_drop: Callable[[object], object]) -> object:
    def poll_drop(cls: type[object], context: object) -> bool:
        del cls
        if _should_suppress_native_drop(context):
            return False
        return bool(original_poll_drop(context))

    return classmethod(poll_drop)


def _set_file_handler_poll_drop(handler_class: type[object], value: object) -> None:
    type.__setattr__(handler_class, "poll_drop", value)


def _delete_file_handler_poll_drop(handler_class: type[object]) -> None:
    type.__delattr__(handler_class, "poll_drop")


def _context_over_blocking_region(context: object) -> bool:
    region = getattr(context, "region", None)
    region_type = getattr(region, "type", None)
    return isinstance(region_type, str) and bool(region_type) and region_type != "WINDOW"


def _probe_context_identity(context: object) -> tuple[int | None, int | None, bool, bool]:
    blocked_by_region = _context_over_blocking_region(context)
    area_key = current_context_area_key(context)
    if area_key is not None:
        return (area_key.window_pointer, area_key.area_pointer, False, blocked_by_region)
    non_bindable_area = getattr(context, "area", None) is not None
    window_ptr = context_window_pointer(context)
    return (window_ptr if window_ptr > 0 else None, None, non_bindable_area, blocked_by_region)


def _unavailable_drop_probe(context: object) -> ExternalFileDropProbe:
    window_pointer, area_pointer, non_bindable_area, blocked_by_region = _probe_context_identity(context)
    return ExternalFileDropProbe(
        coordinates_available=False,
        blocked_by_blender_ui=blocked_by_region,
        window_pointer=window_pointer,
        area_pointer=area_pointer,
        non_bindable_area=non_bindable_area,
    )


def _drop_probe_from_event(context: object, event: object) -> ExternalFileDropProbe:
    x = getattr(event, "mouse_x", None)
    y = getattr(event, "mouse_y", None)
    if not isinstance(x, int | float) or isinstance(x, bool):
        return _unavailable_drop_probe(context)
    if not isinstance(y, int | float) or isinstance(y, bool):
        return _unavailable_drop_probe(context)
    return _drop_probe_at_window_point(context, window_x=float(x), window_y=float(y))


def _current_drop_probe(context: object) -> ExternalFileDropProbe:
    cursor = current_window_cursor_point(context, allow_inactive_hovered=True)
    if cursor is None:
        return _unavailable_drop_probe(context)
    return _drop_probe_at_window_point(context, window_x=cursor[0], window_y=cursor[1])


def _drop_probe_at_window_point(context: object, *, window_x: float, window_y: float) -> ExternalFileDropProbe:
    window_pointer, area_pointer, non_bindable_area, blocked_by_region = _probe_context_identity(context)
    point = area_at_window_point(context, window_x=window_x, window_y=window_y)
    if point is None:
        return ExternalFileDropProbe(
            coordinates_available=True,
            point=None,
            blocked_by_blender_ui=blocked_by_region,
            window_pointer=window_pointer,
            area_pointer=area_pointer,
            non_bindable_area=non_bindable_area,
        )
    same_context_area = (not non_bindable_area) and (area_pointer is None or point.area_pointer == area_pointer)
    over_blocking = point.over_blocking_panel or (blocked_by_region and same_context_area)
    return ExternalFileDropProbe(
        coordinates_available=True,
        point=ExternalFileDropAreaPoint(
            window_pointer=point.window_pointer,
            area_pointer=point.area_pointer,
            x=point.region_x,
            y=point.region_y,
            over_blocking_panel=over_blocking,
        ),
        blocked_by_blender_ui=over_blocking,
        window_pointer=point.window_pointer,
        area_pointer=point.area_pointer,
        non_bindable_area=False,
    )


def _execute_external_file_import(*, operator: object) -> set[str]:
    paths = _operator_paths(operator)
    port = _file_drop_port
    if port is None or not paths:
        return {"CANCELLED"}
    if port.dispatch_drop(paths=paths):
        return {"FINISHED"}
    return {"CANCELLED"}


def _operator_paths(operator: object) -> tuple[Path, ...]:
    directory = Path(str(getattr(operator, "directory", "") or ""))
    raw_files = getattr(operator, "files", None)
    paths: list[Path] = []
    if directory.is_absolute() and raw_files is not None:
        for item in raw_files:
            name = str(getattr(item, "name", "") or "")
            if name:
                paths.append(directory / name)
    if paths:
        return tuple(paths)
    filepath = Path(str(getattr(operator, "filepath", "") or ""))
    return (filepath,) if filepath.is_absolute() else ()


__all__ = [
    "ExternalFileDropAreaPoint",
    "ExternalFileDropPort",
    "ExternalFileDropProbe",
    "install_external_file_drop_handler",
    "uninstall_external_file_drop_handler",
]
