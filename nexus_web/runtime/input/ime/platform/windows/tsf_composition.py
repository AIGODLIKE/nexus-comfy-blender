"""Windows TSF composition state and sink."""

from __future__ import annotations

import ctypes
from ctypes import c_void_p
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..protocols import IMETextDocumentSnapshot
from .tsf_com import (
    composition_view_get_range,
    query_interface,
    range_acp_get_extent,
    read_guid,
    release,
    write_bool,
    write_interface_pointer,
)
from .tsf_types import (
    E_INVALIDARG,
    E_NOINTERFACE,
    IID_ITEXT_STORE_ACP,
    IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK,
    IID_ITF_RANGE_ACP,
    IID_IUNKNOWN,
    S_OK,
    AddRefFunc,
    ContextOwnerCompositionSinkObject,
    ContextOwnerCompositionSinkVTable,
    OnEndCompositionFunc,
    OnStartCompositionFunc,
    OnUpdateCompositionFunc,
    QueryInterfaceFunc,
    ReleaseFunc,
    guid_equals,
    hresult,
)

if TYPE_CHECKING:
    # Only used to break the circular type dependency between bridge/composition; bridge module is not imported at runtime.
    from .tsf_bridge import TSFLayoutBridge


@dataclass(slots=True)
class _CompositionState:
    active: bool = False
    start: int = -1
    end: int = -1

    @property
    def range(self) -> tuple[int, int] | None:
        if not self.active or self.start < 0 or self.end < self.start:
            return None
        return (self.start, self.end)

    def activate(self) -> None:
        self.active = True

    def set_range(self, start: int, end: int) -> None:
        self.start = start
        self.end = end

    def apply_text(self, *, start: int, text: str) -> None:
        if not self.active:
            return
        self.start = start
        self.end = start + len(text)

    def reset(self) -> None:
        self.active = False
        self.start = -1
        self.end = -1

    def resolve_anchor_range(self, *, snapshot: IMETextDocumentSnapshot) -> tuple[int, int]:
        active_range = self.range
        if active_range is not None:
            return active_range
        return (
            min(snapshot.selection_start, snapshot.selection_end),
            max(snapshot.selection_start, snapshot.selection_end),
        )


def _range_pointer_to_acp_range(pointer: c_void_p | int | None) -> tuple[int, int] | None:
    normalized_pointer = pointer
    range_acp = query_interface(normalized_pointer, IID_ITF_RANGE_ACP)
    if range_acp is None:
        return None
    try:
        return range_acp_get_extent(range_acp)
    finally:
        release(range_acp)


def _composition_view_to_acp_range(pointer: c_void_p | int | None) -> tuple[int, int] | None:
    range_pointer = composition_view_get_range(pointer)
    if range_pointer is None:
        return None
    try:
        return _range_pointer_to_acp_range(range_pointer)
    finally:
        release(range_pointer)


class _ContextOwnerCompositionSinkBridge:
    def __init__(self, owner: TSFLayoutBridge) -> None:
        self._owner = owner
        self._ref_count = 1
        self._com = ContextOwnerCompositionSinkObject()
        self._query_interface_cb = QueryInterfaceFunc(self._query_interface)
        self._add_ref_cb = AddRefFunc(self.add_ref)
        self._release_cb = ReleaseFunc(self._release)
        self._on_start_cb = OnStartCompositionFunc(self._on_start_composition)
        self._on_update_cb = OnUpdateCompositionFunc(self._on_update_composition)
        self._on_end_cb = OnEndCompositionFunc(self._on_end_composition)
        self._vtable = ContextOwnerCompositionSinkVTable(
            self._query_interface_cb,
            self._add_ref_cb,
            self._release_cb,
            self._on_start_cb,
            self._on_update_cb,
            self._on_end_cb,
        )
        self._com.lpVtbl = ctypes.pointer(self._vtable)

    @property
    def pointer(self) -> c_void_p:
        return c_void_p(ctypes.cast(ctypes.pointer(self._com), c_void_p).value)

    def _query_interface(self, _: c_void_p, riid: c_void_p, ppv_object: c_void_p) -> int:
        if not ppv_object:
            return hresult(E_INVALIDARG)
        if not riid:
            write_interface_pointer(ppv_object, None)
            return hresult(E_NOINTERFACE)
        requested = read_guid(riid)
        if guid_equals(requested, IID_IUNKNOWN) or guid_equals(requested, IID_ITEXT_STORE_ACP):
            text_store = self._owner.acquire_text_store_interface()
            write_interface_pointer(ppv_object, text_store)
            return hresult(S_OK)
        if guid_equals(requested, IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK):
            write_interface_pointer(ppv_object, self.pointer)
            self._ref_count += 1
            return hresult(S_OK)
        write_interface_pointer(ppv_object, None)
        return hresult(E_NOINTERFACE)

    def add_ref(self, _: c_void_p | None = None) -> int:
        self._ref_count += 1
        return self._ref_count

    def _release(self, _: c_void_p) -> int:
        self._ref_count = max(0, self._ref_count - 1)
        return self._ref_count

    def _on_start_composition(self, _: c_void_p, composition_view: c_void_p, pf_ok: c_void_p) -> int:
        if pf_ok:
            write_bool(pf_ok, True)
        self._owner.handle_start_composition(composition_view=composition_view)
        return hresult(S_OK)

    def _on_update_composition(self, _: c_void_p, composition_view: c_void_p, range_new: c_void_p) -> int:
        self._owner.handle_update_composition(composition_view=composition_view, range_new=range_new)
        return hresult(S_OK)

    def _on_end_composition(self, _: c_void_p, _composition_view: c_void_p) -> int:
        self._owner.handle_end_composition()
        return hresult(S_OK)


CompositionState = _CompositionState
ContextOwnerCompositionSinkBridge = _ContextOwnerCompositionSinkBridge
composition_view_to_acp_range = _composition_view_to_acp_range
range_pointer_to_acp_range = _range_pointer_to_acp_range

__all__ = [
    "CompositionState",
    "ContextOwnerCompositionSinkBridge",
    "composition_view_to_acp_range",
    "range_pointer_to_acp_range",
]
