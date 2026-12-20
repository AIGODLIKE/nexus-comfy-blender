"""IME protocol definitions.

Only stable public contracts are described here; no platform implementation details.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeGuard, runtime_checkable

from ._type_aliases import AreaKey, HostHandle

ResultCallback = Callable[[str], None]
CompositionCallback = Callable[[str], None]
CursorPosCallback = Callable[[], int]


@dataclass(frozen=True, slots=True)
class IMEBindContext:
    """Minimal runtime context required for IME binding."""

    area_key: AreaKey


@dataclass(frozen=True, slots=True)
class IMECompositionRect:
    """Fact rectangle for IME candidate/composition positioning (Blender local coords, bottom-left origin)."""

    region_x: int
    region_y: int
    x: float
    y: float
    width: float
    height: float
    surface_x: float | None = None
    surface_y: float | None = None
    surface_width: float | None = None
    surface_height: float | None = None

    def __post_init__(self) -> None:
        if self.width <= 0.0:
            raise ValueError(f"IMECompositionRect.width must be > 0, got {self.width}")
        if self.height <= 0.0:
            raise ValueError(f"IMECompositionRect.height must be > 0, got {self.height}")
        surface_values = (self.surface_x, self.surface_y, self.surface_width, self.surface_height)
        if any(value is None for value in surface_values):
            if not all(value is None for value in surface_values):
                raise ValueError("IMECompositionRect surface fields must be all set or all unset.")
            return
        if self.surface_width is None or self.surface_height is None:
            return
        if self.surface_width <= 0.0:
            raise ValueError(f"IMECompositionRect.surface_width must be > 0, got {self.surface_width}")
        if self.surface_height <= 0.0:
            raise ValueError(f"IMECompositionRect.surface_height must be > 0, got {self.surface_height}")


@dataclass(frozen=True, slots=True)
class IMETextDocumentSnapshot:
    """Text snapshot with Python string indices, not native UTF-16 offsets."""

    text: str
    selection_start: int
    selection_end: int
    composition_start: int
    composition_end: int


@runtime_checkable
class IMETextDocumentPort(Protocol):
    """Internal document interface; every range uses Python string indices."""

    def ime_get_text_snapshot(self) -> IMETextDocumentSnapshot: ...

    def ime_get_range_rect(
        self,
        *,
        start: int,
        end: int,
    ) -> IMECompositionRect | None: ...

    def ime_set_selection(
        self,
        *,
        start: int,
        end: int,
        refresh_ime_position: bool = True,
    ) -> IMETextDocumentSnapshot: ...

    def ime_replace_text_range(
        self,
        *,
        start: int,
        end: int,
        text: str,
        selection_start: int | None = None,
        selection_end: int | None = None,
        refresh_ime_position: bool = True,
    ) -> IMETextDocumentSnapshot: ...

    def ime_apply_composition(
        self,
        *,
        text: str,
        replace_start: int,
        replace_end: int,
        selection_start: int,
        selection_end: int,
        refresh_ime_position: bool = True,
    ) -> IMETextDocumentSnapshot: ...


def _is_ime_text_document_port(value: object) -> TypeGuard[IMETextDocumentPort]:
    return (
        callable(getattr(value, "ime_get_text_snapshot", None))
        and callable(getattr(value, "ime_get_range_rect", None))
        and callable(getattr(value, "ime_set_selection", None))
        and callable(getattr(value, "ime_replace_text_range", None))
        and callable(getattr(value, "ime_apply_composition", None))
    )


def as_text_document_port(widget: HostHandle | None) -> IMETextDocumentPort | None:
    """Return the widget as an IMETextDocumentPort when it implements every method.

    A bare ``isinstance`` against the runtime-checkable Protocol only verifies
    that the symbols exist; it does not guarantee they are bound callables.
    Both IME platform backends require the full method surface to be live, so
    the gate is centralised here to avoid each backend re-implementing the
    same defensive recheck.
    """
    if not _is_ime_text_document_port(widget):
        return None
    return widget


@runtime_checkable
class IMEServicePort(Protocol):
    """Cross-platform IME main service protocol."""

    @property
    def is_composing(self) -> bool: ...

    def bind(
        self,
        widget: HostHandle,
        on_result: ResultCallback,
        on_composition: CompositionCallback | None = None,
        on_cursor_pos: CursorPosCallback | None = None,
        *,
        bind_context: IMEBindContext,
    ) -> bool: ...

    def unbind(self, widget: HostHandle) -> None: ...

    def set_composition_rect(
        self,
        rect: IMECompositionRect,
        *,
        owner: HostHandle,
    ) -> bool: ...

    def should_block_raw_text_input(self) -> bool: ...

    def shutdown(self) -> None: ...
