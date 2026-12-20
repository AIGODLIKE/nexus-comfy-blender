from __future__ import annotations

import weakref
from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(slots=True)
class _WidgetHandle(Generic[T]):
    weak_ref: weakref.ReferenceType[T] | None
    strong_ref: T | None

    def get(self) -> T | None:
        if self.weak_ref is not None:
            return self.weak_ref()
        return self.strong_ref


def _create_widget_handle(widget: T) -> _WidgetHandle[T]:
    try:
        return _WidgetHandle(weak_ref=weakref.ref(widget), strong_ref=None)
    except TypeError:
        return _WidgetHandle(weak_ref=None, strong_ref=widget)


__all__ = ["_WidgetHandle", "_create_widget_handle"]
