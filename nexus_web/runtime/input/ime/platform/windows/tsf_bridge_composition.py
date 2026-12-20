"""Composition and TextStore callbacks for the Windows TSF bridge."""

from __future__ import annotations

from ctypes import c_void_p
from typing import TYPE_CHECKING

from ...text_ranges import python_range_from_utf16
from ..common.document_snapshot import (
    composition_range_or_full_text_range,
    composition_text_or_full_text,
    normalized_composition_range,
)
from ..protocols import IMETextDocumentSnapshot
from .tsf_bridge_helpers import _suffix_prefix_overlap_range
from .tsf_composition import (
    composition_view_to_acp_range as _composition_view_to_acp_range,
)
from .tsf_composition import (
    range_pointer_to_acp_range as _range_pointer_to_acp_range,
)

if TYPE_CHECKING:
    from .tsf_bridge import LayoutState as _LayoutState
    from .tsf_composition import CompositionState
    from .tsf_text_store import TextStoreACPBridge


_VK_RETURN = 0x0D
_VK_SHIFT_KEYS = frozenset({0x10, 0xA0, 0xA1})
_VK_CAPITAL = 0x14
_VK_ESCAPE = 0x1B
_VK_SPACE = 0x20
_VK_DIGIT_CANDIDATE_KEYS = frozenset(range(0x31, 0x3A))
_IMMEDIATE_COMMIT_KEYS = frozenset({_VK_RETURN, _VK_CAPITAL, _VK_ESCAPE, _VK_SPACE}) | _VK_DIGIT_CANDIDATE_KEYS
_KEY_REPEAT_BIT = 1 << 30


class _BridgeCompositionMixin:
    _composition: CompositionState
    _layout: _LayoutState
    _text_store: TextStoreACPBridge
    _transient_ascii_preedit_active: bool
    _bare_shift_down: bool
    _commit_key_pending: bool

    def _has_open_or_deferred_composition(self) -> bool:
        return self._composition.active or self._transient_ascii_preedit_active

    def observe_key_trace(self, *, virtual_key: int, pressed: bool, flags: int) -> None:
        is_repeat = bool(flags & _KEY_REPEAT_BIT)
        if virtual_key in _VK_SHIFT_KEYS:
            if pressed:
                if not is_repeat and self._has_open_or_deferred_composition():
                    self._bare_shift_down = True
                    self._commit_key_pending = False
            elif self._bare_shift_down:
                self._bare_shift_down = False
                self._commit_key_pending = True
            return
        if not pressed:
            return
        self._bare_shift_down = False
        if virtual_key in _IMMEDIATE_COMMIT_KEYS and self._has_open_or_deferred_composition():
            self._commit_key_pending = True
            return
        self._commit_key_pending = False

    def finalize_transient_ascii_preedit(self) -> bool:
        if not self._transient_ascii_preedit_active:
            return False
        if self._text_store.is_locked:
            self._text_store.mark_composition_end()
            self._commit_key_pending = True
            return False
        self._transient_ascii_preedit_active = False
        self._finish_document_composition()
        self._reset_composition_state()
        return True

    def on_text_store_text_buffered(
        self,
        *,
        snapshot: IMETextDocumentSnapshot,
        text: str,
        start: int,
    ) -> None:
        self._layout.snapshot = snapshot
        if self._transient_ascii_preedit_active and not self._should_defer_transient_ascii_end(snapshot):
            self._transient_ascii_preedit_active = False
        composition_range = normalized_composition_range(snapshot)
        if self._composition.active and composition_range is not None:
            self._composition.set_range(*composition_range)
        else:
            self._composition.apply_text(start=start, text=text)

    def on_text_store_lock_released(self) -> None:
        self._text_store.flush_buffered_document_update()
        if not self._text_store.consume_pending_composition_end():
            return
        self._complete_or_defer_composition_end()

    def get_active_anchor_range(self, *, snapshot: IMETextDocumentSnapshot) -> tuple[int, int]:
        return self._composition.resolve_anchor_range(snapshot=snapshot)

    def resolve_text_store_write_range(
        self,
        *,
        start: int,
        end: int,
        text: str,
        snapshot: IMETextDocumentSnapshot,
    ) -> tuple[int, int, str]:
        if start != end:
            return start, end, "direct"
        if not self._should_defer_transient_ascii_end(snapshot) or not self._is_transient_ascii_text(text):
            return start, end, "direct"
        composition_start, composition_end = composition_range_or_full_text_range(snapshot)
        caret = min(max(snapshot.selection_end, composition_start), composition_end)
        if self._transient_ascii_preedit_active or self._composition.active:
            overlap_range = _suffix_prefix_overlap_range(snapshot.text[composition_start:caret], text)
            if overlap_range is not None:
                relative_start, relative_end = overlap_range
                source = "transient_ascii_overlap" if self._transient_ascii_preedit_active else "active_ascii_overlap"
                return composition_start + relative_start, composition_start + relative_end, source
            source = "transient_ascii_caret" if self._transient_ascii_preedit_active else "active_ascii_caret"
            return caret, caret, source
        return start, end, "direct"

    def _update_composition_range(
        self,
        *,
        composition_view: c_void_p | None = None,
        range_new: c_void_p | None = None,
        fallback_snapshot: IMETextDocumentSnapshot | None = None,
    ) -> None:
        snapshot = self._layout.snapshot if fallback_snapshot is None else fallback_snapshot
        resolved = _range_pointer_to_acp_range(range_new)
        if resolved is None:
            resolved = _composition_view_to_acp_range(composition_view)
        if resolved is not None and snapshot is not None:
            self._composition.set_range(*python_range_from_utf16(snapshot.text, resolved[0], resolved[1] - resolved[0]))
            return
        if snapshot is not None:
            if snapshot.composition_start >= 0 and snapshot.composition_end >= snapshot.composition_start:
                self._composition.set_range(snapshot.composition_start, snapshot.composition_end)
                return
            self._composition.set_range(
                min(snapshot.selection_start, snapshot.selection_end),
                max(snapshot.selection_start, snapshot.selection_end),
            )
            return
        self._composition.set_range(0, 0)

    def handle_start_composition(self, *, composition_view: c_void_p) -> None:
        snapshot = self._layout.snapshot
        self._bare_shift_down = False
        self._commit_key_pending = False
        self._composition.activate()
        self._text_store.clear_dedup_state()
        if not self._preserve_transient_ascii_preedit_range(snapshot):
            self._update_composition_range(composition_view=composition_view, fallback_snapshot=snapshot)

    def handle_update_composition(self, *, composition_view: c_void_p, range_new: c_void_p) -> None:
        snapshot = self._layout.snapshot
        if not self._preserve_transient_ascii_preedit_range(snapshot):
            self._update_composition_range(
                composition_view=composition_view,
                range_new=range_new,
                fallback_snapshot=snapshot,
            )

    def handle_end_composition(self) -> None:
        self._text_store.mark_composition_end()
        if self._text_store.is_locked:
            return
        self._text_store.flush_buffered_document_update()
        if not self._text_store.consume_pending_composition_end():
            return
        self._complete_or_defer_composition_end()

    def _complete_or_defer_composition_end(self) -> None:
        snapshot = self._layout.snapshot
        if (
            snapshot is not None
            and not self._commit_key_pending
            and not self._bare_shift_down
            and self._should_defer_transient_ascii_end(snapshot)
        ):
            self._transient_ascii_preedit_active = True
            composition_range = composition_range_or_full_text_range(snapshot)
            if composition_range[1] > composition_range[0]:
                self._composition.activate()
                self._composition.set_range(*composition_range)
            return
        self._transient_ascii_preedit_active = False
        self._finish_document_composition()
        self._reset_composition_state()

    @staticmethod
    def _should_defer_transient_ascii_end(snapshot: IMETextDocumentSnapshot | None) -> bool:
        if snapshot is None:
            return False
        snapshot_composition_text = composition_text_or_full_text(snapshot)
        if not snapshot_composition_text:
            return False
        return _BridgeCompositionMixin._is_transient_ascii_text(snapshot_composition_text)

    @staticmethod
    def _is_transient_ascii_text(text: str) -> bool:
        return (
            text.isascii()
            and any(char.isalpha() for char in text)
            and all(char.isalpha() or char in {"'", "`"} for char in text)
        )

    def _snapshot_is_transient_ascii_preedit(self, snapshot: IMETextDocumentSnapshot | None) -> bool:
        if not self._composition.active and not self._transient_ascii_preedit_active:
            return False
        return self._should_defer_transient_ascii_end(snapshot)

    def _finish_document_composition(self) -> None:
        document = self._layout.document
        if document is None:
            return
        snapshot = self._layout.snapshot
        composition_range = None if snapshot is None else normalized_composition_range(snapshot)
        if snapshot is None or composition_range is None:
            return
        start, end = composition_range
        text = snapshot.text[start:end]
        self._layout.snapshot = document.ime_replace_text_range(
            start=start,
            end=end,
            text=text,
            selection_start=snapshot.selection_start,
            selection_end=snapshot.selection_end,
            refresh_ime_position=False,
        )

    def _reset_composition_state(self) -> None:
        self._transient_ascii_preedit_active = False
        self._bare_shift_down = False
        self._commit_key_pending = False
        self._text_store.clear_dedup_state()
        self._composition.reset()

    def _preserve_transient_ascii_preedit_range(self, snapshot: IMETextDocumentSnapshot | None) -> bool:
        if not self._transient_ascii_preedit_active:
            return False
        if snapshot is None or not self._should_defer_transient_ascii_end(snapshot):
            return False
        self._composition.set_range(*composition_range_or_full_text_range(snapshot))
        return True


__all__ = ["_BridgeCompositionMixin"]
