"""Shared state helpers for the Windows TSF TextStore."""

from __future__ import annotations

import ctypes
from ctypes import POINTER, c_void_p
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...text_ranges import utf16_offset
from ..protocols import IMETextDocumentPort, IMETextDocumentSnapshot
from .tsf_types import (
    TS_AE_END as _TS_AE_END,
)
from .tsf_types import (
    TS_LF_READ as _TS_LF_READ,
)
from .tsf_types import (
    TS_LF_READWRITE as _TS_LF_READWRITE,
)
from .tsf_types import (
    TS_SELECTION_ACP as _TS_SELECTION_ACP,
)
from .tsf_types import (
    TS_SELECTIONSTYLE as _TS_SELECTIONSTYLE,
)
from .tsf_types import (
    TS_TEXTCHANGE as _TS_TEXTCHANGE,
)

if TYPE_CHECKING:
    from .tsf_bridge import LayoutState as _LayoutState
    from .tsf_bridge import TSFLayoutBridge


def _wstring_from_pointer(pointer: c_void_p, *, length: int) -> str:
    if not pointer or length <= 0:
        return ""
    return ctypes.wstring_at(pointer, length)


def _write_wstring(target: c_void_p, text: str, *, capacity: int) -> int:
    if not target or capacity <= 0:
        return 0
    buffer = ctypes.cast(target, POINTER(ctypes.c_wchar))
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    count = min(len(encoded) // 2, capacity)
    for index in range(count):
        buffer[index] = chr(int.from_bytes(encoded[index * 2 : index * 2 + 2], "little"))
    if count < capacity:
        buffer[count] = "\0"
    return count


def _normalize_text_range(*, start: int, end: int, text_len: int) -> tuple[int, int] | None:
    resolved_end = text_len if end == -1 else end
    if start < 0 or resolved_end < 0:
        return None
    if start > resolved_end or resolved_end > text_len:
        return None
    return (start, resolved_end)


def _normalize_exact_acp_range(*, start: int, end: int, text_len: int) -> tuple[int, int] | None:
    if start < 0 or end < 0:
        return None
    if start > end or end > text_len:
        return None
    return (start, end)


def _project_get_text_span(
    *,
    start: int,
    end: int,
    has_plain_buffer: bool,
    plain_capacity: int,
    has_run_info_buffer: bool,
) -> tuple[int, int]:
    if has_plain_buffer:
        return (start, min(end, start + max(0, plain_capacity)))
    if has_run_info_buffer:
        return (start, end)
    return (start, start)


def _invalid_get_text_args(
    *,
    pch_plain: c_void_p,
    plain_capacity: int,
    pcch_plain_ret: c_void_p,
    prg_run_info: c_void_p,
    run_info_capacity: int,
    pc_run_info_ret: c_void_p,
    pacp_next: c_void_p,
) -> bool:
    return (
        plain_capacity < 0
        or run_info_capacity < 0
        or (not pch_plain and plain_capacity != 0)
        or not pcch_plain_ret
        or (not prg_run_info and run_info_capacity != 0)
        or not pc_run_info_ret
        or not pacp_next
    )


def _compute_text_change(before: str, after: str) -> _TS_TEXTCHANGE:
    prefix = 0
    max_prefix = min(len(before), len(after))
    while prefix < max_prefix and before[prefix] == after[prefix]:
        prefix += 1

    suffix = 0
    before_remaining = len(before) - prefix
    after_remaining = len(after) - prefix
    max_suffix = min(before_remaining, after_remaining)
    while suffix < max_suffix and before[len(before) - 1 - suffix] == after[len(after) - 1 - suffix]:
        suffix += 1

    return _TS_TEXTCHANGE(
        acpStart=prefix,
        acpOldEnd=len(before) - suffix,
        acpNewEnd=len(after) - suffix,
    )


def _text_change_to_acp(change: _TS_TEXTCHANGE, before: str, after: str) -> _TS_TEXTCHANGE:
    return _TS_TEXTCHANGE(
        acpStart=utf16_offset(before, change.acpStart),
        acpOldEnd=utf16_offset(before, change.acpOldEnd),
        acpNewEnd=utf16_offset(after, change.acpNewEnd),
    )


@dataclass(frozen=True, slots=True)
class _BufferedDocumentUpdate:
    snapshot: IMETextDocumentSnapshot
    source: str
    replace_start: int
    replace_end: int
    edit_start: int
    edit_end: int
    text: str
    is_composition: bool
    base_text: str


class _TextStoreStateBase:
    _layout: _LayoutState
    _owner: TSFLayoutBridge
    _ref_count: int
    _sink: c_void_p | None
    _sink_identity: c_void_p | None
    _sink_mask: int
    _lock_flags: int
    _lock_generation: int
    _pending_lock_flags: int | None
    _suppress_external_notifications: bool
    _last_applied_write: tuple[str, str, int, int, str, str, int] | None
    _buffered_update: _BufferedDocumentUpdate | None
    _pending_composition_end: bool

    @property
    def pointer(self) -> c_void_p:
        raise NotImplementedError

    def _snapshot(self) -> IMETextDocumentSnapshot:
        buffered = self._buffered_update
        if buffered is not None:
            return buffered.snapshot
        snapshot = self._layout.snapshot
        if snapshot is not None:
            return snapshot
        return IMETextDocumentSnapshot(
            text="",
            selection_start=0,
            selection_end=0,
            composition_start=-1,
            composition_end=-1,
        )

    def _document(self) -> IMETextDocumentPort | None:
        return self._layout.document

    def _has_read_lock(self) -> bool:
        return bool(self._lock_flags & _TS_LF_READ)

    def _has_readwrite_lock(self) -> bool:
        return (self._lock_flags & _TS_LF_READWRITE) == _TS_LF_READWRITE

    def _selection_struct(self, snapshot: IMETextDocumentSnapshot) -> _TS_SELECTION_ACP:
        return _TS_SELECTION_ACP(
            acpStart=utf16_offset(snapshot.text, min(snapshot.selection_start, snapshot.selection_end)),
            acpEnd=utf16_offset(snapshot.text, max(snapshot.selection_start, snapshot.selection_end)),
            style=_TS_SELECTIONSTYLE(ase=_TS_AE_END, fInterimChar=False),
        )

    def _active_anchor_range(self, snapshot: IMETextDocumentSnapshot) -> tuple[int, int]:
        return self._owner.get_active_anchor_range(snapshot=snapshot)

    def clear_dedup_state(self) -> None:
        """Clear dedup cache when a new composition starts, to avoid cross-session false positives."""
        self._last_applied_write = None

    @property
    def is_locked(self) -> bool:
        return self._lock_flags != 0

    def mark_composition_end(self) -> None:
        self._pending_composition_end = True

    def consume_pending_composition_end(self) -> bool:
        pending = self._pending_composition_end
        self._pending_composition_end = False
        return pending


__all__ = [
    "_BufferedDocumentUpdate",
    "_TextStoreStateBase",
    "_compute_text_change",
    "_invalid_get_text_args",
    "_normalize_exact_acp_range",
    "_normalize_text_range",
    "_project_get_text_span",
    "_text_change_to_acp",
    "_write_wstring",
    "_wstring_from_pointer",
]
