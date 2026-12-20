"""Minimal opaque type aliases for the platform IME collection layer.

The ported macOS NSTextInputClient injection relies on a small subset of the
Core type aliases. They are redefined locally so the collection layer carries
no dependency on Core (``nexus.*``).
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, SupportsInt, TypeAlias

if TYPE_CHECKING:
    CtypesValue: TypeAlias = ctypes._CData
else:
    CtypesValue: TypeAlias = object

CtypesCallback: TypeAlias = Callable[..., object]

CtypesArgType: TypeAlias = type[CtypesValue]
"""ctypes type object used in function ``argtypes``."""

CtypesReturnType: TypeAlias = CtypesArgType | None
"""ctypes return type object used in function ``restype``."""

ObjcMessageArg: TypeAlias = CtypesValue | int | float | bool | bytes | None
"""Python value accepted by configured ObjC ``objc_msgSend`` calls."""

ObjcReturnValue: TypeAlias = ObjcMessageArg
"""Python value returned by configured ObjC ``objc_msgSend`` calls."""


class HostHandle(Protocol):
    """Opaque host-side object such as a Blender widget or service owner."""


PointerCoercible: TypeAlias = ctypes.c_void_p | SupportsInt | CtypesValue
"""Dynamic value that may represent a native pointer or integer handle."""

NativeKeepalive: TypeAlias = ctypes.CDLL | CtypesValue | CtypesCallback | int | None
"""Object retained solely to keep native callback/closure state alive."""


# Area identifier: (window_pointer, area_pointer).
AreaKey = tuple[int, int]

__all__ = [
    "AreaKey",
    "CtypesArgType",
    "CtypesCallback",
    "CtypesReturnType",
    "CtypesValue",
    "HostHandle",
    "NativeKeepalive",
    "ObjcMessageArg",
    "ObjcReturnValue",
    "PointerCoercible",
]
