"""Windows handle value coercion helpers."""

from __future__ import annotations

from ctypes import c_void_p


def positive_handle_value(value: object | int | None) -> int | None:
    raw = getattr(value, "value", value)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if raw > 0 else None


def handle_pointer(value: object | int | None) -> c_void_p | None:
    result = positive_handle_value(value)
    if result is None:
        return None
    return c_void_p(result)


__all__ = ["handle_pointer", "positive_handle_value"]
