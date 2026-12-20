"""Shared IME text range helpers. Internal document positions are Python string indices."""

from __future__ import annotations


def range_targets_anchor(
    *,
    request_start: int,
    request_end: int,
    anchor_start: int,
    anchor_end: int,
) -> bool:
    if request_start == request_end:
        if anchor_start == anchor_end:
            return request_start == anchor_start
        return anchor_start <= request_start <= anchor_end
    if anchor_start == anchor_end:
        return request_start <= anchor_start < request_end
    return request_start < anchor_end and anchor_start < request_end


def utf16_offset(text: str, index: int) -> int:
    """Convert a clamped Python string index to a native/CEF UTF-16 offset."""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text[: max(0, min(index, len(text)))])


def _python_index(text: str, offset: int, *, round_up: bool) -> int:
    units = 0
    for index, char in enumerate(text):
        if units >= offset:
            return index
        units += 2 if ord(char) > 0xFFFF else 1
        if units > offset:
            return index + int(round_up)
    return len(text)


def python_range_from_utf16(text: str, location: int, length: int) -> tuple[int, int]:
    """Clamp a native range to whole characters; a split caret rounds down.

    A nonempty range expands a split surrogate pair to include its character.
    Callers returning an actual native range must convert these bounds back.
    """
    start = max(0, location)
    end = start + max(0, length)
    return (
        _python_index(text, start, round_up=False),
        _python_index(text, end, round_up=end > start),
    )
