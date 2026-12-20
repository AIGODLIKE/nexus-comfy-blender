"""Windows TSF layout status."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ......_typing import override

_TSFStatusKind = Literal["idle", "ok", "skip", "fail"]


@dataclass(frozen=True, slots=True)
class TSFLayoutStatus:
    kind: _TSFStatusKind
    code: str
    detail: int | str | None = None

    @classmethod
    def idle(cls) -> TSFLayoutStatus:
        return cls("idle", "idle")

    @classmethod
    def ok(cls, code: str, detail: int | str | None = None) -> TSFLayoutStatus:
        return cls("ok", code, detail)

    @classmethod
    def skip(cls, code: str, detail: int | str | None = None) -> TSFLayoutStatus:
        return cls("skip", code, detail)

    @classmethod
    def fail(cls, code: str, detail: int | str | None = None) -> TSFLayoutStatus:
        return cls("fail", code, detail)

    @property
    def is_ok(self) -> bool:
        return self.kind == "ok"

    @property
    def is_layout_cached(self) -> bool:
        return self.kind == "ok" and self.code == "layout_cached"

    # INTENTIONAL_KEEP: Keep the compact diagnostic form and __str__ hook for
    # implicit formatting, logging, and ad-hoc troubleshooting.
    @property
    def debug_token(self) -> str:
        if self.kind == "idle":
            return "tsf:idle"
        if self.detail is None:
            return f"tsf:{self.kind}:{self.code}"
        return f"tsf:{self.kind}:{self.code}:{self.detail}"

    @override
    def __str__(self) -> str:
        return self.debug_token


__all__ = ["TSFLayoutStatus"]
