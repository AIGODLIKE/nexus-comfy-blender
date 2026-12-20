"""Small helpers for the Windows TSF bridge."""

from __future__ import annotations

_ASCII_PREEDIT_SEPARATORS = frozenset({"'", "`"})


def _normalized_ascii_preedit(value: str) -> str:
    return "".join(char for char in value if char not in _ASCII_PREEDIT_SEPARATORS)


def _suffix_prefix_overlap_range(left: str, right: str) -> tuple[int, int] | None:
    right_normalized = _normalized_ascii_preedit(right)
    if not left or not right_normalized:
        return None
    best_start: int | None = None
    best_len = 0
    for start in range(len(left)):
        suffix = left[start:]
        suffix_normalized = _normalized_ascii_preedit(suffix)
        has_separator = any(char in _ASCII_PREEDIT_SEPARATORS for char in suffix) or any(
            char in _ASCII_PREEDIT_SEPARATORS for char in right
        )
        if len(suffix_normalized) < 2 and not has_separator:
            continue
        if right_normalized.startswith(suffix_normalized) and len(suffix_normalized) > best_len:
            best_start = start
            best_len = len(suffix_normalized)
    if best_start is None:
        return None
    return best_start, len(left)


__all__ = ["_suffix_prefix_overlap_range"]
