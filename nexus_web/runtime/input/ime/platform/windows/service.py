"""Windows platform IME service."""

from __future__ import annotations

import atexit
import ctypes
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import byref, c_void_p
from dataclasses import dataclass
from typing import Literal, cast

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception, report_exception
from ......sharing.owner_state import get_or_create_owned_state, get_owned_state
from ....windows_native_window import (
    forget_windows_native_window,
    resolve_windows_native_window,
)
from .._type_aliases import AreaKey, HostHandle
from ..protocols import (
    CompositionCallback,
    CursorPosCallback,
    IMEBindContext,
    IMECompositionRect,
    IMETextDocumentPort,
    ResultCallback,
    as_text_document_port,
)
from .hook_runtime import HookRuntime
from .platform_api import (
    CANDIDATEFORM,
    CFS_CANDIDATEPOS,
    CFS_EXCLUDE,
    CFS_FORCE_POSITION,
    COMPOSITIONFORM,
    CPS_CANCEL,
    CPS_COMPLETE,
    IACE_DEFAULT,
    IS_WINDOWS,
    MAX_CANDIDATEFORM,
    NI_CLOSECANDIDATE,
    NI_COMPOSITIONSTR,
    POINT,
    RECT,
    WM_IME_COMPOSITION,
    WM_IME_ENDCOMPOSITION,
    WM_IME_STARTCOMPOSITION,
    get_imm32,
    get_kernel32,
    get_user32,
    is_current_process_window,
    resolve_current_process_foreground_hwnd,
    resolve_window_screen_rect,
    should_finalize_deferred_ascii_on_message,
)
from .positioning import (
    WindowsIMEClientRect,
    WindowsIMEGeometrySnapshot,
    get_candidate_position_offset,
    resolve_geometry_snapshot,
    resolve_screen_rect,
)
from .service_state import EnterKeyOwnership, SpaceKeyOwnership, WindowsBindingState
from .tsf_bridge import TSFLayoutBridge

_SERVICE_NAMESPACE = "nexus_web.runtime.input.ime.platform.windows.service"
_CompositionReleaseDisposition = Literal["cancel", "complete"]


@dataclass(frozen=True, slots=True)
class _IMM32InputContext:
    imm32: ctypes.CDLL
    context: object


def prepare_bind_context(*, area_key: AreaKey) -> None:
    if not IS_WINDOWS:
        return
    window_ptr = area_key[0]
    if window_ptr <= 0:
        return
    hwnd = resolve_windows_native_window(
        window_pointer=window_ptr,
        validate=is_current_process_window,
    )
    if hwnd is None or resolve_current_process_foreground_hwnd() != hwnd:
        forget_windows_native_window(window_pointer=window_ptr)


def clear_window_bind_context(*, window_ptr: int) -> None:
    if not IS_WINDOWS or window_ptr <= 0:
        return
    forget_windows_native_window(window_pointer=window_ptr)


class WindowsIMEService:
    _initialized: bool

    def __new__(cls) -> WindowsIMEService:
        instance = get_or_create_owned_state(
            namespace=_SERVICE_NAMESPACE,
            name="instance",
            state_kind="runtime.ime.windows.service",
            state_abi=1,
            factory=lambda: object.__new__(cls),
        )
        service = cast(WindowsIMEService, instance)
        if not hasattr(service, "_initialized"):
            service._initialized = False
        return service

    def __init__(self) -> None:
        self._init()

    def _init(self) -> None:
        if self._initialized:
            return
        self._binding = WindowsBindingState()
        self._hook = HookRuntime()
        self._space_keys = SpaceKeyOwnership()
        self._enter_keys = EnterKeyOwnership()
        self._tsf_runtime = TSFLayoutBridge(on_key_trace=self._observe_key_trace)
        self._imm32 = get_imm32()
        self._active = False
        self._binding_context: IMEBindContext | None = None
        self._imm32_composing = False
        self._system_caret_hwnd: int | None = None
        self._system_caret_size: tuple[int, int] | None = None
        self._system_caret_active = False
        self._state_lock = threading.RLock()
        self._atexit_registered = False
        self._initialized = True
        self._register_atexit()

    def _register_atexit(self) -> None:
        if self._atexit_registered:
            return
        try:
            atexit.register(self.shutdown)
            self._atexit_registered = True
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "IMEWindows",
                exc,
                "atexit.register failed",
                throttle_key="IMEWindows:register_atexit:fallback",
            )

    def bind(
        self,
        widget: HostHandle,
        on_result: ResultCallback,
        on_composition: CompositionCallback | None = None,
        on_cursor_pos: CursorPosCallback | None = None,
        *,
        bind_context: IMEBindContext,
    ) -> bool:
        if not IS_WINDOWS:
            return False
        self._init()
        del on_result, on_composition, on_cursor_pos
        hwnd = self._resolve_bind_context_hwnd(bind_context)
        if hwnd is None:
            return False
        with self._state_lock:
            bound_widget = self._binding.get_widget()
            if bound_widget is not None and (bound_widget is not widget or self.resolve_target_hwnd() != hwnd):
                self._force_unbind_locked()
            is_update = self._binding.bind(widget)
            self._binding_context = bind_context
            if not is_update:
                self._imm32_composing = False
                self._invalidate_position_cache()
                self._destroy_system_caret()
            if not self._hook.install(hwnd=hwnd, on_message=self._on_hook_message):
                self._force_unbind_locked()
                return False
            self._active = True
            self.apply_default_ime_context(hwnd)
            self._prime_tsf_focus_locked(hwnd=hwnd)
            return True

    def unbind(self, widget: HostHandle) -> None:
        if not IS_WINDOWS:
            return
        with self._state_lock:
            if not self._binding.is_owner(widget):
                return
            self._force_unbind_locked()

    def shutdown(self) -> None:
        if not self._initialized:
            return
        try:
            with self._state_lock:
                self._force_unbind_locked()
        except RECOVERABLE_EXCEPTIONS as exc:
            report_exception(
                "IMEWindows",
                exc,
                "shutdown failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key="IMEWindows:shutdown:fallback",
            )
            raise
        if self._tsf_runtime.has_pending_teardown:
            # The COM sink must survive until the owning thread can unsubscribe.
            # Keep this initialized service (and its exit hook) available to retry.
            return
        if self._atexit_registered:
            atexit.unregister(self.shutdown)
            self._atexit_registered = False
        self._initialized = False

    def set_composition_rect(
        self,
        rect: IMECompositionRect,
        *,
        owner: HostHandle,
    ) -> bool:
        if not IS_WINDOWS:
            return False
        with self._state_lock:
            if not self._binding.is_owner(owner):
                return False
            return self._apply_composition_rect_locked(rect)

    @property
    def is_composing(self) -> bool:
        return self._active and (self._tsf_runtime.is_composing or self._imm32_composing)

    def should_block_raw_text_input(self) -> bool:
        return self._active and (self.is_composing or self._tsf_runtime.has_transient_ascii_preedit)

    def _observe_key_trace(self, virtual_key: int, pressed: bool, flags: int) -> None:
        if not self._active or self._binding.get_widget() is None:
            return
        if resolve_current_process_foreground_hwnd() != self.resolve_target_hwnd():
            return
        repeat = bool(flags & (1 << 30))
        owned = self.should_block_raw_text_input()
        if virtual_key == 0x20:
            self._space_keys.observe(pressed=pressed, repeat=repeat, owned=owned)
        elif virtual_key == 0x0D:
            self._enter_keys.observe(pressed=pressed, repeat=repeat, owned=owned, numpad=bool(flags & (1 << 24)))

    def consume_space_key(self, *, owner: HostHandle, pressed: bool) -> bool | None:
        if not self._active or not self._binding.is_owner(owner):
            return None
        return self._space_keys.consume(pressed=pressed)

    def consume_enter_key(self, *, owner: HostHandle, pressed: bool, numpad: bool = False) -> bool | None:
        if not self._active or not self._binding.is_owner(owner):
            return None
        return self._enter_keys.consume(pressed=pressed, numpad=numpad)

    def resolve_target_hwnd(self) -> int | None:
        hook_hwnd = self._hook.hwnd
        if hook_hwnd is not None:
            return hook_hwnd
        context = self._binding_context
        if context is not None:
            return self._resolve_bind_context_hwnd(context)
        return None

    def apply_default_ime_context(
        self,
        hwnd: int,
        *,
        flags: int = IACE_DEFAULT,
        throttle_key: str = "IMEWindows:context:default",
    ) -> bool:
        if self._imm32 is None or hwnd <= 0:
            return False
        associate_context_ex = cast(Callable[[int, c_void_p | None, int], bool], self._imm32.ImmAssociateContextEx)
        try:
            return bool(associate_context_ex(hwnd, None, flags))
        except RECOVERABLE_EXCEPTIONS as exc:
            report_exception(
                "IMEWindows",
                exc,
                "ImmAssociateContextEx failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key=throttle_key,
            )
            return False

    def _force_unbind_locked(
        self,
        *,
        release_disposition: _CompositionReleaseDisposition = "cancel",
    ) -> None:
        binding_context = self._binding_context
        self._space_keys.clear()
        self._enter_keys.clear()
        self._release_platform_ime_composition(disposition=release_disposition)
        self._hook.uninstall()
        self._tsf_runtime.shutdown()
        self._destroy_system_caret()
        self._binding.clear()
        self._binding_context = None
        self._active = False
        self._imm32_composing = False
        self._invalidate_position_cache()
        if binding_context is not None:
            clear_window_bind_context(window_ptr=binding_context.area_key[0])

    def _resolve_bind_context_hwnd(self, bind_context: IMEBindContext) -> int | None:
        window_ptr = bind_context.area_key[0]
        if window_ptr <= 0:
            return None
        return resolve_windows_native_window(
            window_pointer=window_ptr,
            validate=is_current_process_window,
        )

    def _on_hook_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> None:
        del lparam
        if msg == WM_IME_STARTCOMPOSITION or msg == WM_IME_COMPOSITION:
            self._imm32_composing = True
            return
        if msg == WM_IME_ENDCOMPOSITION:
            self._imm32_composing = False
            return
        if (
            self._active
            and self._tsf_runtime.is_transient_ascii_deferred
            and should_finalize_deferred_ascii_on_message(self._imm32, hwnd=hwnd, msg=msg, wparam=wparam)
        ):
            self._tsf_runtime.finalize_transient_ascii_preedit()

    def _apply_composition_rect_locked(self, rect: IMECompositionRect) -> bool:
        if not self._active:
            self._invalidate_position_cache()
            self._destroy_system_caret()
            return False
        if not self._hook.is_target_valid():
            self._invalidate_position_cache()
            self._destroy_system_caret()
            return False

        hwnd = self.resolve_target_hwnd()
        if hwnd is None:
            self._invalidate_position_cache()
            self._destroy_system_caret()
            return False

        geometry = resolve_geometry_snapshot(rect, hwnd=hwnd)
        if geometry is None:
            self._invalidate_position_cache()
            self._destroy_system_caret()
            return False

        widget = self._binding.get_widget()
        document_port = as_text_document_port(widget)
        range_rect_provider: Callable[[int, int], tuple[int, int, int, int] | None] | None = None
        if document_port is not None:
            range_rect_provider = self._make_range_rect_provider(document=document_port, hwnd=hwnd)

        screen_rect = geometry.screen_rect
        text_screen_rect = (screen_rect.left, screen_rect.top, screen_rect.right, screen_rect.bottom)
        surface_screen_rect = geometry.surface_screen_rect
        view_screen_rect = (
            None
            if surface_screen_rect is None
            else (
                surface_screen_rect.left,
                surface_screen_rect.top,
                surface_screen_rect.right,
                surface_screen_rect.bottom,
            )
        )
        if view_screen_rect is None:
            view_screen_rect = resolve_window_screen_rect(hwnd)
        tsf_status = self._tsf_runtime.update_layout(
            hwnd=hwnd,
            view_screen_rect=view_screen_rect,
            text_screen_rect=text_screen_rect,
            document=document_port,
            range_rect_provider=range_rect_provider,
        )
        self._sync_imm32_candidate_window(hwnd=hwnd, geometry=geometry)
        self._sync_system_caret(hwnd=hwnd, client_rect=geometry.client_rect)
        if tsf_status.is_layout_cached:
            return True
        if not tsf_status.is_ok:
            self._invalidate_position_cache()
        return tsf_status.is_ok

    def _make_range_rect_provider(
        self,
        *,
        document: IMETextDocumentPort,
        hwnd: int,
    ) -> Callable[[int, int], tuple[int, int, int, int] | None]:
        def provide_range_rect(start: int, end: int) -> tuple[int, int, int, int] | None:
            local_rect = document.ime_get_range_rect(start=start, end=end)
            if local_rect is None:
                return None
            screen_rect = resolve_screen_rect(local_rect, hwnd=hwnd)
            if screen_rect is None:
                return None
            return (screen_rect.left, screen_rect.top, screen_rect.right, screen_rect.bottom)

        return provide_range_rect

    def _prime_tsf_focus_locked(self, *, hwnd: int) -> None:
        screen_rect = resolve_window_screen_rect(hwnd)
        if screen_rect is None:
            return
        widget = self._binding.get_widget()
        document_port = as_text_document_port(widget)
        range_rect_provider: Callable[[int, int], tuple[int, int, int, int] | None] | None = None
        if document_port is not None:
            range_rect_provider = self._make_range_rect_provider(document=document_port, hwnd=hwnd)
        tsf_status = self._tsf_runtime.update_layout(
            hwnd=hwnd,
            view_screen_rect=screen_rect,
            text_screen_rect=None,
            document=document_port,
            range_rect_provider=range_rect_provider,
        )
        if not tsf_status.is_ok:
            self._invalidate_position_cache()

    def _sync_imm32_candidate_window(self, *, hwnd: int, geometry: WindowsIMEGeometrySnapshot) -> None:
        try:
            with self._imm32_input_context(
                hwnd=hwnd,
                release_throttle_key="IMEWindows:imm_candidate:release",
            ) as input_context:
                if input_context is None:
                    return
                self._sync_imm32_candidate_forms(
                    imm32=input_context.imm32,
                    context=input_context.context,
                    geometry=geometry,
                )
                self._sync_imm32_composition_form(
                    imm32=input_context.imm32,
                    context=input_context.context,
                    geometry=geometry,
                )
        except RECOVERABLE_EXCEPTIONS as exc:
            report_exception(
                "IMEWindows",
                exc,
                "IMM32 candidate position failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key="IMEWindows:imm_candidate:fallback",
            )

    def _sync_imm32_candidate_forms(
        self,
        *,
        imm32: ctypes.CDLL,
        context: object,
        geometry: WindowsIMEGeometrySnapshot,
    ) -> None:
        set_candidate_window = cast(Callable[[object, object], bool], imm32.ImmSetCandidateWindow)
        candidate_pos = CANDIDATEFORM()
        candidate_pos.dwIndex = 0
        candidate_pos.dwStyle = CFS_CANDIDATEPOS
        candidate_pos.ptCurrentPos = self._make_imm32_current_pos(geometry.client_rect)
        candidate_pos.rcArea = self._make_imm32_exclusion_rect(geometry.client_rect)
        set_candidate_window(context, byref(candidate_pos))
        for index in range(MAX_CANDIDATEFORM):
            form = CANDIDATEFORM()
            form.dwIndex = index
            form.dwStyle = CFS_EXCLUDE
            form.ptCurrentPos = self._make_imm32_current_pos(geometry.client_rect)
            form.rcArea = self._make_imm32_exclusion_rect(geometry.client_rect)
            set_candidate_window(context, byref(form))

    def _sync_imm32_composition_form(
        self,
        *,
        imm32: ctypes.CDLL,
        context: object,
        geometry: WindowsIMEGeometrySnapshot,
    ) -> None:
        set_composition_window = cast(Callable[[object, object], bool], imm32.ImmSetCompositionWindow)
        form = COMPOSITIONFORM()
        form.dwStyle = CFS_FORCE_POSITION
        form.ptCurrentPos = self._make_imm32_current_pos(geometry.client_rect)
        form.rcArea = self._make_imm32_exclusion_rect(geometry.client_rect)
        set_composition_window(context, byref(form))

    @staticmethod
    def _make_imm32_current_pos(client_rect: WindowsIMEClientRect) -> POINT:
        offset_x, offset_y = get_candidate_position_offset()
        return POINT(client_rect.anchor_x + offset_x, client_rect.anchor_y + offset_y)

    @staticmethod
    def _make_imm32_exclusion_rect(client_rect: WindowsIMEClientRect) -> RECT:
        return RECT(client_rect.left, client_rect.top, client_rect.right, client_rect.bottom)

    def _sync_system_caret(self, *, hwnd: int, client_rect: WindowsIMEClientRect) -> None:
        user32 = get_user32()
        kernel32 = get_kernel32()
        if user32 is None or kernel32 is None:
            return

        get_current_thread_id = cast(Callable[[], int], kernel32.GetCurrentThreadId)
        get_window_thread_process_id = cast(Callable[[int, object | None], int], user32.GetWindowThreadProcessId)
        target_thread_id = int(get_window_thread_process_id(hwnd, None))
        current_thread_id = int(get_current_thread_id())
        if target_thread_id <= 0 or current_thread_id != target_thread_id:
            return

        width = max(1, client_rect.anchor_right - client_rect.anchor_x)
        height = max(1, client_rect.anchor_bottom - client_rect.anchor_y)
        offset_x, offset_y = get_candidate_position_offset()
        caret_pos = (client_rect.anchor_x + offset_x, client_rect.anchor_y + offset_y)
        caret_size = (width, height)
        recreate = (
            not self._system_caret_active or self._system_caret_hwnd != hwnd or self._system_caret_size != caret_size
        )

        if recreate:
            if self._system_caret_active:
                self._destroy_system_caret()
            create_caret = cast(Callable[[int, c_void_p | None, int, int], bool], user32.CreateCaret)
            if not bool(create_caret(hwnd, None, width, height)):
                self._reset_system_caret_state()
                return
            self._system_caret_active = True
            self._system_caret_hwnd = hwnd
            self._system_caret_size = caret_size

        set_caret_pos = cast(Callable[[int, int], bool], user32.SetCaretPos)
        set_caret_pos(*caret_pos)

    def _destroy_system_caret(self) -> None:
        if not self._system_caret_active:
            self._reset_system_caret_state()
            return
        user32 = get_user32()
        if user32 is not None:
            destroy_caret = cast(Callable[[], bool], user32.DestroyCaret)
            destroy_caret()
        self._reset_system_caret_state()

    def _reset_system_caret_state(self) -> None:
        self._system_caret_active = False
        self._system_caret_hwnd = None
        self._system_caret_size = None

    def _release_platform_ime_composition(self, *, disposition: _CompositionReleaseDisposition) -> None:
        hwnd = self.resolve_target_hwnd()
        if hwnd is None:
            return

        try:
            with self._imm32_input_context(
                hwnd=hwnd,
                release_throttle_key="IMEWindows:composition_release:release",
            ) as input_context:
                if input_context is None:
                    return
                imm_notify = cast(Callable[[object, int, int, int], bool], input_context.imm32.ImmNotifyIME)
                context = input_context.context
                if disposition == "complete" and not imm_notify(context, NI_COMPOSITIONSTR, CPS_COMPLETE, 0):
                    imm_notify(context, NI_COMPOSITIONSTR, CPS_CANCEL, 0)
                elif disposition == "cancel":
                    imm_notify(context, NI_COMPOSITIONSTR, CPS_CANCEL, 0)
                imm_notify(context, NI_CLOSECANDIDATE, 0, 0)
        except RECOVERABLE_EXCEPTIONS as exc:
            report_exception(
                "IMEWindows",
                exc,
                "platform IME composition release failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key="IMEWindows:composition_release:fallback",
            )

    @contextmanager
    def _imm32_input_context(
        self,
        *,
        hwnd: int,
        release_throttle_key: str,
    ) -> Iterator[_IMM32InputContext | None]:
        imm32 = self._imm32
        if imm32 is None or hwnd <= 0:
            yield None
            return
        context: object | None = None
        imm_get_context = cast(Callable[[int], object | None], imm32.ImmGetContext)
        imm_release_context = cast(Callable[[int, object], bool], imm32.ImmReleaseContext)
        try:
            context = imm_get_context(hwnd)
            if context is None:
                yield None
            else:
                yield _IMM32InputContext(imm32=imm32, context=context)
        finally:
            if context is not None:
                try:
                    imm_release_context(hwnd, context)
                except RECOVERABLE_EXCEPTIONS as exc:
                    report_exception(
                        "IMEWindows",
                        exc,
                        "ImmReleaseContext failed",
                        severity="ignorable",
                        capture_stack=False,
                        throttle_key=release_throttle_key,
                    )

    def _invalidate_position_cache(self) -> None:
        self._tsf_runtime.invalidate_layout_cache()


def shutdown_existing_windows_ime_service() -> None:
    """Stop the current owner generation without creating a service."""

    instance = get_owned_state(
        namespace=_SERVICE_NAMESPACE,
        name="instance",
        state_kind="runtime.ime.windows.service",
        state_abi=1,
    )
    if instance is None:
        return
    if not isinstance(instance, WindowsIMEService):
        raise RuntimeError("Nexus Web Windows IME service state is invalid.")
    instance.shutdown()


__all__ = [
    "WindowsIMEService",
    "clear_window_bind_context",
    "prepare_bind_context",
    "shutdown_existing_windows_ime_service",
]
