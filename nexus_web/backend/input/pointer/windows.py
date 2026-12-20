"""Windows cursor sampling and Web cursor application."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from collections.abc import Callable, Iterable
from ctypes import POINTER, byref, c_bool
from pathlib import Path
from typing import cast

from ....contracts.dynlib import load_windll
from ....contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ....contracts.platform import is_windows
from ....runtime.input.blender_window import context_window_pointer as _context_window_pointer
from ....runtime.input.cursor import WebCursorIntent
from ....runtime.input.protocol import (
    WEB_POINTER_BUTTON_LEFT,
    WEB_POINTER_BUTTON_MIDDLE,
    WEB_POINTER_BUTTON_NONE,
    WEB_POINTER_BUTTON_RIGHT,
)
from ....runtime.input.windows_native_window import (
    clear_windows_native_windows,
    forget_windows_native_window,
    remember_windows_native_window,
    resolve_windows_native_window,
)
from ....runtime.input.windows_window_identity import (
    coerce_hwnd as _coerce_hwnd,
)
from ....runtime.input.windows_window_identity import (
    is_current_process_window as _shared_is_current_process_window,
)
from ....runtime.input.windows_window_identity import (
    resolve_current_process_foreground_hwnd as _shared_resolve_current_process_foreground_hwnd,
)

IS_WINDOWS = is_windows()

_DYLIB_DOMAIN = "web.backend"
_user32: ctypes.CDLL | None = None
_kernel32: ctypes.CDLL | None = None
_gdi32: ctypes.CDLL | None = None
_cursor_bridge: ctypes.CDLL | None = None
_active_web_hwnd: int | None = None
_owned_web_cursor: int | None = None

POINT = wintypes.POINT
RECT = wintypes.RECT
_VK_LBUTTON = 0x01
_VK_RBUTTON = 0x02
_VK_MBUTTON = 0x04
_SM_SWAPBUTTON = 23
_GA_ROOT = 2
_DIB_RGB_COLORS = 0
_BI_RGB = 0
_SYSTEM_CURSOR_IDS = {
    "arrow": 32512,
    "help": 32651,
    "resize_nwse": 32642,
    "resize_nesw": 32643,
}


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class RGBQUAD(ctypes.Structure):
    _fields_ = [
        ("rgbBlue", wintypes.BYTE),
        ("rgbGreen", wintypes.BYTE),
        ("rgbRed", wintypes.BYTE),
        ("rgbReserved", wintypes.BYTE),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", RGBQUAD * 1),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(
        category,
        exc,
        message,
        throttle_key="NexusWebBackend:cursor_windows:dylib",
    )


def _load_optional_windll(name: str, tag: str) -> ctypes.CDLL | None:
    return load_windll(
        name,
        required=False,
        tag=tag,
        domain=_DYLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )


def _get_user32() -> ctypes.CDLL | None:
    global _user32
    if not IS_WINDOWS:
        return None
    if _user32 is not None:
        return _user32
    user32 = _load_optional_windll("user32", "backend.cursor.windows.user32")
    if user32 is None:
        return None
    try:
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.WindowFromPoint.argtypes = [POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = c_bool
        user32.GetCursorPos.argtypes = [POINTER(POINT)]
        user32.GetCursorPos.restype = c_bool
        user32.ScreenToClient.argtypes = [wintypes.HWND, POINTER(POINT)]
        user32.ScreenToClient.restype = c_bool
        user32.GetClientRect.argtypes = [wintypes.HWND, POINTER(RECT)]
        user32.GetClientRect.restype = c_bool
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.LoadCursorW.restype = ctypes.c_void_p
        user32.CreateIconIndirect.argtypes = [POINTER(ICONINFO)]
        user32.CreateIconIndirect.restype = ctypes.c_void_p
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        user32.DestroyIcon.restype = c_bool
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows cursor APIs",
            throttle_key="NexusWebBackend:cursor_windows:user32",
        )
        return None
    _user32 = user32
    return _user32


def _get_kernel32() -> ctypes.CDLL | None:
    global _kernel32
    if not IS_WINDOWS:
        return None
    if _kernel32 is not None:
        return _kernel32
    kernel32 = _load_optional_windll("kernel32", "backend.cursor.windows.kernel32")
    if kernel32 is None:
        return None
    try:
        kernel32.GetCurrentProcessId.argtypes = []
        kernel32.GetCurrentProcessId.restype = wintypes.DWORD
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows process APIs",
            throttle_key="NexusWebBackend:cursor_windows:kernel32",
        )
        return None
    _kernel32 = kernel32
    return _kernel32


def _get_gdi32() -> ctypes.CDLL | None:
    global _gdi32
    if not IS_WINDOWS:
        return None
    if _gdi32 is not None:
        return _gdi32
    gdi32 = _load_optional_windll("gdi32", "backend.cursor.windows.gdi32")
    if gdi32 is None:
        return None
    try:
        gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p,
            POINTER(BITMAPINFO),
            wintypes.UINT,
            POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.CreateBitmap.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
        ]
        gdi32.CreateBitmap.restype = wintypes.HBITMAP
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = c_bool
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows cursor bitmap APIs",
            throttle_key="NexusWebBackend:cursor_windows:gdi32",
        )
        return None
    _gdi32 = gdi32
    return _gdi32


def prepare_windows_native_window_context(context: object) -> int | None:
    """Bind the current event window to the hovered foreground Win32 window."""

    window_pointer = _context_window_pointer(context)
    if window_pointer <= 0:
        return None
    foreground = _resolve_current_process_foreground_hwnd()
    if foreground is None:
        forget_windows_native_window(window_pointer=window_pointer)
        return None
    existing = resolve_windows_native_window(
        window_pointer=window_pointer,
        validate=_is_current_process_window,
    )
    if existing is not None:
        if existing == foreground:
            return existing
        forget_windows_native_window(window_pointer=window_pointer)
        return None
    hovered = _resolve_current_process_cursor_root_hwnd()
    if hovered is None or hovered != foreground:
        return None
    remember_windows_native_window(window_pointer=window_pointer, hwnd=hovered)
    return hovered


def clear_windows_native_window_context(context: object) -> None:
    """Forget the Win32 binding associated with one Blender context window."""

    forget_windows_native_window(window_pointer=_context_window_pointer(context))


def clear_all_windows_native_window_contexts() -> None:
    """Forget every cached Blender-to-Win32 window binding."""

    clear_windows_native_windows()


def _is_sole_blender_window(context: object, window_pointer: int) -> bool:
    raw_windows = getattr(getattr(context, "window_manager", None), "windows", None)
    if not isinstance(raw_windows, Iterable):
        return False
    windows = tuple(cast(Iterable[object], raw_windows))
    if len(windows) != 1:
        return False
    as_pointer = getattr(windows[0], "as_pointer", None)
    return callable(as_pointer) and as_pointer() == window_pointer


def _resolve_inactive_hovered_hwnd(context: object) -> int | None:
    window_pointer = _context_window_pointer(context)
    if window_pointer <= 0:
        return None
    foreground = _resolve_current_process_foreground_hwnd()
    existing = resolve_windows_native_window(
        window_pointer=window_pointer,
        validate=_is_current_process_window,
    )
    hovered = _resolve_current_process_cursor_root_hwnd()
    if existing is not None:
        if existing == foreground or hovered == existing or (foreground is None and hovered is None):
            return existing
        return None
    if hovered is None:
        return None
    if hovered == foreground:
        remember_windows_native_window(window_pointer=window_pointer, hwnd=hovered)
        return hovered
    return hovered if _is_sole_blender_window(context, window_pointer) else None


def current_window_cursor_point(
    context: object | None = None,
    *,
    allow_inactive_hovered: bool = False,
) -> tuple[float, float] | None:
    """Return one verified Blender window cursor point in Blender coordinates."""

    user32 = _get_user32()
    if context is None:
        hwnd = _resolve_current_process_foreground_hwnd()
    elif allow_inactive_hovered:
        hwnd = _resolve_inactive_hovered_hwnd(context)
    else:
        hwnd = prepare_windows_native_window_context(context)
    if user32 is None or hwnd is None:
        return None
    client_rect = RECT()
    get_client_rect = cast(Callable[[int, object], bool], user32.GetClientRect)
    if not bool(get_client_rect(hwnd, byref(client_rect))):
        return None
    raw_width = int(client_rect.right - client_rect.left)
    raw_height = int(client_rect.bottom - client_rect.top)
    client_height = max(1, raw_height)
    point = POINT()
    get_cursor_pos = cast(Callable[[object], bool], user32.GetCursorPos)
    screen_to_client = cast(Callable[[int, object], bool], user32.ScreenToClient)
    if not bool(get_cursor_pos(byref(point))) or not bool(screen_to_client(hwnd, byref(point))):
        return None
    if allow_inactive_hovered and not (0 <= int(point.x) < raw_width and 0 <= int(point.y) < raw_height):
        return None
    # Blender numbers client pixel rows from zero at the bottom.
    return (float(int(point.x)), float(client_height - 1 - int(point.y)))


def current_windows_pressed_pointer_buttons(context: object) -> int | None:
    """Return logical pressed buttons for the verified Blender context window."""

    window_pointer = _context_window_pointer(context)
    if window_pointer <= 0:
        return None
    user32 = _get_user32()
    hwnd = resolve_windows_native_window(
        window_pointer=window_pointer,
        validate=_is_current_process_window,
    )
    if user32 is None or hwnd is None or _resolve_current_process_foreground_hwnd() != hwnd:
        return None
    get_async_key_state = cast(Callable[[int], int], user32.GetAsyncKeyState)
    get_system_metrics = cast(Callable[[int], int], user32.GetSystemMetrics)
    swapped = bool(get_system_metrics(_SM_SWAPBUTTON))
    logical_left = _VK_RBUTTON if swapped else _VK_LBUTTON
    logical_right = _VK_LBUTTON if swapped else _VK_RBUTTON
    buttons = WEB_POINTER_BUTTON_NONE
    if int(get_async_key_state(logical_left)) & 0x8000:
        buttons |= WEB_POINTER_BUTTON_LEFT
    if int(get_async_key_state(logical_right)) & 0x8000:
        buttons |= WEB_POINTER_BUTTON_RIGHT
    if int(get_async_key_state(_VK_MBUTTON)) & 0x8000:
        buttons |= WEB_POINTER_BUTTON_MIDDLE
    return buttons


def set_windows_web_cursor(
    *,
    kind: str,
    intent: WebCursorIntent | None = None,
) -> bool:
    """Persist one Web cursor on the hovered Blender top-level window."""

    user32 = _get_user32()
    hwnd = _resolve_current_process_cursor_root_hwnd()
    if user32 is None or hwnd is None:
        return False
    try:
        owned = False
        if kind == "custom":
            if intent is None:
                return False
            handle = _create_custom_cursor(intent)
            owned = True
        else:
            resource_id = _SYSTEM_CURSOR_IDS.get(kind, _SYSTEM_CURSOR_IDS["arrow"])
            load_cursor = cast(Callable[[object, object], object], user32.LoadCursorW)
            handle = _coerce_handle(load_cursor(None, ctypes.c_void_p(resource_id)))
        if handle is None:
            return False
        return _set_active_windows_cursor(hwnd, handle, owned=owned)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to set Windows Web cursor",
            throttle_key=f"NexusWebBackend:cursor_windows:set:{kind}",
        )
        return False


def release_windows_web_cursor() -> bool:
    global _active_web_hwnd, _owned_web_cursor

    if _active_web_hwnd is None:
        return True
    if not _release_native_cursor_lease():
        return False
    owned = _owned_web_cursor
    _active_web_hwnd = None
    _owned_web_cursor = None
    if owned is not None:
        _destroy_windows_cursor(owned)
    return True


def _set_active_windows_cursor(hwnd: int, handle: int, *, owned: bool) -> bool:
    global _active_web_hwnd, _owned_web_cursor

    previous_owned = _owned_web_cursor
    if not _apply_native_cursor_lease(hwnd, handle):
        if owned:
            _destroy_windows_cursor(handle)
        return False
    _active_web_hwnd = hwnd
    _owned_web_cursor = handle if owned else None
    if previous_owned is not None and previous_owned != handle:
        _destroy_windows_cursor(previous_owned)
    return True


def _apply_native_cursor_lease(hwnd: int, handle: int) -> bool:
    bridge = _get_cursor_bridge()
    if bridge is None:
        return False
    try:
        apply_cursor = cast(Callable[[object, object], object], bridge.nexus_web_bridge_windows_cursor_apply)
        status = apply_cursor(ctypes.c_uint64(hwnd), ctypes.c_uint64(handle))
        return isinstance(status, int) and not isinstance(status, bool) and status == 0
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to apply persistent Windows Web cursor lease",
            throttle_key="NexusWebBackend:cursor_windows:native_apply",
        )
        return False


def _release_native_cursor_lease() -> bool:
    bridge = _get_cursor_bridge()
    if bridge is None:
        return False
    try:
        release_cursor = cast(Callable[[], object], bridge.nexus_web_bridge_windows_cursor_release)
        status = release_cursor()
        return isinstance(status, int) and not isinstance(status, bool) and status == 0
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to release persistent Windows Web cursor lease",
            throttle_key="NexusWebBackend:cursor_windows:native_release",
        )
        return False


def _get_cursor_bridge() -> ctypes.CDLL | None:
    global _cursor_bridge

    if not IS_WINDOWS:
        return None
    if _cursor_bridge is not None:
        return _cursor_bridge
    from ....native.loader import load_native_bridge_base_library, resolve_native_bridge_candidate
    from ....native.platforms import bridge_bundle_root, current_native_bridge_platform

    layout = current_native_bridge_platform()
    if layout is None:
        return None
    web_root = Path(__file__).resolve().parents[3]
    try:
        candidate = resolve_native_bridge_candidate(bridge_bundle_root(web_root, layout))
        _cursor_bridge = load_native_bridge_base_library(candidate).library
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to load Windows cursor bridge",
            throttle_key="NexusWebBackend:cursor_windows:native_load",
        )
        return None
    return _cursor_bridge


def _create_custom_cursor(intent: WebCursorIntent) -> int | None:
    user32 = _get_user32()
    gdi32 = _get_gdi32()
    if (
        user32 is None
        or gdi32 is None
        or not intent.valid
        or intent.width <= 0
        or intent.height <= 0
        or len(intent.bgra) != intent.width * intent.height * 4
    ):
        return None
    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = intent.width
    info.bmiHeader.biHeight = -intent.height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = _BI_RGB
    info.bmiHeader.biSizeImage = len(intent.bgra)
    bits = ctypes.c_void_p()
    create_dib = cast(Callable[..., object], gdi32.CreateDIBSection)
    color_bitmap = _coerce_handle(
        create_dib(
            None,
            byref(info),
            _DIB_RGB_COLORS,
            byref(bits),
            None,
            0,
        )
    )
    if color_bitmap is None:
        return None
    if not bits:
        _delete_gdi_object(color_bitmap)
        return None
    mask_bitmap: int | None = None
    try:
        ctypes.memmove(bits, intent.bgra, len(intent.bgra))
        mask_stride = ((intent.width + 15) // 16) * 2
        mask = ctypes.create_string_buffer(mask_stride * intent.height)
        create_bitmap = cast(Callable[..., object], gdi32.CreateBitmap)
        mask_bitmap = _coerce_handle(
            create_bitmap(
                intent.width,
                intent.height,
                1,
                1,
                ctypes.cast(mask, ctypes.c_void_p),
            )
        )
        if mask_bitmap is None:
            return None
        icon_info = ICONINFO(
            False,
            intent.hotspot_x,
            intent.hotspot_y,
            wintypes.HBITMAP(mask_bitmap),
            wintypes.HBITMAP(color_bitmap),
        )
        create_icon = cast(Callable[[object], object], user32.CreateIconIndirect)
        return _coerce_handle(create_icon(byref(icon_info)))
    finally:
        _delete_gdi_object(color_bitmap)
        if mask_bitmap is not None:
            _delete_gdi_object(mask_bitmap)


def _delete_gdi_object(handle: int) -> None:
    gdi32 = _get_gdi32()
    if gdi32 is None:
        return
    delete_object = cast(Callable[[object], bool], gdi32.DeleteObject)
    delete_object(wintypes.HGDIOBJ(handle))


def _destroy_windows_cursor(handle: int) -> None:
    user32 = _get_user32()
    if user32 is None:
        return
    destroy_icon = cast(Callable[[object], bool], user32.DestroyIcon)
    destroy_icon(ctypes.c_void_p(handle))


def _resolve_current_process_foreground_hwnd() -> int | None:
    return _shared_resolve_current_process_foreground_hwnd(
        load_user32=_get_user32,
        load_kernel32=_get_kernel32,
    )


def _resolve_current_process_cursor_root_hwnd() -> int | None:
    user32 = _get_user32()
    if user32 is None:
        return None
    point = POINT()
    get_cursor_pos = cast(Callable[[object], bool], user32.GetCursorPos)
    if not bool(get_cursor_pos(byref(point))):
        return None
    window_from_point = cast(Callable[[POINT], object | int | None], user32.WindowFromPoint)
    hovered = _coerce_hwnd(window_from_point(point))
    if hovered is None:
        return None
    get_ancestor = cast(Callable[[int, int], object | int | None], user32.GetAncestor)
    root = _coerce_hwnd(get_ancestor(hovered, _GA_ROOT))
    if root is None or not _is_current_process_window_on_current_thread(root):
        return None
    return root


def _is_current_process_window(hwnd: int) -> bool:
    return _shared_is_current_process_window(
        hwnd,
        user32=_get_user32(),
        kernel32=_get_kernel32(),
    )


def _is_current_process_window_on_current_thread(hwnd: int) -> bool:
    user32 = _get_user32()
    kernel32 = _get_kernel32()
    if user32 is None or kernel32 is None or not _is_current_process_window(hwnd):
        return False
    pid = wintypes.DWORD()
    get_window_thread_process_id = cast(Callable[[int, object], int], user32.GetWindowThreadProcessId)
    window_thread_id = int(get_window_thread_process_id(hwnd, byref(pid)))
    get_current_thread_id = cast(Callable[[], int], kernel32.GetCurrentThreadId)
    return window_thread_id > 0 and window_thread_id == int(get_current_thread_id())


def _coerce_handle(value: object | int | None) -> int | None:
    raw = getattr(value, "value", value)
    if raw is None or not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
        return None
    return raw


__all__ = [
    "clear_all_windows_native_window_contexts",
    "clear_windows_native_window_context",
    "current_window_cursor_point",
    "current_windows_pressed_pointer_buttons",
    "prepare_windows_native_window_context",
    "release_windows_web_cursor",
    "set_windows_web_cursor",
]
