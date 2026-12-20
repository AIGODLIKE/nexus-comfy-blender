"""macOS IME support - NSTextInputClient protocol injection."""

from __future__ import annotations

from .._type_aliases import AreaKey, HostHandle
from ..common.callback_ports import CallbackPorts
from ..protocols import (
    CompositionCallback,
    CursorPosCallback,
    IMEBindContext,
    IMECompositionRect,
    ResultCallback,
)
from .native_window_registry import clear_native_view, observe_current_native_window, resolve_native_view
from .platform_api import IS_MACOS
from .positioning import blender_to_screen
from .session_state import DEFAULT_CANDIDATE_MIN_WIDTH, MacOSIMESessionState, get_active_session
from .text_input_client import CompositionPhase, get_composition_phase
from .text_input_client import set_composition_rect as set_native_composition_rect
from .view_patcher import install as vp_install
from .view_patcher import uninstall as vp_uninstall

# Candidate-window placement calibration, in screen pixels (Cocoa coords: +X right, +Y up).
MACOS_IME_X_EXTRA = 0
MACOS_IME_Y_EXTRA = -10


def prepare_bind_context(*, area_key: AreaKey) -> None:
    if not IS_MACOS:
        return
    observe_current_native_window(blender_window_ptr=area_key[0])


def clear_window_bind_context(*, window_ptr: int) -> None:
    if not IS_MACOS:
        return
    clear_native_view(window_ptr)


_macos_platform_ime_instance: MacOSPlatformIME | None = None


def _read_macos_platform_ime() -> MacOSPlatformIME | None:
    return _macos_platform_ime_instance


class MacOSPlatformIME:
    _initialized: bool

    def __new__(cls) -> MacOSPlatformIME:
        global _macos_platform_ime_instance
        existing = _read_macos_platform_ime()
        if existing is not None:
            return existing
        instance = super().__new__(cls)
        instance._initialized = False
        _macos_platform_ime_instance = instance
        return instance

    def __init__(self) -> None:
        self._init()

    def _init(self) -> None:
        if self._initialized:
            return
        self._initialized = True

    def bind(
        self,
        widget: HostHandle,
        on_result: ResultCallback,
        on_composition: CompositionCallback | None = None,
        on_cursor_pos: CursorPosCallback | None = None,
        *,
        bind_context: IMEBindContext,
    ) -> bool:
        if not IS_MACOS:
            return False
        snapshot = resolve_native_view(bind_context.area_key[0])
        if snapshot is None:
            return False
        session = MacOSIMESessionState.create(
            widget=widget,
            callbacks=CallbackPorts(
                on_result=on_result,
                on_composition=on_composition,
                on_cursor_pos=on_cursor_pos,
                tag="IMEMacOS",
            ),
            blender_window_ptr=snapshot.blender_window_ptr,
            ns_window_ptr=snapshot.ns_window_ptr,
            view_ptr=snapshot.target_view_ptr,
        )
        return vp_install(session)

    def unbind(self, widget: HostHandle) -> None:
        if not IS_MACOS:
            return
        session = get_active_session()
        if session is None or not session.is_owner(widget):
            return
        vp_uninstall(session)

    def shutdown(self) -> None:
        if not self._initialized:
            return
        vp_uninstall()
        self._initialized = False

    def set_composition_rect(
        self,
        rect: IMECompositionRect,
        *,
        owner: HostHandle,
    ) -> bool:
        if not IS_MACOS:
            return False
        session = get_active_session()
        if session is None or not session.is_owner(owner):
            return False
        screen_bottom = blender_to_screen(
            rect.region_x,
            rect.region_y,
            rect.x,
            rect.y,
            ns_window_ptr=session.ns_window_ptr,
        )
        screen_top = blender_to_screen(
            rect.region_x,
            rect.region_y,
            rect.x,
            rect.y + rect.height,
            ns_window_ptr=session.ns_window_ptr,
        )
        if screen_bottom is None or screen_top is None:
            return False
        screen_x, screen_y_bottom = screen_bottom
        _, screen_y_top = screen_top
        screen_height = max(1.0, float(abs(screen_y_top - screen_y_bottom)))
        set_native_composition_rect(
            float(screen_x + MACOS_IME_X_EXTRA),
            float(screen_y_top + MACOS_IME_Y_EXTRA),
            max(DEFAULT_CANDIDATE_MIN_WIDTH, float(rect.width)),
            screen_height,
        )
        return True

    @property
    def is_composing(self) -> bool:
        return get_composition_phase() == CompositionPhase.COMPOSING

    def should_block_raw_text_input(self) -> bool:
        return self.is_composing


def shutdown_existing_macos_ime_service() -> None:
    """Stop and release this owner copy's module-local service."""

    global _macos_platform_ime_instance
    instance = _read_macos_platform_ime()
    if instance is None:
        return
    instance.shutdown()
    _macos_platform_ime_instance = None


__all__ = [
    "MacOSPlatformIME",
    "blender_to_screen",
    "clear_window_bind_context",
    "prepare_bind_context",
    "shutdown_existing_macos_ime_service",
]
