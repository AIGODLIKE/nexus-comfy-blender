"""Shared helper control result models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ...cef.commands import HelperCommandWriteResult
from ...cef.protocol import HelperControlCommandKind


class HelperControlBackpressure(RuntimeError):
    """A coalescible hot-path command could not be written immediately."""


@dataclass(frozen=True, slots=True)
class HelperControlResult:
    """Typed result for a helper control request."""

    ok: bool
    message: str
    sequence: int
    kind: HelperControlCommandKind
    target: str
    failure_code: str | None = None


@dataclass(frozen=True, slots=True)
class HelperStatusPayloadResult:
    """Parsed helper status payload plus the latest control message."""

    payload: Mapping[str, object] | None
    message: str | None


def helper_control_write_failed_result(
    write: HelperCommandWriteResult,
    *,
    sequence: int,
    kind: HelperControlCommandKind,
    target: str,
) -> HelperControlResult:
    """Convert one failed helper command write into a typed control result."""

    return HelperControlResult(
        ok=False,
        message=write.message,
        sequence=sequence,
        kind=kind,
        target=target,
        failure_code=write.failure_code or "write_failed",
    )


__all__ = [
    "HelperControlBackpressure",
    "HelperControlResult",
    "HelperStatusPayloadResult",
    "helper_control_write_failed_result",
]
