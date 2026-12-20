"""Shared text snapshot range helpers for platform IME backends."""

from __future__ import annotations

from ..protocols import IMETextDocumentSnapshot


def clamp_document_index(index: int, *, text_len: int) -> int:
    return max(0, min(index, text_len))


def normalized_selection_range(snapshot: IMETextDocumentSnapshot) -> tuple[int, int]:
    text_len = len(snapshot.text)
    start = clamp_document_index(int(snapshot.selection_start), text_len=text_len)
    end = clamp_document_index(int(snapshot.selection_end), text_len=text_len)
    return min(start, end), max(start, end)


def normalized_composition_range(snapshot: IMETextDocumentSnapshot) -> tuple[int, int] | None:
    text_len = len(snapshot.text)
    if snapshot.composition_start < 0 or snapshot.composition_end < snapshot.composition_start:
        return None
    start = clamp_document_index(int(snapshot.composition_start), text_len=text_len)
    end = clamp_document_index(max(int(snapshot.composition_end), start), text_len=text_len)
    return start, end


def composition_range_or_full_text_range(snapshot: IMETextDocumentSnapshot) -> tuple[int, int]:
    composition_range = normalized_composition_range(snapshot)
    if composition_range is not None:
        return composition_range
    return 0, len(snapshot.text)


def snapshot_text_for_range(snapshot: IMETextDocumentSnapshot, *, start: int, end: int) -> str:
    text_len = len(snapshot.text)
    clamped_start = clamp_document_index(int(start), text_len=text_len)
    clamped_end = clamp_document_index(int(end), text_len=text_len)
    if clamped_end < clamped_start:
        clamped_end = clamped_start
    return snapshot.text[clamped_start:clamped_end]


def composition_text_or_full_text(snapshot: IMETextDocumentSnapshot) -> str:
    start, end = composition_range_or_full_text_range(snapshot)
    return snapshot.text[start:end]


__all__ = [
    "clamp_document_index",
    "composition_range_or_full_text_range",
    "composition_text_or_full_text",
    "normalized_composition_range",
    "normalized_selection_range",
    "snapshot_text_for_range",
]
