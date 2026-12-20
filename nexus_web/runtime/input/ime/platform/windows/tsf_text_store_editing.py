"""Document edit helpers for the Windows TSF TextStore."""

from __future__ import annotations

from ..common.document_snapshot import composition_text_or_full_text, normalized_composition_range
from ..protocols import IMETextDocumentSnapshot
from .tsf_text_store_state import (
    _BufferedDocumentUpdate,
    _compute_text_change,
    _text_change_to_acp,
    _TextStoreStateBase,
)
from .tsf_types import TS_TEXTCHANGE as _TS_TEXTCHANGE


class _TextStoreEditingMixin(_TextStoreStateBase):
    def _apply_replace(
        self,
        *,
        start: int,
        end: int,
        text: str,
    ) -> tuple[IMETextDocumentSnapshot, _TS_TEXTCHANGE] | None:
        if self._document() is None:
            return None
        current = self._snapshot()
        existing_update = self._buffered_update
        base_text = current.text if existing_update is None else existing_update.base_text
        edit_start = start
        edit_end = end
        target_cursor = start + len(text)
        next_text = current.text[:start] + text + current.text[end:]
        is_composition = self._owner.is_composing or self._pending_composition_end
        composition_start, composition_end = self._composition_snapshot_range(
            current=current,
            edit_start=edit_start,
            edit_end=edit_end,
            inserted_text=text,
            next_text=next_text,
            is_composition=is_composition,
        )
        replace_start, replace_end = self._downstream_replace_range(
            current=current,
            existing_update=existing_update,
            edit_start=edit_start,
            edit_end=edit_end,
            is_composition=is_composition,
        )
        snapshot = IMETextDocumentSnapshot(
            text=next_text,
            selection_start=target_cursor,
            selection_end=target_cursor,
            composition_start=composition_start,
            composition_end=composition_end,
        )
        self._suppress_external_notifications = True
        self._buffered_update = _BufferedDocumentUpdate(
            snapshot=snapshot,
            source="text",
            replace_start=replace_start,
            replace_end=replace_end,
            edit_start=edit_start,
            edit_end=edit_end,
            text=text,
            is_composition=is_composition,
            base_text=base_text,
        )
        self._layout.snapshot = snapshot
        change = _TS_TEXTCHANGE(acpStart=edit_start, acpOldEnd=edit_end, acpNewEnd=target_cursor)
        self._owner.on_text_store_text_buffered(snapshot=snapshot, text=text, start=edit_start)
        return snapshot, _text_change_to_acp(change, current.text, next_text)

    def _composition_snapshot_range(
        self,
        *,
        current: IMETextDocumentSnapshot,
        edit_start: int,
        edit_end: int,
        inserted_text: str,
        next_text: str,
        is_composition: bool,
    ) -> tuple[int, int]:
        if not is_composition or not next_text:
            return -1, -1
        current_range = normalized_composition_range(current)
        if current_range is None:
            current_range = self._owner.get_active_anchor_range(snapshot=current)
        current_text_len = len(current.text)
        comp_start = min(max(current_range[0], 0), current_text_len)
        comp_end = min(max(current_range[1], comp_start), current_text_len)
        delta = len(inserted_text) - max(0, edit_end - edit_start)
        if edit_end < comp_start:
            next_start = comp_start + delta
            next_end = comp_end + delta
        elif edit_start > comp_end:
            next_start = comp_start
            next_end = comp_end
        else:
            next_start = min(comp_start, edit_start)
            next_end = max(comp_end, edit_end) + delta
        next_text_len = len(next_text)
        next_start = min(max(next_start, 0), next_text_len)
        next_end = min(max(next_end, next_start), next_text_len)
        return next_start, next_end

    def _downstream_replace_range(
        self,
        *,
        current: IMETextDocumentSnapshot,
        existing_update: _BufferedDocumentUpdate | None,
        edit_start: int,
        edit_end: int,
        is_composition: bool,
    ) -> tuple[int, int]:
        if not is_composition:
            return edit_start, edit_end
        if existing_update is not None and existing_update.is_composition:
            return existing_update.replace_start, existing_update.replace_end
        if current.composition_start < 0 or current.composition_end < current.composition_start:
            return edit_start, edit_end
        text_len = len(current.text)
        replace_start = min(max(current.composition_start, 0), text_len)
        replace_end = min(max(current.composition_end, replace_start), text_len)
        return replace_start, replace_end

    def _apply_replace_deduped(
        self,
        *,
        start: int,
        end: int,
        text: str,
        source: str,
    ) -> tuple[IMETextDocumentSnapshot, _TS_TEXTCHANGE] | None:
        """Unified write entry point with same-transaction idempotent dedup."""
        snapshot = self._snapshot()
        resolved_start, resolved_end, range_source = self._owner.resolve_text_store_write_range(
            start=start,
            end=end,
            text=text,
            snapshot=snapshot,
        )
        current_text = snapshot.text
        # Dedup: if the text after last write is still the current text (no external changes),
        # and the new write text is the same -> idempotent duplicate
        last = self._last_applied_write
        dedup_key = (
            current_text,
            text,
            resolved_start,
            resolved_end,
            source,
            range_source,
            self._lock_generation,
        )
        if last == dedup_key:
            return None
        result = self._apply_replace(start=resolved_start, end=resolved_end, text=text)
        if result is not None:
            result_snapshot = result[0]
            self._last_applied_write = (
                result_snapshot.text,
                text,
                resolved_start,
                resolved_end,
                source,
                range_source,
                self._lock_generation,
            )
        return result

    def flush_buffered_document_update(self) -> IMETextDocumentSnapshot | None:
        update = self._buffered_update
        if update is None:
            return None
        self._buffered_update = None
        document = self._document()
        if document is None:
            return None
        snapshot = update.snapshot
        if update.source == "selection":
            applied_snapshot = document.ime_set_selection(
                start=snapshot.selection_start,
                end=snapshot.selection_end,
                refresh_ime_position=False,
            )
        elif update.is_composition:
            snapshot_composition_text = composition_text_or_full_text(snapshot)
            applied_snapshot = document.ime_apply_composition(
                text=snapshot_composition_text,
                replace_start=update.replace_start,
                replace_end=update.replace_end,
                selection_start=snapshot.selection_start,
                selection_end=snapshot.selection_end,
                refresh_ime_position=False,
            )
        else:
            change = _compute_text_change(update.base_text, snapshot.text)
            applied_snapshot = document.ime_replace_text_range(
                start=change.acpStart,
                end=change.acpOldEnd,
                text=snapshot.text[change.acpStart : change.acpNewEnd],
                selection_start=snapshot.selection_start,
                selection_end=snapshot.selection_end,
                refresh_ime_position=False,
            )
        self._suppress_external_notifications = True
        self._layout.snapshot = applied_snapshot
        return applied_snapshot


__all__ = ["_TextStoreEditingMixin"]
