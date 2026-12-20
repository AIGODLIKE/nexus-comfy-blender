from __future__ import annotations

from dataclasses import dataclass

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, report_exception
from ..protocols import CompositionCallback, CursorPosCallback, ResultCallback


@dataclass(slots=True)
class CallbackPorts:
    """Safe callback wrapper: isolates exceptions to prevent breaking the IME main loop."""

    on_result: ResultCallback | None = None
    on_composition: CompositionCallback | None = None
    on_cursor_pos: CursorPosCallback | None = None
    tag: str = "IME"

    def deliver_result(self, text: str) -> None:
        cb = self.on_result
        if cb is None:
            return
        try:
            cb(text)
        except RECOVERABLE_EXCEPTIONS as e:
            report_exception(
                self.tag,
                e,
                "on_result callback failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key=f"{self.tag}:callback:on_result",
            )

    def deliver_composition(self, text: str) -> None:
        cb = self.on_composition
        if cb is None:
            return
        try:
            cb(text)
        except RECOVERABLE_EXCEPTIONS as e:
            report_exception(
                self.tag,
                e,
                "on_composition callback failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key=f"{self.tag}:callback:on_composition",
            )

    def get_cursor_pos(self) -> int:
        cb = self.on_cursor_pos
        if cb is None:
            return 0
        try:
            return cb()
        except RECOVERABLE_EXCEPTIONS as e:
            report_exception(
                self.tag,
                e,
                "on_cursor_pos callback failed",
                severity="ignorable",
                capture_stack=False,
                throttle_key=f"{self.tag}:callback:on_cursor_pos",
            )
            return 0
