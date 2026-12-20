"""Windows TSF runtime bridge controller."""

from __future__ import annotations

import threading
from collections.abc import Callable
from ctypes import byref, c_void_p
from dataclasses import dataclass
from typing import cast

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, report_exception
from .._type_aliases import CtypesValue
from ..protocols import IMETextDocumentPort, IMETextDocumentSnapshot
from .platform_api import IS_WINDOWS
from .tsf_bridge_composition import _BridgeCompositionMixin
from .tsf_com import SpaceKeyTrace
from .tsf_com import (
    document_mgr_create_context as _document_mgr_create_context,
)
from .tsf_com import (
    document_mgr_pop as _document_mgr_pop,
)
from .tsf_com import (
    document_mgr_push as _document_mgr_push,
)
from .tsf_com import (
    get_ole32 as _get_ole32,
)
from .tsf_com import (
    release as _release,
)
from .tsf_com import (
    thread_mgr_activate as _thread_mgr_activate,
)
from .tsf_com import (
    thread_mgr_associate_focus as _thread_mgr_associate_focus,
)
from .tsf_com import (
    thread_mgr_create_document_mgr as _thread_mgr_create_document_mgr,
)
from .tsf_com import (
    thread_mgr_deactivate as _thread_mgr_deactivate,
)
from .tsf_com import (
    thread_mgr_set_focus as _thread_mgr_set_focus,
)
from .tsf_composition import CompositionState as _CompositionState
from .tsf_composition import (
    ContextOwnerCompositionSinkBridge as _ContextOwnerCompositionSinkBridge,
)
from .tsf_status import TSFLayoutStatus
from .tsf_text_store import TextStoreACPBridge as _TextStoreACPBridge
from .tsf_types import (
    CLSCTX_INPROC_SERVER as _CLSCTX_INPROC_SERVER,
)
from .tsf_types import (
    CLSID_TF_THREAD_MGR as _CLSID_TF_THREAD_MGR,
)
from .tsf_types import (
    COINIT_APARTMENTTHREADED as _COINIT_APARTMENTTHREADED,
)
from .tsf_types import (
    IID_ITF_THREAD_MGR as _IID_ITF_THREAD_MGR,
)
from .tsf_types import (
    RPC_E_CHANGED_MODE as _RPC_E_CHANGED_MODE,
)
from .tsf_types import (
    S_FALSE as _S_FALSE,
)
from .tsf_types import (
    S_OK as _S_OK,
)
from .tsf_types import (
    hresult as _hresult,
)

_ScreenRect = tuple[int, int, int, int]
_LayoutCacheKey = tuple[int, _ScreenRect | None, _ScreenRect | None]


@dataclass(slots=True)
class _LayoutCacheState:
    key: _LayoutCacheKey | None = None

    def matches(
        self,
        *,
        hwnd: int,
        view_screen_rect: _ScreenRect | None,
        text_screen_rect: _ScreenRect | None,
    ) -> bool:
        return self.key == (hwnd, view_screen_rect, text_screen_rect)

    def update(
        self,
        *,
        hwnd: int,
        view_screen_rect: _ScreenRect | None,
        text_screen_rect: _ScreenRect | None,
    ) -> None:
        self.key = (hwnd, view_screen_rect, text_screen_rect)

    def clear(self) -> None:
        self.key = None


@dataclass(slots=True)
class _LayoutState:
    hwnd: int | None = None
    view_screen_rect: _ScreenRect | None = None
    text_screen_rect: _ScreenRect | None = None
    range_rect_provider: Callable[[int, int], tuple[int, int, int, int] | None] | None = None
    document: IMETextDocumentPort | None = None
    snapshot: IMETextDocumentSnapshot | None = None


@dataclass(slots=True)
class _PendingRuntimeTeardown:
    owner_thread_id: int
    thread_mgr: c_void_p | None
    document_mgr: c_void_p | None
    context: c_void_p | None
    focused_hwnd: int | None
    previous_document_mgr: c_void_p | None
    coinit_result: int | None
    text_store_sink: c_void_p | None = None
    text_store_sink_identity: c_void_p | None = None
    key_trace: SpaceKeyTrace | None = None


class TSFLayoutBridge(_BridgeCompositionMixin):
    """Minimal viable TSF text store bridge."""

    def __init__(
        self,
        on_key_trace: Callable[[int, bool, int], None] | None = None,
    ) -> None:
        self._ole32 = _get_ole32()
        self._layout = _LayoutState()
        self._text_store = _TextStoreACPBridge(self._layout, self)
        self._composition_sink = _ContextOwnerCompositionSinkBridge(self)
        self._coinit_result: int | None = None
        self._thread_mgr: c_void_p | None = None
        self._document_mgr: c_void_p | None = None
        self._context: c_void_p | None = None
        self._focused_hwnd: int | None = None
        self._previous_document_mgr: c_void_p | None = None
        self._layout_cache = _LayoutCacheState()
        self._thread_id: int | None = None
        self._composition = _CompositionState()
        self._transient_ascii_preedit_active = False
        self._bare_shift_down = False
        self._commit_key_pending = False
        self._pending_teardown: _PendingRuntimeTeardown | None = None
        self._on_key_trace = on_key_trace
        self._key_trace: SpaceKeyTrace | None = None

    @property
    def is_composing(self) -> bool:
        return self._composition.active

    @property
    def is_transient_ascii_deferred(self) -> bool:
        return self._transient_ascii_preedit_active

    @property
    def has_pending_teardown(self) -> bool:
        return self._pending_teardown is not None

    @property
    def has_transient_ascii_preedit(self) -> bool:
        return self._snapshot_is_transient_ascii_preedit(self._layout.snapshot)

    @property
    def composition_range(self) -> tuple[int, int] | None:
        return self._composition.range

    def acquire_text_store_interface(self) -> c_void_p:
        self._text_store.add_ref()
        return self._text_store.pointer

    def acquire_composition_sink_interface(self) -> c_void_p:
        self._composition_sink.add_ref()
        return self._composition_sink.pointer

    def invalidate_layout_cache(self) -> None:
        self._layout_cache.clear()

    def update_layout(
        self,
        *,
        hwnd: int,
        view_screen_rect: _ScreenRect | None,
        text_screen_rect: _ScreenRect | None,
        document: IMETextDocumentPort | None,
        range_rect_provider: Callable[[int, int], tuple[int, int, int, int] | None] | None = None,
    ) -> TSFLayoutStatus:
        if not IS_WINDOWS:
            return TSFLayoutStatus.skip("not_windows")
        current_thread_id = threading.get_ident()
        if self._thread_id is None:
            self._thread_id = current_thread_id
        elif self._thread_id != current_thread_id:
            return TSFLayoutStatus.skip("thread_mismatch", current_thread_id)
        self._drain_pending_teardown(current_thread_id)

        previous_snapshot = self._layout.snapshot
        previous_layout = (self._layout.view_screen_rect, self._layout.text_screen_rect)
        self._layout.hwnd = hwnd
        self._layout.view_screen_rect = view_screen_rect
        self._layout.text_screen_rect = text_screen_rect
        self._layout.range_rect_provider = range_rect_provider
        self._layout.document = document
        self._layout.snapshot = None if document is None else document.ime_get_text_snapshot()

        focus_status = self._ensure_focus(hwnd)
        if not focus_status.is_ok:
            return focus_status

        notified = self._text_store.notify_external_state_change(
            previous_snapshot=previous_snapshot,
            previous_layout=previous_layout,
        )
        if notified:
            self._layout_cache.update(
                hwnd=hwnd,
                view_screen_rect=view_screen_rect,
                text_screen_rect=text_screen_rect,
            )
            return TSFLayoutStatus.ok("layout_changed")

        if self._layout_cache.matches(
            hwnd=hwnd,
            view_screen_rect=view_screen_rect,
            text_screen_rect=text_screen_rect,
        ):
            return TSFLayoutStatus.ok("layout_cached")

        self._layout_cache.update(
            hwnd=hwnd,
            view_screen_rect=view_screen_rect,
            text_screen_rect=text_screen_rect,
        )
        return TSFLayoutStatus.ok("layout_changed")

    def shutdown(self) -> None:
        if not IS_WINDOWS:
            return
        current_thread_id = threading.get_ident()
        if self._thread_id is not None and self._thread_id != current_thread_id:
            owner_thread_id = self._thread_id
            pending = self._take_live_runtime_for_teardown(owner_thread_id=owner_thread_id)
            if pending is not None:
                self._pending_teardown = pending
            self._capture_text_store_handles_for_deferred_release(owner_thread_id=owner_thread_id)
            self._clear_logical_runtime_state(
                clear_thread_owner=self._pending_teardown is None,
                release_text_store_sink=False,
            )
            return

        self._drain_pending_teardown(current_thread_id)
        self._teardown_runtime_handles(self._take_live_runtime_for_teardown(owner_thread_id=current_thread_id))
        self._clear_logical_runtime_state(clear_thread_owner=True, release_text_store_sink=True)

    def _ensure_focus(self, hwnd: int) -> TSFLayoutStatus:
        runtime_status = self._ensure_runtime()
        if not runtime_status.is_ok:
            return runtime_status

        thread_mgr = self._thread_mgr
        document_mgr = self._document_mgr
        if thread_mgr is None or document_mgr is None:
            return TSFLayoutStatus.fail("missing_runtime")

        if self._focused_hwnd == hwnd:
            result = _thread_mgr_set_focus(thread_mgr, document_mgr)
            if result < 0:
                return TSFLayoutStatus.fail("set_focus", result)
            return TSFLayoutStatus.ok("focused")

        if self._focused_hwnd is not None:
            self._restore_previous_focus_association(
                thread_mgr,
                self._focused_hwnd,
                self._take_previous_document_mgr(),
            )
            self._focused_hwnd = None

        associate_result, previous = _thread_mgr_associate_focus(thread_mgr, hwnd, document_mgr)
        if associate_result < 0:
            _release(previous)
            return TSFLayoutStatus.fail("associate_focus", associate_result)
        self._replace_previous_document_mgr(previous)

        focus_result = _thread_mgr_set_focus(thread_mgr, document_mgr)
        if focus_result < 0:
            self._restore_previous_focus_association(thread_mgr, hwnd, self._take_previous_document_mgr())
            return TSFLayoutStatus.fail("set_focus", focus_result)

        self._focused_hwnd = hwnd
        return TSFLayoutStatus.ok("focused")

    def _ensure_runtime(self) -> TSFLayoutStatus:
        if self._thread_mgr is not None and self._document_mgr is not None and self._context is not None:
            return TSFLayoutStatus.ok("ready")

        ole32 = self._ole32
        if ole32 is None:
            return TSFLayoutStatus.skip("no_ole32")

        if self._coinit_result is None:
            co_initialize_ex = cast(Callable[[CtypesValue | None, int], int], ole32.CoInitializeEx)
            init_result = int(co_initialize_ex(None, _COINIT_APARTMENTTHREADED))
            self._coinit_result = init_result
            if init_result not in (_S_OK, _S_FALSE, _hresult(_RPC_E_CHANGED_MODE)):
                return TSFLayoutStatus.fail("coinit", init_result)

        thread_mgr = c_void_p()
        create_instance = cast(
            Callable[[object, CtypesValue | None, int, object, object], int],
            ole32.CoCreateInstance,
        )
        create_thread_mgr_result = int(
            create_instance(
                byref(_CLSID_TF_THREAD_MGR),
                None,
                _CLSCTX_INPROC_SERVER,
                byref(_IID_ITF_THREAD_MGR),
                byref(thread_mgr),
            )
        )
        if create_thread_mgr_result < 0 or not thread_mgr.value:
            return TSFLayoutStatus.fail("create_thread_mgr", create_thread_mgr_result)

        activate_result, client_id = _thread_mgr_activate(thread_mgr)
        if activate_result < 0:
            _release(thread_mgr)
            return TSFLayoutStatus.fail("activate", activate_result)

        create_document_mgr_result, document_mgr = _thread_mgr_create_document_mgr(thread_mgr)
        if create_document_mgr_result < 0 or document_mgr is None:
            _thread_mgr_deactivate(thread_mgr)
            _release(thread_mgr)
            return TSFLayoutStatus.fail("create_document_mgr", create_document_mgr_result)

        create_context_result, context, _ = _document_mgr_create_context(
            document_mgr,
            client_id=client_id,
            punk=self._text_store.pointer,
        )
        if create_context_result < 0 or context is None:
            _release(document_mgr)
            _thread_mgr_deactivate(thread_mgr)
            _release(thread_mgr)
            return TSFLayoutStatus.fail("create_context", create_context_result)

        push_result = _document_mgr_push(document_mgr, context)
        if push_result < 0:
            _release(context)
            _release(document_mgr)
            _thread_mgr_deactivate(thread_mgr)
            _release(thread_mgr)
            return TSFLayoutStatus.fail("push_context", push_result)

        self._thread_mgr = thread_mgr
        self._document_mgr = document_mgr
        self._context = context
        return self._install_key_trace(thread_mgr)

    def _install_key_trace(self, thread_mgr: c_void_p) -> TSFLayoutStatus:
        if self._on_key_trace is not None:
            trace = SpaceKeyTrace(None, on_key=self._handle_key_trace_event)
            result = trace.install(thread_mgr)
            if result < 0:
                self._teardown_runtime_handles(
                    self._take_live_runtime_for_teardown(owner_thread_id=threading.get_ident())
                )
                return TSFLayoutStatus.fail("key_trace", result)
            self._key_trace = trace
        return TSFLayoutStatus.ok("ready")

    def _handle_key_trace_event(self, virtual_key: int, pressed: bool, flags: int) -> None:
        if self._on_key_trace is not None:
            self._on_key_trace(virtual_key, pressed, flags)
        self.observe_key_trace(virtual_key=virtual_key, pressed=pressed, flags=flags)

    def _take_previous_document_mgr(self) -> c_void_p | None:
        previous_document_mgr = self._previous_document_mgr
        self._previous_document_mgr = None
        return previous_document_mgr

    def _replace_previous_document_mgr(self, previous_document_mgr: c_void_p | None) -> None:
        self._release_previous_document_mgr()
        if previous_document_mgr is None or previous_document_mgr.value is None:
            return
        self._previous_document_mgr = previous_document_mgr

    def _release_previous_document_mgr(self) -> None:
        previous_document_mgr = self._take_previous_document_mgr()
        _release(previous_document_mgr)

    def _restore_previous_focus_association(
        self,
        thread_mgr: c_void_p | None,
        focused_hwnd: int | None,
        previous_document_mgr: c_void_p | None,
    ) -> None:
        if thread_mgr is None or focused_hwnd is None:
            _release(previous_document_mgr)
            return
        try:
            _, replaced_document_mgr = _thread_mgr_associate_focus(thread_mgr, focused_hwnd, previous_document_mgr)
            _release(replaced_document_mgr)
        except RECOVERABLE_EXCEPTIONS as exc:
            self._report(exc, "TSF AssociateFocus restore failed", throttle_key="IMETSF:shutdown:associate_restore")
        finally:
            _release(previous_document_mgr)

    def _clear_logical_runtime_state(self, *, clear_thread_owner: bool, release_text_store_sink: bool) -> None:
        self._text_store.clear_runtime_state(release_sink=release_text_store_sink)
        self._focused_hwnd = None
        self._layout_cache.clear()
        self._layout.hwnd = None
        self._layout.view_screen_rect = None
        self._layout.text_screen_rect = None
        self._layout.range_rect_provider = None
        self._layout.document = None
        self._layout.snapshot = None
        if clear_thread_owner:
            self._thread_id = None
        self._reset_composition_state()

    def _take_live_runtime_for_teardown(self, *, owner_thread_id: int) -> _PendingRuntimeTeardown | None:
        if (
            self._thread_mgr is None
            and self._document_mgr is None
            and self._context is None
            and self._coinit_result is None
            and self._focused_hwnd is None
            and self._previous_document_mgr is None
        ):
            return None
        pending = _PendingRuntimeTeardown(
            owner_thread_id=owner_thread_id,
            thread_mgr=self._thread_mgr,
            document_mgr=self._document_mgr,
            context=self._context,
            focused_hwnd=self._focused_hwnd,
            previous_document_mgr=self._previous_document_mgr,
            coinit_result=self._coinit_result,
            key_trace=self._key_trace,
        )
        self._thread_mgr = None
        self._document_mgr = None
        self._context = None
        self._coinit_result = None
        self._focused_hwnd = None
        self._previous_document_mgr = None
        self._key_trace = None
        return pending

    def _drain_pending_teardown(self, current_thread_id: int) -> None:
        pending = self._pending_teardown
        if pending is None or pending.owner_thread_id != current_thread_id:
            return
        self._pending_teardown = None
        self._teardown_runtime_handles(pending)

    def _teardown_runtime_handles(self, pending: _PendingRuntimeTeardown | None) -> None:
        if pending is None:
            return

        if pending.key_trace is not None:
            self._pending_teardown = pending
            result = pending.key_trace.close()
            if result < 0:
                # TSF still owns the callback address. Keep the Python sink and
                # all COM handles on the owner-thread retry path before raising.
                raise RuntimeError(f"TSF key trace unsubscription failed: {result}")
            self._pending_teardown = None
        document_mgr = pending.document_mgr
        if document_mgr is not None:
            try:
                _document_mgr_pop(document_mgr)
            except RECOVERABLE_EXCEPTIONS as exc:
                self._report(exc, "TSF Pop failed", throttle_key="IMETSF:shutdown:pop")

        thread_mgr = pending.thread_mgr
        focused_hwnd = pending.focused_hwnd
        self._restore_previous_focus_association(thread_mgr, focused_hwnd, pending.previous_document_mgr)

        if thread_mgr is not None:
            try:
                _thread_mgr_deactivate(thread_mgr)
            except RECOVERABLE_EXCEPTIONS as exc:
                self._report(exc, "TSF Deactivate failed", throttle_key="IMETSF:shutdown:deactivate")

        _release(pending.text_store_sink)
        _release(pending.text_store_sink_identity)
        _release(pending.context)
        _release(pending.document_mgr)
        _release(pending.thread_mgr)

        if self._ole32 is not None and pending.coinit_result in (_S_OK, _S_FALSE):
            try:
                cast(Callable[[], None], self._ole32.CoUninitialize)()
            except RECOVERABLE_EXCEPTIONS as exc:
                self._report(exc, "CoUninitialize failed", throttle_key="IMETSF:shutdown:uninitialize")

    def _capture_text_store_handles_for_deferred_release(self, *, owner_thread_id: int) -> None:
        sink, sink_identity = self._text_store.take_runtime_sink_handles()
        if sink is None and sink_identity is None:
            return
        pending = self._pending_teardown
        if pending is None:
            pending = _PendingRuntimeTeardown(
                owner_thread_id=owner_thread_id,
                thread_mgr=None,
                document_mgr=None,
                context=None,
                focused_hwnd=None,
                previous_document_mgr=None,
                coinit_result=None,
            )
            self._pending_teardown = pending
        pending.text_store_sink = sink
        pending.text_store_sink_identity = sink_identity

    def _report(self, exc: BaseException, message: str, *, throttle_key: str) -> None:
        report_exception(
            "IMETSF",
            exc,
            message,
            severity="ignorable",
            capture_stack=False,
            throttle_key=throttle_key,
        )


LayoutState = _LayoutState

__all__ = ["LayoutState", "TSFLayoutBridge"]
