"""Internal state holders for the Windows platform IME service."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from ......contracts.errors import report_exception
from .._type_aliases import HostHandle
from ..common.binding_state import _create_widget_handle, _WidgetHandle


class WindowsBindingState:
    __slots__ = ("_widget_handle",)

    def __init__(self) -> None:
        self._widget_handle: _WidgetHandle[HostHandle] | None = None

    def get_widget(self) -> HostHandle | None:
        if self._widget_handle is None:
            return None
        return self._widget_handle.get()

    def is_owner(self, widget: HostHandle) -> bool:
        return self.get_widget() is widget

    def bind(self, widget: HostHandle) -> bool:
        is_update = self.get_widget() is widget
        if not is_update:
            self._widget_handle = _create_widget_handle(widget)
        return is_update

    def clear(self) -> None:
        self._widget_handle = None


@dataclass(slots=True)
class _SpacePress:
    owned: bool | None
    released: bool = False


class SpaceKeyOwnership:
    """Match physical Space cycles without counting coalesced Blender repeats."""

    def __init__(self, *, label: str = "Space", throttle_key: str = "IMEWindows:space_alignment") -> None:
        self._label = label
        self._throttle_key = throttle_key
        self._pending: deque[_SpacePress] = deque()
        self._native: _SpacePress | None = None
        self._host: _SpacePress | None = None
        self._aligned = True

    def clear(self) -> None:
        self._pending.clear()
        self._native = None
        self._host = None
        self._aligned = True

    def observe(self, *, pressed: bool, repeat: bool, owned: bool) -> None:
        if not self._aligned:
            return
        if pressed:
            if repeat:
                # A hold that began before this focus binding has no decision.
                if self._native is None:
                    self._native = _SpacePress(None)
                    self._pending.append(self._native)
                return
            if self._native is not None:
                self._lose_alignment()
                return
            self._native = _SpacePress(owned)
            self._pending.append(self._native)
        elif self._native is not None:
            self._native.released = True
            self._native = None
        else:
            self._pending.append(_SpacePress(None, released=True))

    def consume(self, *, pressed: bool) -> bool | None:
        if not self._aligned:
            return None
        if pressed:
            if self._host is not None:
                return self._host.owned
            if not self._pending:
                self._lose_alignment()
                return None
            self._host = self._pending[0]
            return self._host.owned
        if self._host is None:
            if self._pending and self._pending[0].owned is None and self._pending[0].released:
                self._pending.popleft()
            elif self._pending:
                self._lose_alignment()
            return None
        # Native TSF key-up can trail Blender's RELEASE for the active press.
        if not self._host.released and self._host is not self._native:
            self._lose_alignment()
            return None
        owned = self._host.owned
        self._pending.popleft()
        self._host = None
        return owned

    def _lose_alignment(self) -> None:
        # Never reuse an unmatched observation for a later physical press.
        self.clear()
        self._aligned = False
        report_exception(
            "IMEWindows",
            RuntimeError(f"Native and host {self._label} cycles no longer align; refocus the text field."),
            f"{self._label} key observation stopped for the current focus binding",
            severity="ignorable",
            capture_stack=False,
            throttle_key=self._throttle_key,
        )


class EnterKeyOwnership:
    """Track main Enter and numpad Enter ownership independently."""

    def __init__(self) -> None:
        self._main = SpaceKeyOwnership(label="Enter", throttle_key="IMEWindows:enter_alignment")
        self._numpad = SpaceKeyOwnership(label="Numpad Enter", throttle_key="IMEWindows:numpad_enter_alignment")

    def clear(self) -> None:
        self._main.clear()
        self._numpad.clear()

    def observe(self, *, pressed: bool, repeat: bool, owned: bool, numpad: bool) -> None:
        target = self._numpad if numpad else self._main
        target.observe(pressed=pressed, repeat=repeat, owned=owned)

    def consume(self, *, pressed: bool, numpad: bool) -> bool | None:
        target = self._numpad if numpad else self._main
        return target.consume(pressed=pressed)
