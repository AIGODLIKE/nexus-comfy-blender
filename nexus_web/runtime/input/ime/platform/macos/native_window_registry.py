from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import cast

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ......sharing import get_or_create_owned_state
from .._type_aliases import PointerCoercible
from ..common.opaque_value_coercion import opaque_int_or_zero
from ._objc_runtime import objc_send
from .platform_api import IS_MACOS, cls, get_blender_window, msg0, msg1_bool_result, sel


@dataclass(frozen=True, slots=True)
class MacOSNativeViewSnapshot:
    blender_window_ptr: int
    ns_window_ptr: int
    content_view_ptr: int
    target_view_ptr: int


# This pointer cache is rebuildable execution state, not irreversible ObjC
# infrastructure. Binding it to the active owner generation prevents stale
# view pointers from surviving a provider switch.
def _native_views() -> dict[int, object]:
    return cast(
        dict[int, object],
        get_or_create_owned_state(
            namespace="nexus_web.runtime.input.ime.platform.macos.native_window_registry",
            name="native_views",
            state_kind="runtime.ime.macos.native_window_registry",
            state_abi=1,
            factory=dict,
        ),
    )


def _pointer_value(value: PointerCoercible | None) -> int:
    return opaque_int_or_zero(value)


def _as_objc_ptr(value: PointerCoercible | None) -> ctypes.c_void_p:
    return ctypes.c_void_p(_pointer_value(value))


def _msg0_bool(obj: ctypes.c_void_p, selector: str) -> bool:
    if not _pointer_value(obj):
        return False
    value = objc_send(
        obj=obj,
        selector=selector,
        restype=ctypes.c_bool,
        argtypes=[ctypes.c_void_p, ctypes.c_void_p],
    )
    return bool(value)


def _is_window_visible(window: ctypes.c_void_p) -> bool:
    return _msg0_bool(window, "isVisible")


def _is_nsview(obj: ctypes.c_void_p) -> bool:
    return _pointer_value(obj) > 0 and msg1_bool_result(obj, "isKindOfClass:", cls("NSView"))


def _is_nstextview(obj: ctypes.c_void_p) -> bool:
    return _pointer_value(obj) > 0 and msg1_bool_result(obj, "isKindOfClass:", cls("NSTextView"))


def _responds_to_selector(obj: ctypes.c_void_p, selector: str) -> bool:
    return _pointer_value(obj) > 0 and msg1_bool_result(obj, "respondsToSelector:", sel(selector))


def _is_descendant_or_self(view: ctypes.c_void_p, ancestor: ctypes.c_void_p) -> bool:
    if _pointer_value(view) <= 0 or _pointer_value(ancestor) <= 0:
        return False
    if _pointer_value(view) == _pointer_value(ancestor):
        return True
    return msg1_bool_result(view, "isDescendantOf:", ancestor)


def _is_field_editor(view: ctypes.c_void_p) -> bool:
    return _is_nstextview(view) and _responds_to_selector(view, "isFieldEditor") and _msg0_bool(view, "isFieldEditor")


def _resolve_field_editor_host(field_editor: ctypes.c_void_p, content_view: ctypes.c_void_p) -> ctypes.c_void_p | None:
    delegate = msg0(field_editor, "delegate")
    if not _is_nsview(delegate):
        return None
    if not _is_descendant_or_self(delegate, content_view):
        return None
    return delegate


def _resolve_target_view_ptr(ns_window: PointerCoercible, content_view: PointerCoercible) -> int:
    ns_window_ptr = _as_objc_ptr(ns_window)
    content_view_ptr = _as_objc_ptr(content_view)
    if not _is_nsview(content_view_ptr):
        return 0
    first_responder = msg0(ns_window_ptr, "firstResponder")
    if _is_field_editor(first_responder):
        host_view = _resolve_field_editor_host(first_responder, content_view_ptr)
        if host_view is not None:
            return _pointer_value(host_view)
        return _pointer_value(content_view_ptr)
    if _is_nsview(first_responder) and _is_descendant_or_self(first_responder, content_view_ptr):
        return _pointer_value(first_responder)
    return _pointer_value(content_view_ptr)


def _snapshot_is_valid(snapshot: MacOSNativeViewSnapshot) -> bool:
    if snapshot.blender_window_ptr <= 0:
        return False
    if snapshot.ns_window_ptr <= 0:
        return False
    if snapshot.content_view_ptr <= 0:
        return False
    if snapshot.target_view_ptr <= 0:
        return False
    ns_window = _as_objc_ptr(snapshot.ns_window_ptr)
    if not _is_window_visible(ns_window):
        return False
    if not _is_nsview(_as_objc_ptr(snapshot.content_view_ptr)):
        return False
    if not _is_nsview(_as_objc_ptr(snapshot.target_view_ptr)):
        return False
    return True


def _refresh_snapshot(snapshot: MacOSNativeViewSnapshot) -> MacOSNativeViewSnapshot | None:
    ns_window = _as_objc_ptr(snapshot.ns_window_ptr)
    if not _is_window_visible(ns_window):
        return None
    content_view = msg0(ns_window, "contentView")
    refreshed = MacOSNativeViewSnapshot(
        blender_window_ptr=snapshot.blender_window_ptr,
        ns_window_ptr=snapshot.ns_window_ptr,
        content_view_ptr=_pointer_value(content_view),
        target_view_ptr=_resolve_target_view_ptr(ns_window, content_view),
    )
    return refreshed if _snapshot_is_valid(refreshed) else None


def _store_snapshot(snapshot: MacOSNativeViewSnapshot) -> None:
    _native_views()[snapshot.blender_window_ptr] = (
        snapshot.blender_window_ptr,
        snapshot.ns_window_ptr,
        snapshot.content_view_ptr,
        snapshot.target_view_ptr,
    )


def _native_window_bound_elsewhere(snapshot: MacOSNativeViewSnapshot) -> bool:
    for blender_window_ptr in tuple(_native_views()):
        if blender_window_ptr == snapshot.blender_window_ptr:
            continue
        existing = resolve_native_view(blender_window_ptr)
        if existing is None or existing.ns_window_ptr != snapshot.ns_window_ptr:
            continue
        if _refresh_snapshot(existing) is not None:
            return True
        clear_native_view(blender_window_ptr)
    return False


def observe_current_native_window(*, blender_window_ptr: int) -> bool:
    if not IS_MACOS or blender_window_ptr <= 0:
        if blender_window_ptr > 0:
            clear_native_view(blender_window_ptr)
        return False
    try:
        cached = resolve_native_view(blender_window_ptr)
        if cached is not None:
            refreshed = _refresh_snapshot(cached)
            if refreshed is not None:
                _store_snapshot(refreshed)
                return True
            clear_native_view(blender_window_ptr)
        window_info = get_blender_window()
        if not window_info:
            return False
        ns_window, content_view = window_info
        snapshot = MacOSNativeViewSnapshot(
            blender_window_ptr=blender_window_ptr,
            ns_window_ptr=_pointer_value(ns_window),
            content_view_ptr=_pointer_value(content_view),
            target_view_ptr=_resolve_target_view_ptr(ns_window, content_view),
        )
        if not _snapshot_is_valid(snapshot):
            return False
        if _native_window_bound_elsewhere(snapshot):
            return False
        _store_snapshot(snapshot)
        return True
    except RECOVERABLE_EXCEPTIONS as exc:
        clear_native_view(blender_window_ptr)
        ignore_exception(
            "MacOSNativeWindowRegistry",
            exc,
            "observe current native window failed",
            throttle_key="MacOSNativeWindowRegistry:observe",
        )
        return False


def resolve_native_view(blender_window_ptr: int) -> MacOSNativeViewSnapshot | None:
    if type(blender_window_ptr) is not int or blender_window_ptr <= 0:
        return None
    payload = _native_views().get(blender_window_ptr)
    if payload is None:
        return None
    if not isinstance(payload, tuple):
        raise RuntimeError("Nexus Web macOS native view payload is invalid.")
    values = cast(tuple[object, ...], payload)
    if len(values) != 4 or not all(isinstance(value, int) and not isinstance(value, bool) for value in values):
        raise RuntimeError("Nexus Web macOS native view payload is invalid.")
    typed = cast(tuple[int, int, int, int], values)
    if typed[0] != blender_window_ptr or any(value <= 0 for value in typed):
        raise RuntimeError("Nexus Web macOS native view payload identity is invalid.")
    return MacOSNativeViewSnapshot(
        blender_window_ptr=typed[0],
        ns_window_ptr=typed[1],
        content_view_ptr=typed[2],
        target_view_ptr=typed[3],
    )


def resolve_native_window(blender_window_ptr: int) -> int | None:
    """Resolve a visible window without refreshing its IME target view."""

    if not IS_MACOS or type(blender_window_ptr) is not int or blender_window_ptr <= 0:
        return None
    snapshot = resolve_native_view(blender_window_ptr)
    if snapshot is None:
        if not observe_current_native_window(blender_window_ptr=blender_window_ptr):
            return None
        snapshot = resolve_native_view(blender_window_ptr)
    if snapshot is None:
        return None
    if not _is_window_visible(_as_objc_ptr(snapshot.ns_window_ptr)):
        clear_native_view(blender_window_ptr)
        return None
    return snapshot.ns_window_ptr


def clear_native_view(blender_window_ptr: int) -> None:
    _native_views().pop(blender_window_ptr, None)


__all__ = [
    "MacOSNativeViewSnapshot",
    "clear_native_view",
    "observe_current_native_window",
    "resolve_native_view",
    "resolve_native_window",
]
