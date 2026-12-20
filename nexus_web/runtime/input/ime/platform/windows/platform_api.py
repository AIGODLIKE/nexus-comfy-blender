from __future__ import annotations

import ctypes
from _ctypes import CFuncPtr
from collections.abc import Callable
from ctypes import POINTER, byref, c_bool, c_int, c_void_p, wintypes
from typing import cast

from ......contracts.dynlib import load_windll
from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ......contracts.platform import is_windows
from ....windows_window_identity import (
    is_current_process_window as _shared_is_current_process_window,
)
from ....windows_window_identity import (
    resolve_current_process_foreground_hwnd as _shared_resolve_current_process_foreground_hwnd,
)

IS_WINDOWS = is_windows()

_DYNLIB_DOMAIN = "nexus_web.runtime.input.ime.platform.windows"
_user32: ctypes.CDLL | None = None
_kernel32: ctypes.CDLL | None = None
_imm32: ctypes.CDLL | None = None

LRESULT = ctypes.c_int64 if ctypes.sizeof(c_void_p) == 8 else ctypes.c_long
WPARAM = wintypes.WPARAM
LPARAM = wintypes.LPARAM
RECT = wintypes.RECT
POINT = wintypes.POINT
MSG = wintypes.MSG

WH_GETMESSAGE = 3
WH_CALLWNDPROC = 4

WM_INPUTLANGCHANGE = 0x0051
WM_CHAR = 0x0102
WM_IME_STARTCOMPOSITION = 0x010D
WM_IME_ENDCOMPOSITION = 0x010E
WM_IME_COMPOSITION = 0x010F
WM_IME_NOTIFY = 0x0282

# WM_IME_NOTIFY wParam values (winuser.h).
IMN_SETCONVERSIONMODE = 0x0006
IMN_SETOPENSTATUS = 0x0008

# ImmGetConversionStatus native mode flag (imm.h).
IME_CMODE_NATIVE = 0x0001

# ImmAssociateContextEx flags (winuser.h).
# IACE_DEFAULT restores the hwnd's association with the thread's default
# IME context, undoing any prior ``ImmAssociateContext(hwnd, NULL)`` that
# the host process may have applied. Required because Blender disables
# IME on its hwnds by default; without this call the IME never takes
# over keystrokes and Chinese/Japanese input cannot enter composition.
IACE_DEFAULT = 0x0010

# ImmNotifyIME actions (imm.h).
NI_CLOSECANDIDATE = 0x0011
NI_COMPOSITIONSTR = 0x0015
CPS_COMPLETE = 0x0001
CPS_CANCEL = 0x0004

# Candidate / composition window styles (imm.h).
CFS_CANDIDATEPOS = 0x0040
CFS_FORCE_POSITION = 0x0020
CFS_EXCLUDE = 0x0080
MAX_CANDIDATEFORM = 4


class CANDIDATEFORM(ctypes.Structure):
    _fields_ = [
        ("dwIndex", wintypes.DWORD),
        ("dwStyle", wintypes.DWORD),
        ("ptCurrentPos", POINT),
        ("rcArea", RECT),
    ]


class COMPOSITIONFORM(ctypes.Structure):
    _fields_ = [
        ("dwStyle", wintypes.DWORD),
        ("ptCurrentPos", POINT),
        ("rcArea", RECT),
    ]


class CWPSTRUCT(ctypes.Structure):
    _fields_ = [
        ("lParam", LPARAM),
        ("wParam", WPARAM),
        ("message", wintypes.UINT),
        ("hwnd", wintypes.HWND),
    ]


if IS_WINDOWS:
    hookproc_factory = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
    _hookproc_factory = cast(Callable[..., type[CFuncPtr]], hookproc_factory)
    _hookproc_type = _hookproc_factory(LRESULT, c_int, WPARAM, LPARAM)
else:
    _hookproc_type = cast(type[CFuncPtr], ctypes.CFUNCTYPE(c_int, c_int, c_int, c_void_p))

HOOKPROC: type[CFuncPtr] = _hookproc_type


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(
        category,
        exc,
        message,
        throttle_key="WindowsIMEPlatformApi:load_windll:fallback",
    )


def load_optional_windll(name: str, tag: str) -> ctypes.CDLL | None:
    return load_windll(
        name,
        required=False,
        tag=tag,
        domain=_DYNLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )


def get_user32() -> ctypes.CDLL | None:
    global _user32
    if not IS_WINDOWS:
        return None
    if _user32 is not None:
        return _user32
    user32 = load_optional_windll("user32", "ime.windows.user32")
    if user32 is None:
        return None

    try:
        user32.SetWindowsHookExW.argtypes = [c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = c_void_p
        user32.UnhookWindowsHookEx.argtypes = [c_void_p]
        user32.UnhookWindowsHookEx.restype = c_bool
        user32.CallNextHookEx.argtypes = [c_void_p, c_int, WPARAM, LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = c_bool
        user32.CreateCaret.argtypes = [wintypes.HWND, c_void_p, c_int, c_int]
        user32.CreateCaret.restype = c_bool
        user32.DestroyCaret.argtypes = []
        user32.DestroyCaret.restype = c_bool
        user32.SetCaretPos.argtypes = [c_int, c_int]
        user32.SetCaretPos.restype = c_bool
        user32.ClientToScreen.argtypes = [wintypes.HWND, POINTER(POINT)]
        user32.ClientToScreen.restype = c_bool
        user32.GetClientRect.argtypes = [wintypes.HWND, POINTER(RECT)]
        user32.GetClientRect.restype = c_bool
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "WindowsIMEPlatformApi",
            exc,
            "recoverable fallback path",
            throttle_key="WindowsPlatformApi:get_user32:fallback",
        )
        return None

    _user32 = user32
    return _user32


def get_kernel32() -> ctypes.CDLL | None:
    global _kernel32
    if not IS_WINDOWS:
        return None
    if _kernel32 is not None:
        return _kernel32
    kernel32 = load_optional_windll("kernel32", "ime.windows.kernel32")
    if kernel32 is None:
        return None

    try:
        kernel32.GetCurrentProcessId.argtypes = []
        kernel32.GetCurrentProcessId.restype = wintypes.DWORD
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "WindowsIMEPlatformApi",
            exc,
            "recoverable fallback path",
            throttle_key="WindowsPlatformApi:get_kernel32:fallback",
        )
        return None

    _kernel32 = kernel32
    return _kernel32


def resolve_current_process_foreground_hwnd() -> int | None:
    return _shared_resolve_current_process_foreground_hwnd(
        load_user32=get_user32,
        load_kernel32=get_kernel32,
    )


def is_current_process_window(hwnd: int) -> bool:
    return _shared_is_current_process_window(
        hwnd,
        user32=get_user32(),
        kernel32=get_kernel32(),
    )


def resolve_window_screen_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    user32 = get_user32()
    if user32 is None or hwnd <= 0:
        return None
    client_rect = RECT()
    get_client_rect = cast(Callable[[int, object], bool], user32.GetClientRect)
    client_to_screen = cast(Callable[[int, object], bool], user32.ClientToScreen)
    if not bool(get_client_rect(hwnd, byref(client_rect))):
        return None
    top_left = POINT(client_rect.left, client_rect.top)
    bottom_right = POINT(client_rect.right, client_rect.bottom)
    if not bool(client_to_screen(hwnd, byref(top_left))) or not bool(client_to_screen(hwnd, byref(bottom_right))):
        return None
    left = int(top_left.x)
    top = int(top_left.y)
    right = max(left + 1, int(bottom_right.x))
    bottom = max(top + 1, int(bottom_right.y))
    return (left, top, right, bottom)


def get_imm32() -> ctypes.CDLL | None:
    """Load imm32 and bind the IMM calls used by Windows IME integration."""
    global _imm32
    if not IS_WINDOWS:
        return None
    if _imm32 is not None:
        return _imm32
    imm32 = load_optional_windll("imm32", "ime.windows.imm32")
    if imm32 is None:
        return None

    try:
        imm32.ImmAssociateContextEx.argtypes = [wintypes.HWND, c_void_p, wintypes.DWORD]
        imm32.ImmAssociateContextEx.restype = c_bool
        imm32.ImmGetContext.argtypes = [wintypes.HWND]
        imm32.ImmGetContext.restype = c_void_p
        imm32.ImmReleaseContext.argtypes = [wintypes.HWND, c_void_p]
        imm32.ImmReleaseContext.restype = c_bool
        imm32.ImmGetOpenStatus.argtypes = [c_void_p]
        imm32.ImmGetOpenStatus.restype = c_bool
        imm32.ImmGetConversionStatus.argtypes = [c_void_p, POINTER(wintypes.DWORD), POINTER(wintypes.DWORD)]
        imm32.ImmGetConversionStatus.restype = c_bool
        imm32.ImmNotifyIME.argtypes = [c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
        imm32.ImmNotifyIME.restype = c_bool
        imm32.ImmSetCandidateWindow.argtypes = [c_void_p, POINTER(CANDIDATEFORM)]
        imm32.ImmSetCandidateWindow.restype = c_bool
        imm32.ImmSetCompositionWindow.argtypes = [c_void_p, POINTER(COMPOSITIONFORM)]
        imm32.ImmSetCompositionWindow.restype = c_bool
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "WindowsIMEPlatformApi",
            exc,
            "recoverable fallback path",
            throttle_key="WindowsPlatformApi:get_imm32:fallback",
        )
        return None

    _imm32 = imm32
    return _imm32


def is_imm32_native_composition_mode(imm32: ctypes.CDLL | None, hwnd: int) -> bool:
    """Return False when IMM32 reports the IME is closed or in alphanumeric mode."""
    if imm32 is None or hwnd <= 0:
        return True
    get_context = cast(Callable[[int], object | None] | None, getattr(imm32, "ImmGetContext", None))
    release_context = cast(Callable[[int, object], bool] | None, getattr(imm32, "ImmReleaseContext", None))
    if get_context is None or release_context is None:
        return True
    context: object | None = None
    try:
        context = get_context(hwnd)
        if context is None:
            return True
        get_open = cast(Callable[[object], bool] | None, getattr(imm32, "ImmGetOpenStatus", None))
        if get_open is not None and not bool(get_open(context)):
            return False
        get_conversion = cast(
            Callable[[object, object, object], bool] | None,
            getattr(imm32, "ImmGetConversionStatus", None),
        )
        if get_conversion is None:
            return True
        conversion = wintypes.DWORD(0)
        sentence = wintypes.DWORD(0)
        if not bool(get_conversion(context, byref(conversion), byref(sentence))):
            return True
        return bool(int(conversion.value) & IME_CMODE_NATIVE)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WindowsIMEPlatformApi",
            exc,
            "query IMM32 native composition mode failed",
            throttle_key="WindowsPlatformApi:imm_native_mode:fallback",
        )
        return True
    finally:
        if context is not None:
            try:
                release_context(hwnd, context)
            except RECOVERABLE_EXCEPTIONS as exc:
                ignore_exception(
                    "WindowsIMEPlatformApi",
                    exc,
                    "ImmReleaseContext failed after mode query",
                    throttle_key="WindowsPlatformApi:imm_native_mode:release",
                )


def should_finalize_deferred_ascii_on_message(
    imm32: ctypes.CDLL | None,
    *,
    hwnd: int,
    msg: int,
    wparam: int,
) -> bool:
    """Return True when a hook message proves deferred ASCII preedit is no longer composing."""
    if msg == WM_CHAR or msg == WM_INPUTLANGCHANGE:
        return True
    if msg == WM_IME_NOTIFY and wparam in (IMN_SETCONVERSIONMODE, IMN_SETOPENSTATUS):
        return not is_imm32_native_composition_mode(imm32, hwnd)
    return False


__all__ = [
    "CANDIDATEFORM",
    "CPS_CANCEL",
    "CPS_COMPLETE",
    "CFS_EXCLUDE",
    "CFS_CANDIDATEPOS",
    "CFS_FORCE_POSITION",
    "COMPOSITIONFORM",
    "CWPSTRUCT",
    "HOOKPROC",
    "IACE_DEFAULT",
    "IME_CMODE_NATIVE",
    "IMN_SETCONVERSIONMODE",
    "IMN_SETOPENSTATUS",
    "IS_WINDOWS",
    "LPARAM",
    "LRESULT",
    "MAX_CANDIDATEFORM",
    "MSG",
    "NI_CLOSECANDIDATE",
    "NI_COMPOSITIONSTR",
    "POINT",
    "RECT",
    "WH_CALLWNDPROC",
    "WH_GETMESSAGE",
    "WM_CHAR",
    "WM_IME_COMPOSITION",
    "WM_IME_ENDCOMPOSITION",
    "WM_IME_NOTIFY",
    "WM_IME_STARTCOMPOSITION",
    "WM_INPUTLANGCHANGE",
    "WPARAM",
    "get_imm32",
    "get_kernel32",
    "get_user32",
    "is_current_process_window",
    "is_imm32_native_composition_mode",
    "load_optional_windll",
    "resolve_current_process_foreground_hwnd",
    "resolve_window_screen_rect",
    "should_finalize_deferred_ascii_on_message",
]
