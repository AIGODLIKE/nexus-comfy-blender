"""Windows TSF TextStore implementation."""

from __future__ import annotations

import ctypes
from ctypes import c_void_p
from typing import TYPE_CHECKING

from ......_typing import override
from ..protocols import IMETextDocumentSnapshot
from .tsf_com import (
    release as _release,
)
from .tsf_com import (
    sink_on_layout_change as _sink_on_layout_change,
)
from .tsf_com import (
    sink_on_selection_change as _sink_on_selection_change,
)
from .tsf_com import (
    sink_on_text_change as _sink_on_text_change,
)
from .tsf_text_store_com import _TextStoreComMixin
from .tsf_text_store_state import _BufferedDocumentUpdate, _compute_text_change, _text_change_to_acp
from .tsf_types import (
    TS_AS_LAYOUT_CHANGE as _TS_AS_LAYOUT_CHANGE,
)
from .tsf_types import (
    TS_AS_SEL_CHANGE as _TS_AS_SEL_CHANGE,
)
from .tsf_types import (
    TS_AS_TEXT_CHANGE as _TS_AS_TEXT_CHANGE,
)
from .tsf_types import (
    TS_VIEW_COOKIE as _TS_VIEW_COOKIE,
)
from .tsf_types import (
    AddRefFunc as _AddRefFunc,
)
from .tsf_types import (
    QueryInterfaceFunc as _QueryInterfaceFunc,
)
from .tsf_types import (
    ReleaseFunc as _ReleaseFunc,
)
from .tsf_types import (
    TextStoreAdviseSinkFunc as _TextStoreAdviseSinkFunc,
)
from .tsf_types import (
    TextStoreFindNextAttrTransitionFunc as _TextStoreFindNextAttrTransitionFunc,
)
from .tsf_types import (
    TextStoreGetACPFromPointFunc as _TextStoreGetACPFromPointFunc,
)
from .tsf_types import (
    TextStoreGetActiveViewFunc as _TextStoreGetActiveViewFunc,
)
from .tsf_types import (
    TextStoreGetEmbeddedFunc as _TextStoreGetEmbeddedFunc,
)
from .tsf_types import (
    TextStoreGetEndACPFunc as _TextStoreGetEndACPFunc,
)
from .tsf_types import (
    TextStoreGetFormattedTextFunc as _TextStoreGetFormattedTextFunc,
)
from .tsf_types import (
    TextStoreGetScreenExtFunc as _TextStoreGetScreenExtFunc,
)
from .tsf_types import (
    TextStoreGetSelectionFunc as _TextStoreGetSelectionFunc,
)
from .tsf_types import (
    TextStoreGetStatusFunc as _TextStoreGetStatusFunc,
)
from .tsf_types import (
    TextStoreGetTextExtFunc as _TextStoreGetTextExtFunc,
)
from .tsf_types import (
    TextStoreGetTextFunc as _TextStoreGetTextFunc,
)
from .tsf_types import (
    TextStoreGetWndFunc as _TextStoreGetWndFunc,
)
from .tsf_types import (
    TextStoreInsertEmbeddedAtSelectionFunc as _TextStoreInsertEmbeddedAtSelectionFunc,
)
from .tsf_types import (
    TextStoreInsertEmbeddedFunc as _TextStoreInsertEmbeddedFunc,
)
from .tsf_types import (
    TextStoreInsertTextAtSelectionFunc as _TextStoreInsertTextAtSelectionFunc,
)
from .tsf_types import (
    TextStoreObject as _TextStoreObject,
)
from .tsf_types import (
    TextStoreQueryInsertEmbeddedFunc as _TextStoreQueryInsertEmbeddedFunc,
)
from .tsf_types import (
    TextStoreQueryInsertFunc as _TextStoreQueryInsertFunc,
)
from .tsf_types import (
    TextStoreRequestAttrsAtPositionFunc as _TextStoreRequestAttrsAtPositionFunc,
)
from .tsf_types import (
    TextStoreRequestAttrsTransitioningAtPositionFunc as _TextStoreRequestAttrsTransitioningAtPositionFunc,
)
from .tsf_types import (
    TextStoreRequestLockFunc as _TextStoreRequestLockFunc,
)
from .tsf_types import (
    TextStoreRequestSupportedAttrsFunc as _TextStoreRequestSupportedAttrsFunc,
)
from .tsf_types import (
    TextStoreRetrieveRequestedAttrsFunc as _TextStoreRetrieveRequestedAttrsFunc,
)
from .tsf_types import (
    TextStoreSetSelectionFunc as _TextStoreSetSelectionFunc,
)
from .tsf_types import (
    TextStoreSetTextFunc as _TextStoreSetTextFunc,
)
from .tsf_types import (
    TextStoreUnadviseSinkFunc as _TextStoreUnadviseSinkFunc,
)
from .tsf_types import (
    TextStoreVTable as _TextStoreVTable,
)

if TYPE_CHECKING:
    from .tsf_bridge import LayoutState as _LayoutState
    from .tsf_bridge import TSFLayoutBridge

_ScreenRect = tuple[int, int, int, int]
_LayoutGeometry = tuple[_ScreenRect | None, _ScreenRect | None]


class _TextStoreACPBridge(_TextStoreComMixin):
    def __init__(self, layout: _LayoutState, owner: TSFLayoutBridge) -> None:
        self._layout = layout
        self._owner = owner
        self._ref_count = 1
        self._sink: c_void_p | None = None
        self._sink_identity: c_void_p | None = None
        self._sink_mask = 0
        self._lock_flags = 0
        self._pending_lock_flags: int | None = None
        self._suppress_external_notifications = False
        self._lock_generation = 0
        self._last_applied_write: tuple[str, str, int, int, str, str, int] | None = None
        self._buffered_update: _BufferedDocumentUpdate | None = None
        self._pending_composition_end = False
        self._com = _TextStoreObject()
        self._install_callbacks()
        self._com.lpVtbl = ctypes.pointer(self._vtable)

    def _install_callbacks(self) -> None:
        self._query_interface_cb = _QueryInterfaceFunc(self._query_interface)
        self._add_ref_cb = _AddRefFunc(self.add_ref)
        self._release_cb = _ReleaseFunc(self._release)
        self._advise_sink_cb = _TextStoreAdviseSinkFunc(self._advise_sink)
        self._unadvise_sink_cb = _TextStoreUnadviseSinkFunc(self._unadvise_sink)
        self._request_lock_cb = _TextStoreRequestLockFunc(self._request_lock)
        self._get_status_cb = _TextStoreGetStatusFunc(self._get_status)
        self._query_insert_cb = _TextStoreQueryInsertFunc(self._query_insert)
        self._get_selection_cb = _TextStoreGetSelectionFunc(self._get_selection)
        self._set_selection_cb = _TextStoreSetSelectionFunc(self._set_selection)
        self._get_text_cb = _TextStoreGetTextFunc(self._get_text)
        self._set_text_cb = _TextStoreSetTextFunc(self._set_text)
        self._get_formatted_text_cb = _TextStoreGetFormattedTextFunc(self._get_formatted_text)
        self._get_embedded_cb = _TextStoreGetEmbeddedFunc(self._get_embedded)
        self._query_insert_embedded_cb = _TextStoreQueryInsertEmbeddedFunc(self._query_insert_embedded)
        self._insert_embedded_cb = _TextStoreInsertEmbeddedFunc(self._insert_embedded)
        self._insert_text_at_selection_cb = _TextStoreInsertTextAtSelectionFunc(self._insert_text_at_selection)
        self._insert_embedded_at_selection_cb = _TextStoreInsertEmbeddedAtSelectionFunc(
            self._insert_embedded_at_selection
        )
        self._request_supported_attrs_cb = _TextStoreRequestSupportedAttrsFunc(self._request_supported_attrs)
        self._request_attrs_at_position_cb = _TextStoreRequestAttrsAtPositionFunc(self._request_attrs_at_position)
        self._request_attrs_transitioning_cb = _TextStoreRequestAttrsTransitioningAtPositionFunc(
            self._request_attrs_transitioning_at_position
        )
        self._find_next_attr_transition_cb = _TextStoreFindNextAttrTransitionFunc(self._find_next_attr_transition)
        self._retrieve_requested_attrs_cb = _TextStoreRetrieveRequestedAttrsFunc(self._retrieve_requested_attrs)
        self._get_end_acp_cb = _TextStoreGetEndACPFunc(self._get_end_acp)
        self._get_active_view_cb = _TextStoreGetActiveViewFunc(self._get_active_view)
        self._get_acp_from_point_cb = _TextStoreGetACPFromPointFunc(self._get_acp_from_point)
        self._get_text_ext_cb = _TextStoreGetTextExtFunc(self._get_text_ext)
        self._get_screen_ext_cb = _TextStoreGetScreenExtFunc(self._get_screen_ext)
        self._get_wnd_cb = _TextStoreGetWndFunc(self._get_wnd)
        self._vtable = _TextStoreVTable(
            self._query_interface_cb,
            self._add_ref_cb,
            self._release_cb,
            self._advise_sink_cb,
            self._unadvise_sink_cb,
            self._request_lock_cb,
            self._get_status_cb,
            self._query_insert_cb,
            self._get_selection_cb,
            self._set_selection_cb,
            self._get_text_cb,
            self._set_text_cb,
            self._get_formatted_text_cb,
            self._get_embedded_cb,
            self._query_insert_embedded_cb,
            self._insert_embedded_cb,
            self._insert_text_at_selection_cb,
            self._insert_embedded_at_selection_cb,
            self._request_supported_attrs_cb,
            self._request_attrs_at_position_cb,
            self._request_attrs_transitioning_cb,
            self._find_next_attr_transition_cb,
            self._retrieve_requested_attrs_cb,
            self._get_end_acp_cb,
            self._get_active_view_cb,
            self._get_acp_from_point_cb,
            self._get_text_ext_cb,
            self._get_screen_ext_cb,
            self._get_wnd_cb,
        )

    @property
    @override
    def pointer(self) -> c_void_p:
        return c_void_p(ctypes.cast(ctypes.pointer(self._com), c_void_p).value)

    @property
    def has_sink(self) -> bool:
        return self._sink is not None

    def shutdown(self) -> None:
        self.clear_runtime_state(release_sink=True)

    def clear_runtime_state(self, *, release_sink: bool) -> None:
        sink, sink_identity = self.take_runtime_sink_handles()
        if release_sink and sink is not None:
            _release(sink)
        if release_sink and sink_identity is not None:
            _release(sink_identity)

    def take_runtime_sink_handles(self) -> tuple[c_void_p | None, c_void_p | None]:
        sink = self._sink
        sink_identity = self._sink_identity
        self._sink = None
        self._sink_identity = None
        self._sink_mask = 0
        self._lock_flags = 0
        self._pending_lock_flags = None
        self._suppress_external_notifications = False
        self._lock_generation = 0
        self._last_applied_write = None
        self._buffered_update = None
        self._pending_composition_end = False
        return sink, sink_identity

    def notify_external_state_change(
        self,
        *,
        previous_snapshot: IMETextDocumentSnapshot | None,
        previous_layout: _LayoutGeometry,
    ) -> bool:
        sink = self._sink
        current_snapshot = self._layout.snapshot
        current_layout = (self._layout.view_screen_rect, self._layout.text_screen_rect)
        if sink is None:
            return False
        if self._suppress_external_notifications:
            self._suppress_external_notifications = False
            if self._external_state_matches_previous(
                previous_snapshot=previous_snapshot,
                current_snapshot=current_snapshot,
                previous_layout=previous_layout,
                current_layout=current_layout,
            ):
                return False
        changed = False
        if previous_snapshot is not None and current_snapshot is not None:
            if previous_snapshot.text != current_snapshot.text and (self._sink_mask & _TS_AS_TEXT_CHANGE):
                change = _compute_text_change(previous_snapshot.text, current_snapshot.text)
                _sink_on_text_change(sink, _text_change_to_acp(change, previous_snapshot.text, current_snapshot.text))
                changed = True
            if (
                previous_snapshot.selection_start != current_snapshot.selection_start
                or previous_snapshot.selection_end != current_snapshot.selection_end
            ) and (self._sink_mask & _TS_AS_SEL_CHANGE):
                _sink_on_selection_change(sink)
                changed = True
        layout_geometry_changed = previous_layout != current_layout
        if layout_geometry_changed and current_layout != (None, None) and (self._sink_mask & _TS_AS_LAYOUT_CHANGE):
            _sink_on_layout_change(sink, view_cookie=_TS_VIEW_COOKIE)
            changed = True
        return changed

    def _external_state_matches_previous(
        self,
        *,
        previous_snapshot: IMETextDocumentSnapshot | None,
        current_snapshot: IMETextDocumentSnapshot | None,
        previous_layout: _LayoutGeometry,
        current_layout: _LayoutGeometry,
    ) -> bool:
        return previous_snapshot == current_snapshot and previous_layout == current_layout


TextStoreACPBridge = _TextStoreACPBridge

__all__ = ["TextStoreACPBridge"]
