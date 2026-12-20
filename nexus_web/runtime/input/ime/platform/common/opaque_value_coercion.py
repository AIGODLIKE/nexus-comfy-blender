from __future__ import annotations

import ctypes
from typing import SupportsInt

from ......contracts.errors import ignore_exception
from .._type_aliases import ObjcReturnValue, PointerCoercible


def opaque_int_or_none(value: ObjcReturnValue | PointerCoercible | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, ctypes.c_void_p):
        return int(value.value or 0)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, SupportsInt):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
        except OverflowError as exc:
            ignore_exception(
                "ExceptionPolicy",
                exc,
                "recoverable fallback path",
                throttle_key="PointerCoercion:opaque_int_or_none:fallback",
            )
            return None
    return None


def opaque_int_or_zero(value: ObjcReturnValue | PointerCoercible | None) -> int:
    coerced = opaque_int_or_none(value)
    if coerced is None:
        return 0
    return coerced
