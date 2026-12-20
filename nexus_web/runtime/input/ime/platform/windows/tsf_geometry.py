"""Windows TSF text extent geometry."""

from __future__ import annotations

from .positioning import get_candidate_position_offset


def get_text_ext_offset() -> tuple[int, int]:
    return get_candidate_position_offset()


def resolve_text_ext_anchor_rect(
    screen_rect: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    left, top, right, bottom = screen_rect
    if right <= left:
        right = left + 1
    if bottom <= top:
        bottom = top + 1
    offset_x, offset_y = get_text_ext_offset()
    return (left + offset_x, top + offset_y, right + offset_x, bottom + offset_y)


__all__ = [
    "get_text_ext_offset",
    "resolve_text_ext_anchor_rect",
]
