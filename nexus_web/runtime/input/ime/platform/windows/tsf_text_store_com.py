"""COM callback methods for the Windows TSF TextStore."""

from __future__ import annotations

import ctypes
from ctypes import POINTER, c_void_p, wintypes

from ...text_ranges import python_range_from_utf16, utf16_offset
from ..protocols import IMETextDocumentSnapshot
from .tsf_com import (
    query_interface as _query_interface,
)
from .tsf_com import (
    read_guid as _read_guid,
)
from .tsf_com import (
    release as _release,
)
from .tsf_com import (
    sink_on_lock_granted as _sink_on_lock_granted,
)
from .tsf_com import (
    write_bool as _write_bool,
)
from .tsf_com import (
    write_hresult as _write_hresult,
)
from .tsf_com import (
    write_interface_pointer as _write_interface_pointer,
)
from .tsf_com import (
    write_long as _write_long,
)
from .tsf_com import (
    write_status as _write_status,
)
from .tsf_com import (
    write_ulong as _write_ulong,
)
from .tsf_text_store_editing import _TextStoreEditingMixin
from .tsf_text_store_get_text import _TextStoreGetTextMixin
from .tsf_text_store_layout import _TextStoreLayoutMixin
from .tsf_text_store_state import (
    _BufferedDocumentUpdate,
    _normalize_exact_acp_range,
    _normalize_text_range,
    _wstring_from_pointer,
)
from .tsf_types import (
    E_FAIL as _E_FAIL,
)
from .tsf_types import (
    E_INVALIDARG as _E_INVALIDARG,
)
from .tsf_types import (
    E_NOINTERFACE as _E_NOINTERFACE,
)
from .tsf_types import (
    E_NOTIMPL as _E_NOTIMPL,
)
from .tsf_types import (
    IID_ITEXT_STORE_ACP as _IID_ITEXT_STORE_ACP,
)
from .tsf_types import (
    IID_ITEXT_STORE_ACP_SINK as _IID_ITEXT_STORE_ACP_SINK,
)
from .tsf_types import (
    IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK as _IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK,
)
from .tsf_types import (
    IID_IUNKNOWN as _IID_IUNKNOWN,
)
from .tsf_types import (
    S_OK as _S_OK,
)
from .tsf_types import (
    TS_DEFAULT_SELECTION as _TS_DEFAULT_SELECTION,
)
from .tsf_types import (
    TS_E_INVALIDPOS as _TS_E_INVALIDPOS,
)
from .tsf_types import (
    TS_E_NOLOCK as _TS_E_NOLOCK,
)
from .tsf_types import (
    TS_E_NOSELECTION as _TS_E_NOSELECTION,
)
from .tsf_types import (
    TS_E_SYNCHRONOUS as _TS_E_SYNCHRONOUS,
)
from .tsf_types import (
    TS_IAS_QUERYONLY as _TS_IAS_QUERYONLY,
)
from .tsf_types import (
    TS_LF_SYNC as _TS_LF_SYNC,
)
from .tsf_types import (
    TS_S_ASYNC as _TS_S_ASYNC,
)
from .tsf_types import (
    TS_SELECTION_ACP as _TS_SELECTION_ACP,
)
from .tsf_types import (
    TS_TEXTCHANGE as _TS_TEXTCHANGE,
)
from .tsf_types import (
    TS_VIEW_COOKIE as _TS_VIEW_COOKIE,
)
from .tsf_types import (
    guid_equals as _guid_equals,
)
from .tsf_types import (
    hresult as _hresult,
)


class _TextStoreComMixin(_TextStoreGetTextMixin, _TextStoreEditingMixin, _TextStoreLayoutMixin):
    def _grant_lock(self, lock_flags: int) -> None:
        sink = self._sink
        if sink is None:
            return
        self._lock_generation += 1
        self._lock_flags = lock_flags
        try:
            _sink_on_lock_granted(sink, lock_flags=lock_flags)
        finally:
            self._lock_flags = 0
            if not self._owner.is_composing and not self._pending_composition_end:
                self._last_applied_write = None
            self._owner.on_text_store_lock_released()
        pending = self._pending_lock_flags
        self._pending_lock_flags = None
        if pending is not None:
            self._grant_lock(pending)

    def _query_interface(self, _: c_void_p, riid: c_void_p, ppv_object: c_void_p) -> int:
        if not ppv_object:
            return _hresult(_E_INVALIDARG)
        if not riid:
            _write_interface_pointer(ppv_object, None)
            return _hresult(_E_NOINTERFACE)
        requested = _read_guid(riid)
        if _guid_equals(requested, _IID_IUNKNOWN) or _guid_equals(requested, _IID_ITEXT_STORE_ACP):
            _write_interface_pointer(ppv_object, self.pointer)
            self._ref_count += 1
            return _hresult(_S_OK)
        if _guid_equals(requested, _IID_ITF_CONTEXT_OWNER_COMPOSITION_SINK):
            composition_sink = self._owner.acquire_composition_sink_interface()
            _write_interface_pointer(ppv_object, composition_sink)
            return _hresult(_S_OK)
        _write_interface_pointer(ppv_object, None)
        return _hresult(_E_NOINTERFACE)

    def add_ref(self, _: c_void_p | None = None) -> int:
        self._ref_count += 1
        return self._ref_count

    def _release(self, _: c_void_p) -> int:
        self._ref_count = max(0, self._ref_count - 1)
        return self._ref_count

    def _advise_sink(self, _: c_void_p, riid: c_void_p, punk: c_void_p, dw_mask: int) -> int:
        if not riid or not punk:
            return _hresult(_E_INVALIDARG)
        requested = _read_guid(riid)
        if not _guid_equals(requested, _IID_ITEXT_STORE_ACP_SINK):
            return _hresult(_E_NOINTERFACE)
        identity = _query_interface(punk, _IID_IUNKNOWN)
        if identity is None:
            return _hresult(_E_INVALIDARG)
        existing_identity = self._sink_identity
        if existing_identity is not None and int(existing_identity.value or 0) == int(identity.value or 0):
            self._sink_mask = int(dw_mask)
            _release(identity)
            return _hresult(_S_OK)
        sink = _query_interface(punk, _IID_ITEXT_STORE_ACP_SINK)
        if sink is None:
            _release(identity)
            return _hresult(_E_NOINTERFACE)
        if self._sink is not None:
            _release(sink)
            _release(identity)
            return _hresult(_E_FAIL)
        self._sink = sink
        self._sink_identity = identity
        self._sink_mask = int(dw_mask)
        return _hresult(_S_OK)

    def _unadvise_sink(self, _: c_void_p, punk: c_void_p) -> int:
        sink = self._sink
        sink_identity = self._sink_identity
        if sink is None:
            return _hresult(_E_FAIL)
        if punk:
            queried = _query_interface(punk, _IID_IUNKNOWN)
            if queried is None:
                return _hresult(_E_FAIL)
            same_sink = bool((queried.value or 0) == (0 if sink_identity is None else (sink_identity.value or 0)))
            _release(queried)
            if not same_sink:
                return _hresult(_E_FAIL)
        _release(sink)
        if sink_identity is not None:
            _release(sink_identity)
        self._sink = None
        self._sink_identity = None
        self._sink_mask = 0
        return _hresult(_S_OK)

    def _request_lock(self, _: c_void_p, dw_lock_flags: int, phr_session: c_void_p) -> int:
        if not phr_session:
            return _hresult(_E_INVALIDARG)
        if self._sink is None:
            _write_hresult(phr_session, _E_FAIL)
            return _hresult(_E_FAIL)
        requested_flags = int(dw_lock_flags)
        if self._lock_flags != 0:
            if requested_flags & _TS_LF_SYNC:
                _write_hresult(phr_session, _TS_E_SYNCHRONOUS)
            else:
                self._pending_lock_flags = requested_flags
                _write_hresult(phr_session, _TS_S_ASYNC)
            return _hresult(_S_OK)
        _write_hresult(phr_session, _S_OK)
        self._grant_lock(requested_flags)
        return _hresult(_S_OK)

    def _get_status(self, _: c_void_p, status: c_void_p) -> int:
        if not status:
            return _hresult(_E_INVALIDARG)
        _write_status(status, dynamic_flags=0, static_flags=0)
        return _hresult(_S_OK)

    def _query_insert(
        self,
        _: c_void_p,
        acp_test_start: int,
        acp_test_end: int,
        cch: int,
        pacp_result_start: c_void_p,
        pacp_result_end: c_void_p,
    ) -> int:
        snapshot = self._snapshot()
        normalized = _normalize_text_range(
            start=int(acp_test_start), end=int(acp_test_end), text_len=utf16_offset(snapshot.text, len(snapshot.text))
        )
        if normalized is None:
            return _hresult(_TS_E_INVALIDPOS)
        start, resolved_end = normalized
        del resolved_end
        if pacp_result_start:
            _write_long(pacp_result_start, start)
        if pacp_result_end:
            _write_long(pacp_result_end, start + int(cch))
        return _hresult(_S_OK)

    def _get_selection(
        self,
        _: c_void_p,
        ul_index: int,
        ul_count: int,
        p_selection: c_void_p,
        pc_fetched: c_void_p,
    ) -> int:
        if not self._has_read_lock():
            return _hresult(_TS_E_NOLOCK)
        if not p_selection or not pc_fetched:
            return _hresult(_E_INVALIDARG)
        if int(ul_count) <= 0:
            _write_ulong(pc_fetched, 0)
            return _hresult(_S_OK)
        index = int(ul_index)
        if index not in (0, _TS_DEFAULT_SELECTION):
            _write_ulong(pc_fetched, 0)
            return _hresult(_TS_E_NOSELECTION)
        selection_ptr = ctypes.cast(p_selection, POINTER(_TS_SELECTION_ACP))
        snapshot = self._snapshot()
        selection_ptr[0] = self._selection_struct(snapshot)
        _write_ulong(pc_fetched, 1)
        return _hresult(_S_OK)

    def _set_selection(self, _: c_void_p, ul_count: int, p_selection: c_void_p) -> int:
        if not self._has_readwrite_lock():
            return _hresult(_TS_E_NOLOCK)
        if int(ul_count) <= 0 or not p_selection:
            return _hresult(_E_INVALIDARG)
        selection = ctypes.cast(p_selection, POINTER(_TS_SELECTION_ACP))[0]
        snapshot = self._snapshot()
        normalized = _normalize_exact_acp_range(
            start=int(selection.acpStart),
            end=int(selection.acpEnd),
            text_len=utf16_offset(snapshot.text, len(snapshot.text)),
        )
        if normalized is None:
            return _hresult(_TS_E_INVALIDPOS)
        start, end = python_range_from_utf16(snapshot.text, normalized[0], normalized[1] - normalized[0])
        if self._document() is None:
            return _hresult(_E_FAIL)
        self._suppress_external_notifications = True
        current = self._snapshot()
        snapshot = IMETextDocumentSnapshot(
            text=current.text,
            selection_start=start,
            selection_end=end,
            composition_start=current.composition_start,
            composition_end=current.composition_end,
        )
        existing_update = self._buffered_update
        self._buffered_update = _BufferedDocumentUpdate(
            snapshot=snapshot,
            source="selection" if existing_update is None else existing_update.source,
            replace_start=start if existing_update is None else existing_update.replace_start,
            replace_end=end if existing_update is None else existing_update.replace_end,
            edit_start=start if existing_update is None else existing_update.edit_start,
            edit_end=end if existing_update is None else existing_update.edit_end,
            text="" if existing_update is None else existing_update.text,
            is_composition=False if existing_update is None else existing_update.is_composition,
            base_text=current.text if existing_update is None else existing_update.base_text,
        )
        self._layout.snapshot = snapshot
        return _hresult(_S_OK)

    def _set_text(
        self,
        _: c_void_p,
        dw_flags: int,
        acp_start: int,
        acp_end: int,
        pch_text: c_void_p,
        cch: int,
        p_change: c_void_p,
    ) -> int:
        if not self._has_readwrite_lock():
            return _hresult(_TS_E_NOLOCK)
        snapshot = self._snapshot()
        normalized = _normalize_text_range(
            start=int(acp_start), end=int(acp_end), text_len=utf16_offset(snapshot.text, len(snapshot.text))
        )
        if normalized is None:
            return _hresult(_TS_E_INVALIDPOS)
        start, end = python_range_from_utf16(snapshot.text, normalized[0], normalized[1] - normalized[0])
        text = _wstring_from_pointer(pch_text, length=int(cch))
        result = self._apply_replace_deduped(start=start, end=end, text=text, source="set_text")
        if result is None:
            return _hresult(_S_OK)
        change = result[1]
        if p_change:
            ctypes.cast(p_change, POINTER(_TS_TEXTCHANGE))[0] = change
        return _hresult(_S_OK)

    def _get_formatted_text(self, _: c_void_p, __: int, ___: int, ____: c_void_p) -> int:
        return _hresult(_E_NOTIMPL)

    def _get_embedded(self, _: c_void_p, __: int, ___: c_void_p, ____: c_void_p, _____: c_void_p) -> int:
        return _hresult(_E_NOTIMPL)

    def _query_insert_embedded(self, _: c_void_p, __: c_void_p, ___: c_void_p, pf_insertable: c_void_p) -> int:
        if pf_insertable:
            _write_bool(pf_insertable, False)
        return _hresult(_S_OK)

    def _insert_embedded(self, _: c_void_p, __: int, ___: int, ____: int, _____: c_void_p, ______: c_void_p) -> int:
        return _hresult(_E_NOTIMPL)

    def _insert_text_at_selection(
        self,
        _: c_void_p,
        dw_flags: int,
        pch_text: c_void_p,
        cch: int,
        pacp_start: c_void_p,
        pacp_end: c_void_p,
        p_change: c_void_p,
    ) -> int:
        query_only = bool(int(dw_flags) & _TS_IAS_QUERYONLY)
        if query_only:
            if not self._has_read_lock():
                return _hresult(_TS_E_NOLOCK)
        elif not self._has_readwrite_lock():
            return _hresult(_TS_E_NOLOCK)
        snapshot = self._snapshot()
        # composition anchor takes precedence, selection fallback
        anchor_start, anchor_end = self._active_anchor_range(snapshot)
        acp_start = utf16_offset(snapshot.text, anchor_start)
        acp_end = utf16_offset(snapshot.text, anchor_end)
        new_end = acp_start + int(cch)
        if pacp_start:
            _write_long(pacp_start, acp_start)
        if pacp_end:
            _write_long(pacp_end, new_end)
        if p_change:
            ctypes.cast(p_change, POINTER(_TS_TEXTCHANGE))[0] = _TS_TEXTCHANGE(
                acpStart=acp_start,
                acpOldEnd=acp_end,
                acpNewEnd=new_end,
            )
        if query_only:
            return _hresult(_S_OK)
        text = _wstring_from_pointer(pch_text, length=int(cch))
        result = self._apply_replace_deduped(
            start=anchor_start,
            end=anchor_end,
            text=text,
            source="insert_text",
        )
        if result is None:
            return _hresult(_S_OK)
        return _hresult(_S_OK)

    def _insert_embedded_at_selection(
        self,
        _: c_void_p,
        __: int,
        ___: c_void_p,
        ____: c_void_p,
        _____: c_void_p,
        ______: c_void_p,
    ) -> int:
        return _hresult(_E_NOTIMPL)

    def _request_supported_attrs(self, _: c_void_p, __: int, ___: int, ____: c_void_p) -> int:
        return _hresult(_S_OK)

    def _request_attrs_at_position(self, _: c_void_p, __: int, ___: int, ____: c_void_p, _____: int) -> int:
        return _hresult(_S_OK)

    def _request_attrs_transitioning_at_position(
        self, _: c_void_p, __: int, ___: int, ____: c_void_p, _____: int
    ) -> int:
        return _hresult(_S_OK)

    def _find_next_attr_transition(
        self,
        _: c_void_p,
        acp_start: int,
        acp_halt: int,
        __: int,
        ___: c_void_p,
        ____: int,
        pacp_next: c_void_p,
        pf_found: c_void_p,
        pl_found_offset: c_void_p,
    ) -> int:
        if pacp_next:
            _write_long(pacp_next, int(acp_halt if acp_halt >= 0 else acp_start))
        if pf_found:
            _write_bool(pf_found, False)
        if pl_found_offset:
            _write_long(pl_found_offset, 0)
        return _hresult(_S_OK)

    def _retrieve_requested_attrs(self, _: c_void_p, __: int, ___: c_void_p, pc_fetched: c_void_p) -> int:
        if pc_fetched:
            _write_ulong(pc_fetched, 0)
        return _hresult(_S_OK)

    def _get_end_acp(self, _: c_void_p, pacp: c_void_p) -> int:
        if not self._has_read_lock():
            return _hresult(_TS_E_NOLOCK)
        if not pacp:
            return _hresult(_E_INVALIDARG)
        text = self._snapshot().text
        _write_long(pacp, utf16_offset(text, len(text)))
        return _hresult(_S_OK)

    def _get_active_view(self, _: c_void_p, pvc_view: c_void_p) -> int:
        if not pvc_view:
            return _hresult(_E_INVALIDARG)
        ctypes.cast(pvc_view, POINTER(wintypes.DWORD))[0] = wintypes.DWORD(_TS_VIEW_COOKIE)
        return _hresult(_S_OK)


__all__ = ["_TextStoreComMixin"]
