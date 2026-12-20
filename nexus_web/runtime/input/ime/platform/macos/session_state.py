from __future__ import annotations

import ctypes
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ......sharing import discard_owner_capability, publish_owner_capability
from .._type_aliases import HostHandle
from ..common.binding_state import _create_widget_handle, _WidgetHandle
from ..common.callback_ports import CallbackPorts
from ._objc_runtime import IS_MACOS, objc_send

DEFAULT_CANDIDATE_MIN_WIDTH = 200.0
DEFAULT_CANDIDATE_HEIGHT = 30.0
DEFAULT_COMPOSITION_RECT = (0.0, 0.0, DEFAULT_CANDIDATE_MIN_WIDTH, DEFAULT_CANDIDATE_HEIGHT)
ACTIVE_SESSION_CAPABILITY_ABI = 1
ACTIVE_SESSION_CAPABILITY_NAME = "active_session"
TEXT_INPUT_CLIENT_NAMESPACE = "nexus_web.runtime.input.ime.platform.macos.text_input_client"


class CompositionPhase(str, Enum):
    """Inherits ``str`` so equality compares by value across nexus_web copies."""

    IDLE = "IDLE"
    COMPOSING = "COMPOSING"


def _new_composition_rect_buffer() -> ctypes.Array[ctypes.c_double]:
    x, y, width, height = DEFAULT_COMPOSITION_RECT
    return (ctypes.c_double * 4)(x, y, width, height)


def _release_objc_ptr(ptr: int) -> None:
    if not IS_MACOS or not ptr:
        return
    try:
        objc_send(
            obj=ctypes.c_void_p(ptr),
            selector="release",
            restype=ctypes.c_void_p,
            argtypes=[ctypes.c_void_p, ctypes.c_void_p],
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "TextInputClient",
            exc,
            "release objc marked-text state failed",
            throttle_key="tic:session:release_objc",
        )


@dataclass(slots=True)
class MacOSIMESessionState:
    widget_handle: _WidgetHandle[HostHandle]
    callbacks: CallbackPorts
    blender_window_ptr: int
    ns_window_ptr: int
    view_ptr: int
    original_class_ptr: int = 0
    composition_phase: CompositionPhase = CompositionPhase.IDLE
    composition_len: int = 0
    current_key_event: int | None = None
    in_recomp_path: bool = False
    marked_text_ptr: int = 0
    typing_attributes_ptr: int = 0
    geometry_update_depth: int = 0
    coordinate_invalidation_depth: int = 0
    character_index_query_depth: int = 0
    last_safe_character_index: int = 0
    composition_rect: ctypes.Array[ctypes.c_double] = field(default_factory=_new_composition_rect_buffer)

    @classmethod
    def create(
        cls,
        *,
        widget: HostHandle,
        callbacks: CallbackPorts,
        blender_window_ptr: int,
        ns_window_ptr: int,
        view_ptr: int,
    ) -> MacOSIMESessionState:
        return cls(
            widget_handle=_create_widget_handle(widget),
            callbacks=callbacks,
            blender_window_ptr=blender_window_ptr,
            ns_window_ptr=ns_window_ptr,
            view_ptr=view_ptr,
        )

    def get_widget(self) -> HostHandle | None:
        return self.widget_handle.get()

    def is_owner(self, widget: HostHandle) -> bool:
        return self.get_widget() is widget

    def replace_marked_text_state(
        self,
        *,
        marked_text_ptr: int = 0,
        typing_attributes_ptr: int = 0,
    ) -> None:
        self.clear_marked_text_state()
        self.marked_text_ptr = marked_text_ptr
        self.typing_attributes_ptr = typing_attributes_ptr

    def clear_marked_text_state(self) -> None:
        _release_objc_ptr(self.marked_text_ptr)
        _release_objc_ptr(self.typing_attributes_ptr)
        self.marked_text_ptr = 0
        self.typing_attributes_ptr = 0

    def reset_runtime_state(self) -> None:
        self.clear_marked_text_state()
        self.composition_phase = CompositionPhase.IDLE
        self.composition_len = 0
        self.current_key_event = None
        self.in_recomp_path = False
        self.geometry_update_depth = 0
        self.coordinate_invalidation_depth = 0
        self.character_index_query_depth = 0
        self.last_safe_character_index = 0
        self.reset_composition_rect()

    def reset_composition_rect(self) -> None:
        self.set_composition_rect(*DEFAULT_COMPOSITION_RECT)

    def set_composition_rect(self, x: float, y: float, width: float, height: float) -> None:
        self.composition_rect[0] = x
        self.composition_rect[1] = y
        self.composition_rect[2] = width
        self.composition_rect[3] = height

    @property
    def should_short_circuit_character_index_query(self) -> bool:
        return (
            self.coordinate_invalidation_depth > 0
            or self.geometry_update_depth > 0
            or self.character_index_query_depth > 1
        )

    @property
    def should_skip_coordinate_invalidation(self) -> bool:
        return (
            self.coordinate_invalidation_depth > 0
            or self.geometry_update_depth > 0
            or self.character_index_query_depth > 0
        )

    @contextmanager
    def track_geometry_update(self) -> Iterator[None]:
        self.geometry_update_depth += 1
        try:
            yield
        finally:
            self.geometry_update_depth = max(0, self.geometry_update_depth - 1)

    @contextmanager
    def track_coordinate_invalidation(self) -> Iterator[None]:
        self.coordinate_invalidation_depth += 1
        try:
            yield
        finally:
            self.coordinate_invalidation_depth = max(0, self.coordinate_invalidation_depth - 1)

    @contextmanager
    def track_character_index_query(self) -> Iterator[None]:
        self.character_index_query_depth += 1
        try:
            yield
        finally:
            self.character_index_query_depth = max(0, self.character_index_query_depth - 1)


_default_composition_rect_buffer = _new_composition_rect_buffer()


_active_session: MacOSIMESessionState | None = None


def _read_active_session() -> MacOSIMESessionState | None:
    return _active_session


def activate_session(session: MacOSIMESessionState) -> MacOSIMESessionState:
    global _active_session
    current = _read_active_session()
    if current is not None and current is not session:
        current.reset_runtime_state()
    session.reset_runtime_state()
    _active_session = session
    publish_owner_capability(
        namespace=TEXT_INPUT_CLIENT_NAMESPACE,
        name=ACTIVE_SESSION_CAPABILITY_NAME,
        capability_abi=ACTIVE_SESSION_CAPABILITY_ABI,
        capability=get_active_session,
    )
    return session


def get_active_session() -> MacOSIMESessionState | None:
    return _read_active_session()


def clear_active_session(*, expected_session: MacOSIMESessionState | None = None) -> bool:
    global _active_session
    current = _read_active_session()
    if expected_session is not None and current is not expected_session:
        return False
    if current is not None:
        current.reset_runtime_state()
    _active_session = None
    discard_owner_capability(
        namespace=TEXT_INPUT_CLIENT_NAMESPACE,
        name=ACTIVE_SESSION_CAPABILITY_NAME,
        capability_abi=ACTIVE_SESSION_CAPABILITY_ABI,
        capability=get_active_session,
    )
    return True


def get_active_composition_rect_buffer() -> ctypes.Array[ctypes.c_double]:
    session = get_active_session()
    if session is None:
        return _default_composition_rect_buffer
    return session.composition_rect
