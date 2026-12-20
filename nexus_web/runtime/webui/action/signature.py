"""Plugin action handler signature diagnostics."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from inspect import Parameter

from ....contracts.errors import ignore_exception


def validate_action_handler_signature(name: str, handler: Callable[..., object]) -> None:
    """Best-effort action handler signature check."""

    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return
    try:
        sig.bind("payload", "context")
    except TypeError as exc:
        if any(p.kind in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD) for p in sig.parameters.values()):
            return
        ignore_exception(
            "WebUIBridge",
            exc,
            (
                f"action handler {name!r} signature does not accept "
                f"(payload, context); handler call will fail at dispatch time"
            ),
            throttle_key=(f"WebUIBridge:handler_signature:{name}:{type(exc).__name__}"),
        )


__all__ = ["validate_action_handler_signature"]
