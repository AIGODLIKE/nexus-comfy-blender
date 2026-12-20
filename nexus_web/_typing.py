"""Small typing compatibility helpers required by the packaged extension."""

from __future__ import annotations

from collections.abc import Callable
from typing import ParamSpec, Protocol, TypeVar, cast

_P = ParamSpec("_P")
_R = TypeVar("_R")


class _OverrideMarker(Protocol):
    __override__: bool


def override(method: Callable[_P, _R]) -> Callable[_P, _R]:
    """Mark an override without requiring ``typing_extensions`` at runtime."""

    cast(_OverrideMarker, method).__override__ = True
    return method


__all__ = ["override"]
