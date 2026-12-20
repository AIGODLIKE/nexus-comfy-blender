"""Runtime package discovery doorway for availability checks."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .discovery import RuntimePackageCheck, check_runtime_package

__all__ = [
    "RuntimePackageCheck",
    "check_runtime_package",
]
_DISCOVERY_EXPORTS = frozenset(__all__)


def __getattr__(name: str) -> object:
    if name in _DISCOVERY_EXPORTS:
        module = import_module(f"{__name__}.discovery")
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(module, name)
    globals()[name] = value
    return value
