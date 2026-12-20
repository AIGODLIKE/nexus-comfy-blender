"""Windows IME message hook runtime."""

from __future__ import annotations

import ctypes
import time
from _ctypes import CFuncPtr
from collections import deque
from collections.abc import Callable
from ctypes import byref, c_void_p, wintypes
from typing import cast

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, report_exception
from .handle_values import handle_pointer, positive_handle_value
from .platform_api import CWPSTRUCT, HOOKPROC, MSG, WH_CALLWNDPROC, WH_GETMESSAGE, get_kernel32, get_user32

HOOK_RETRY_COUNT = 3
HOOK_RETRY_DELAY = 0.05

CROSS_CHANNEL_DEDUP_WINDOW_MS = 24.0
DEDUP_ENTRY_TTL_MS = 200.0

MessageCallback = Callable[[int, int, int, int], None]
MessageKey = tuple[int, int, int, int]
TargetIdentity = tuple[int | None, int, int]


def _extract_msg_hwnd(msg: MSG) -> int:
    # ctypes.wintypes.MSG field names vary between hWnd and hwnd.
    return positive_handle_value(getattr(msg, "hWnd", getattr(msg, "hwnd", None))) or 0


class HookRuntime:
    def __init__(self) -> None:
        self._hwnd: int | None = None
        self._thread_id = 0
        self._owner_pid = 0
        self._installed_thread_id = 0
        self._on_message: MessageCallback | None = None

        self._getmsg_hook: c_void_p | None = None
        self._callwnd_hook: c_void_p | None = None
        self._getmsg_proc: CFuncPtr | None = None
        self._callwnd_proc: CFuncPtr | None = None

        self._callwnd_unmatched: deque[tuple[MessageKey, float]] = deque()

    @property
    def hwnd(self) -> int | None:
        return self._hwnd

    def install(self, *, hwnd: int, on_message: MessageCallback) -> bool:
        self._on_message = on_message
        if not self.set_target_window(hwnd):
            return False
        return self.ensure_hooks_for_target()

    def set_target_window(self, hwnd: int) -> bool:
        user32 = get_user32()
        if user32 is None or hwnd <= 0:
            self._clear_target_state()
            self._clear_message_dedup_state()
            return False
        pid = wintypes.DWORD()
        get_window_thread_process_id = cast(Callable[[int, object], int], user32.GetWindowThreadProcessId)
        thread_id = get_window_thread_process_id(hwnd, byref(pid))
        if thread_id <= 0:
            self._clear_target_state()
            self._clear_message_dedup_state()
            return False
        self._set_target_state(hwnd=hwnd, thread_id=thread_id, owner_pid=int(pid.value))
        return True

    def is_target_valid(self) -> bool:
        user32 = get_user32()
        kernel32 = get_kernel32()
        hwnd = self._hwnd
        if user32 is None or kernel32 is None or hwnd is None or self._thread_id <= 0:
            return False

        is_window = cast(Callable[[int], bool], user32.IsWindow)
        if not bool(is_window(hwnd)):
            return False

        pid = wintypes.DWORD()
        get_window_thread_process_id = cast(Callable[[int, object], int], user32.GetWindowThreadProcessId)
        thread_id = int(get_window_thread_process_id(hwnd, byref(pid)))
        if thread_id <= 0 or thread_id != self._thread_id:
            return False

        get_current_process_id = cast(Callable[[], int], kernel32.GetCurrentProcessId)
        current_pid = int(get_current_process_id())
        return current_pid == self._owner_pid and int(pid.value) == self._owner_pid

    def ensure_hooks_for_target(self) -> bool:
        user32 = get_user32()
        kernel32 = get_kernel32()
        if user32 is None or kernel32 is None or self._on_message is None:
            return False
        if self._hwnd is None or self._thread_id <= 0:
            return False

        get_current_process_id = cast(Callable[[], int], kernel32.GetCurrentProcessId)
        if int(get_current_process_id()) != self._owner_pid:
            self._clear_target_state()
            self._clear_message_dedup_state()
            return False

        if self._hooks_ready and self._installed_thread_id == self._thread_id:
            return True
        return self._install_hooks(user32)

    def uninstall(self) -> None:
        user32 = get_user32()
        if user32 is not None:
            self._unhook_all(user32)

        self._on_message = None
        self._getmsg_proc = None
        self._callwnd_proc = None
        self._hwnd = None
        self._thread_id = 0
        self._owner_pid = 0
        self._installed_thread_id = 0
        self._clear_message_dedup_state()

    @property
    def _hooks_ready(self) -> bool:
        return bool(self._getmsg_hook and self._callwnd_hook and self._getmsg_proc and self._callwnd_proc)

    def _install_hooks(self, user32: ctypes.CDLL) -> bool:
        if self._thread_id <= 0:
            return False

        if self._getmsg_proc is None:
            self._getmsg_proc = HOOKPROC(self._make_getmsg_proc(user32))
        if self._callwnd_proc is None:
            self._callwnd_proc = HOOKPROC(self._make_callwnd_proc(user32))

        set_windows_hook = cast(
            Callable[[int, CFuncPtr, c_void_p | None, int], object | int | None], user32.SetWindowsHookExW
        )
        for attempt in range(HOOK_RETRY_COUNT):
            self._unhook_all(user32)
            getmsg_hook = handle_pointer(set_windows_hook(WH_GETMESSAGE, self._getmsg_proc, None, self._thread_id))
            callwnd_hook = handle_pointer(set_windows_hook(WH_CALLWNDPROC, self._callwnd_proc, None, self._thread_id))
            if getmsg_hook is not None and callwnd_hook is not None:
                self._getmsg_hook = getmsg_hook
                self._callwnd_hook = callwnd_hook
                self._installed_thread_id = self._thread_id
                return True

            self._rollback_partial_hook(user32, getmsg_hook, "getmsg")
            self._rollback_partial_hook(user32, callwnd_hook, "callwnd")
            if attempt < HOOK_RETRY_COUNT - 1:
                time.sleep(HOOK_RETRY_DELAY)

        return False

    def _rollback_partial_hook(self, user32: ctypes.CDLL, hook: c_void_p | None, channel: str) -> None:
        if hook is None:
            return
        unhook = cast(Callable[[c_void_p], bool], user32.UnhookWindowsHookEx)
        try:
            unhook(hook)
        except RECOVERABLE_EXCEPTIONS as exc:
            report_exception(
                "IMEWindows",
                exc,
                f"rollback failed while installing {channel} hook",
                severity="ignorable",
                capture_stack=False,
                throttle_key=f"IMEWindows:hook:rollback:{channel}",
            )

    def _make_getmsg_proc(self, user32: ctypes.CDLL) -> Callable[[int, int, int], int]:
        call_next = cast(Callable[[c_void_p | None, int, int, int], int], user32.CallNextHookEx)

        def _hook_proc(code: int, wparam: int, lparam: int) -> int:
            if code >= 0 and lparam:
                try:
                    msg = MSG.from_address(lparam)
                    self._dispatch_message(
                        source="getmsg",
                        hwnd=_extract_msg_hwnd(msg),
                        msg=int(msg.message),
                        wparam=int(msg.wParam),
                        lparam=int(msg.lParam),
                    )
                except RECOVERABLE_EXCEPTIONS as exc:
                    report_exception(
                        "IMEWindows",
                        exc,
                        "getmsg hook processing failed",
                        severity="ignorable",
                        capture_stack=False,
                        throttle_key="IMEWindows:hook:getmsg",
                    )
            return int(call_next(self._getmsg_hook, code, wparam, lparam))

        return _hook_proc

    def _make_callwnd_proc(self, user32: ctypes.CDLL) -> Callable[[int, int, int], int]:
        call_next = cast(Callable[[c_void_p | None, int, int, int], int], user32.CallNextHookEx)

        def _hook_proc(code: int, wparam: int, lparam: int) -> int:
            if code >= 0 and lparam:
                try:
                    cwp = CWPSTRUCT.from_address(lparam)
                    self._dispatch_message(
                        source="callwnd",
                        hwnd=positive_handle_value(cwp.hwnd) or 0,
                        msg=int(cwp.message),
                        wparam=int(cwp.wParam),
                        lparam=int(cwp.lParam),
                    )
                except RECOVERABLE_EXCEPTIONS as exc:
                    report_exception(
                        "IMEWindows",
                        exc,
                        "callwnd hook processing failed",
                        severity="ignorable",
                        capture_stack=False,
                        throttle_key="IMEWindows:hook:callwnd",
                    )
            return int(call_next(self._callwnd_hook, code, wparam, lparam))

        return _hook_proc

    def _dispatch_message(self, *, source: str, hwnd: int, msg: int, wparam: int, lparam: int) -> None:
        if hwnd != self._hwnd:
            return
        key: MessageKey = (hwnd, msg, wparam, lparam)
        now_mono = time.monotonic()
        self._evict_expired(now_mono)

        if source == "callwnd":
            self._callwnd_unmatched.append((key, now_mono))
            self._deliver_message(hwnd=hwnd, msg=msg, wparam=wparam, lparam=lparam)
            return

        if self._consume_cross_channel_match(key=key, now_mono=now_mono) is not None:
            return

        self._deliver_message(hwnd=hwnd, msg=msg, wparam=wparam, lparam=lparam)

    def _deliver_message(self, *, hwnd: int, msg: int, wparam: int, lparam: int) -> None:
        callback = self._on_message
        if callback is None:
            return
        callback(hwnd, msg, wparam, lparam)

    def _consume_cross_channel_match(self, *, key: MessageKey, now_mono: float) -> float | None:
        for index, (candidate_key, ts_mono) in enumerate(self._callwnd_unmatched):
            if candidate_key != key:
                continue
            delta_ms = (now_mono - ts_mono) * 1000.0
            if delta_ms >= CROSS_CHANNEL_DEDUP_WINDOW_MS:
                continue
            del self._callwnd_unmatched[index]
            return delta_ms
        return None

    def _evict_expired(self, now_mono: float) -> None:
        ttl_s = DEDUP_ENTRY_TTL_MS / 1000.0
        while self._callwnd_unmatched:
            _, ts_mono = self._callwnd_unmatched[0]
            if now_mono - ts_mono < ttl_s:
                break
            self._callwnd_unmatched.popleft()

    def _clear_target_state(self) -> None:
        self._hwnd = None
        self._thread_id = 0
        self._owner_pid = 0

    def _target_identity(self) -> TargetIdentity:
        return (self._hwnd, self._thread_id, self._owner_pid)

    def _set_target_state(self, *, hwnd: int, thread_id: int, owner_pid: int) -> None:
        previous_identity = self._target_identity()
        next_identity = (hwnd, thread_id, owner_pid)
        if previous_identity != next_identity:
            self._clear_message_dedup_state()
        self._hwnd = hwnd
        self._thread_id = thread_id
        self._owner_pid = owner_pid

    def _clear_message_dedup_state(self) -> None:
        self._callwnd_unmatched.clear()

    def _unhook_all(self, user32: ctypes.CDLL) -> None:
        getmsg_hook = self._getmsg_hook
        callwnd_hook = self._callwnd_hook
        self._getmsg_hook = None
        self._callwnd_hook = None
        self._installed_thread_id = 0
        self._clear_message_dedup_state()

        unhook = cast(Callable[[c_void_p], bool], user32.UnhookWindowsHookEx)
        self._unhook_one(unhook, getmsg_hook, "getmsg")
        self._unhook_one(unhook, callwnd_hook, "callwnd")

    def _unhook_one(self, unhook: Callable[[c_void_p], bool], hook: c_void_p | None, channel: str) -> None:
        if hook is None:
            return
        try:
            unhook(hook)
        except RECOVERABLE_EXCEPTIONS as exc:
            report_exception(
                "IMEWindows",
                exc,
                f"unhook {channel} failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key=f"IMEWindows:hook:uninstall:{channel}",
            )


__all__ = [
    "CROSS_CHANNEL_DEDUP_WINDOW_MS",
    "DEDUP_ENTRY_TTL_MS",
    "HOOK_RETRY_COUNT",
    "HOOK_RETRY_DELAY",
    "HookRuntime",
    "MessageCallback",
]
