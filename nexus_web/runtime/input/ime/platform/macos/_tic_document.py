"""ObjC-free document snapshot and range computation for the NSTextInputClient backend.

Pure logic over IMETextDocumentSnapshot / NSRange values; unit-testable without Blender or ObjC."""

from __future__ import annotations

import ctypes

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...text_ranges import python_range_from_utf16, utf16_offset
from ..common.document_snapshot import (
    normalized_composition_range,
    normalized_selection_range,
    snapshot_text_for_range,
)
from ..protocols import IMETextDocumentSnapshot, as_text_document_port
from ._tic_runtime import _NS_NOT_FOUND, _active_callbacks, _active_session_or_none, _active_widget
from .platform_api import NSRange
from .session_state import CompositionPhase

_NS_NOT_FOUND_ULONG = int(ctypes.c_ulong(_NS_NOT_FOUND).value)


def _active_text_snapshot() -> IMETextDocumentSnapshot | None:
    document = as_text_document_port(_active_widget())
    if document is None:
        return None
    try:
        return document.ime_get_text_snapshot()
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception("TextInputClient", e, "read text snapshot failed", throttle_key="tic:text_snapshot")
        return None


def _snapshot_selection_bounds(snapshot: IMETextDocumentSnapshot) -> tuple[int, int]:
    return normalized_selection_range(snapshot)


def _snapshot_marked_range(snapshot: IMETextDocumentSnapshot) -> tuple[int, int] | None:
    composition_range = normalized_composition_range(snapshot)
    if composition_range is None:
        return None
    start, end = composition_range
    return (start, end - start)


def _snapshot_text_for_range(snapshot: IMETextDocumentSnapshot, *, start: int, end: int) -> str:
    return snapshot_text_for_range(snapshot, start=start, end=end)


def _resolve_document_replacement_range(
    snapshot: IMETextDocumentSnapshot,
    replacement_range: NSRange | None,
) -> tuple[int, int]:
    if replacement_range is None or _range_location_is_not_found(int(replacement_range.location)):
        marked_range = _snapshot_marked_range(snapshot)
        if marked_range is not None:
            return (marked_range[0], marked_range[0] + marked_range[1])
        return _snapshot_selection_bounds(snapshot)
    return python_range_from_utf16(snapshot.text, int(replacement_range.location), int(replacement_range.length))


def _resolve_marked_selection_range(*, marked_start: int, text: str, selected_range: NSRange) -> tuple[int, int]:
    text_len = len(text)
    if _range_location_is_not_found(int(selected_range.location)):
        absolute = marked_start + text_len
        return (absolute, absolute)
    relative_start, relative_end = python_range_from_utf16(
        text, int(selected_range.location), int(selected_range.length)
    )
    return (marked_start + relative_start, marked_start + relative_end)


def _range_location_is_not_found(location: int) -> bool:
    return location == _NS_NOT_FOUND or location == _NS_NOT_FOUND_ULONG


def _active_attributed_substring(*, location: int, length: int) -> tuple[str, tuple[int, int]]:
    snapshot = _active_text_snapshot()
    if snapshot is None:
        return ("", (0, 0))
    start, end = python_range_from_utf16(snapshot.text, location, length)
    native_start = utf16_offset(snapshot.text, start)
    native_end = utf16_offset(snapshot.text, end)
    return (snapshot.text[start:end], (native_start, native_end - native_start))


def _active_cursor_pos() -> int:
    snapshot = _active_text_snapshot()
    if snapshot is not None:
        _, end = _snapshot_selection_bounds(snapshot)
        return end
    callbacks = _active_callbacks()
    if callbacks is None:
        return 0
    return callbacks.get_cursor_pos()


def _apply_marked_text_via_document(
    *,
    text: str,
    selected_range: NSRange,
    replacement_range: NSRange | None,
) -> bool:
    document = as_text_document_port(_active_widget())
    snapshot = _active_text_snapshot()
    if document is None or snapshot is None:
        return False
    replace_start, replace_end = _resolve_document_replacement_range(snapshot, replacement_range)
    selection_start, selection_end = _resolve_marked_selection_range(
        marked_start=replace_start,
        text=text,
        selected_range=selected_range,
    )
    applied_snapshot = document.ime_apply_composition(
        text=text,
        replace_start=replace_start,
        replace_end=replace_end,
        selection_start=selection_start,
        selection_end=selection_end,
    )
    active_session = _active_session_or_none()
    if active_session is not None:
        marked_range = _snapshot_marked_range(applied_snapshot)
        if marked_range is None:
            active_session.composition_phase = CompositionPhase.IDLE
            active_session.composition_len = 0
        else:
            active_session.composition_phase = CompositionPhase.COMPOSING
            active_session.composition_len = marked_range[1]
    return True


def _apply_insert_text_via_document(*, text: str, replacement_range: NSRange) -> bool:
    document = as_text_document_port(_active_widget())
    snapshot = _active_text_snapshot()
    if document is None or snapshot is None:
        return False
    replace_start, replace_end = _resolve_document_replacement_range(snapshot, replacement_range)
    target_cursor = replace_start + len(text)
    document.ime_replace_text_range(
        start=replace_start,
        end=replace_end,
        text=text,
        selection_start=target_cursor,
        selection_end=target_cursor,
    )
    return True


def _clear_marked_tracking_via_document() -> bool:
    document = as_text_document_port(_active_widget())
    snapshot = _active_text_snapshot()
    if document is None or snapshot is None:
        return False
    marked_range = _snapshot_marked_range(snapshot)
    if marked_range is None:
        return False
    selection_start, selection_end = _snapshot_selection_bounds(snapshot)
    start = marked_range[0]
    end = marked_range[0] + marked_range[1]
    document.ime_replace_text_range(
        start=start,
        end=end,
        text=_snapshot_text_for_range(snapshot, start=start, end=end),
        selection_start=selection_start,
        selection_end=selection_end,
    )
    return True


def _active_marked_range() -> tuple[int, int]:
    snapshot = _active_text_snapshot()
    if snapshot is not None:
        marked_range = _snapshot_marked_range(snapshot)
        if marked_range is None:
            return (_NS_NOT_FOUND, 0)
        start, length = marked_range
        native_start = utf16_offset(snapshot.text, start)
        native_end = utf16_offset(snapshot.text, start + length)
        return (native_start, native_end - native_start)
    session = _active_session_or_none()
    if session is None or session.composition_phase != CompositionPhase.COMPOSING:
        return (_NS_NOT_FOUND, 0)
    cursor = session.callbacks.get_cursor_pos()
    return (max(0, cursor - session.composition_len), session.composition_len)


def _active_selected_range() -> tuple[int, int]:
    session = _active_session_or_none()
    if session is None:
        return (0, 0)
    snapshot = _active_text_snapshot()
    if snapshot is not None:
        start, end = _snapshot_selection_bounds(snapshot)
        if session.composition_phase == CompositionPhase.COMPOSING and start == 0 and end == 0:
            return (max(1, utf16_offset(snapshot.text, 1)), 0)
        native_start = utf16_offset(snapshot.text, start)
        native_end = utf16_offset(snapshot.text, end)
        return (native_start, native_end - native_start)
    cursor = session.callbacks.get_cursor_pos()
    if session.composition_phase == CompositionPhase.COMPOSING:
        # The primary path exports the real selection via document snapshot; this fallback
        # only applies during exception degradation as a minimal defensive clamp,
        # preventing WeType from refusing to re-fetch composition context when location == 0.
        return (max(1, cursor), 0)
    return (cursor, 0)


__all__ = [
    "_active_attributed_substring",
    "_active_cursor_pos",
    "_active_marked_range",
    "_active_selected_range",
    "_active_text_snapshot",
    "_apply_insert_text_via_document",
    "_apply_marked_text_via_document",
    "_clear_marked_tracking_via_document",
]
