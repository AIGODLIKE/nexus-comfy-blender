"""Python facade for native bridge self-check results."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .bridge_load_types import (
    NATIVE_BRIDGE_LOAD_ERROR_MESSAGES,
    NativeBridgeLoadError,
    NativeBridgeSelfCheck,
)
from .loader import self_check_native_bridge


@dataclass(frozen=True, slots=True)
class NativeBridgeCheckResult:
    """Non-throwing result used by Web availability and UI diagnostics."""

    available: bool
    code: str
    message: str
    bridge_path: Path | None
    self_check: NativeBridgeSelfCheck | None = None


def _message_for_load_error(error: NativeBridgeLoadError) -> str:
    if error.detail:
        return error.detail
    return NATIVE_BRIDGE_LOAD_ERROR_MESSAGES.get(error.code, "Native bridge is unavailable.")


def check_native_bridge(bundle_root: Path) -> NativeBridgeCheckResult:
    """Return bridge self-check status without starting helper or sessions."""

    try:
        self_check = self_check_native_bridge(bundle_root)
    except NativeBridgeLoadError as exc:
        return NativeBridgeCheckResult(
            available=False,
            code=exc.code.value,
            message=_message_for_load_error(exc),
            bridge_path=exc.path,
        )
    return NativeBridgeCheckResult(
        available=True,
        code="ready",
        message="Native bridge ABI self-check passed.",
        bridge_path=self_check.candidate.bridge_path,
        self_check=self_check,
    )


__all__ = ["NativeBridgeCheckResult", "check_native_bridge"]
