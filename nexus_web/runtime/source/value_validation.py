"""Shared scalar and pair validation for WebWindow declarations."""

from __future__ import annotations

import re
from typing import TypeGuard, cast

from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ..web_limits import WEBUI_MIME_MAX_LENGTH
from .size_limits import MAX_WEB_WINDOW_DIMENSION

_MIME_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


def normalize_web_mime_tuple(value: object, *, label: str) -> tuple[str, ...]:
    """Return a non-empty, de-duplicated tuple of normalized MIME values."""

    if not isinstance(value, tuple) or not value:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            f"web.{label}() accept must be a non-empty tuple.",
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for item in cast(tuple[object, ...], value):
        if not isinstance(item, str):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                f"web.{label}() accept values must be MIME strings.",
            )
        mime = item.split(";", 1)[0].strip().lower()
        if not mime or len(mime) > WEBUI_MIME_MAX_LENGTH or "\0" in mime or not _MIME_RE.fullmatch(mime):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                f"web.{label}() accept value is invalid.",
            )
        if mime in seen:
            continue
        seen.add(mime)
        normalized.append(mime)
    return tuple(normalized)


def validate_web_positive_int(value: object, *, label: str) -> int:
    """Return a positive integer for one public Web declaration field."""

    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"web.{label} must be a positive integer.")
    return value


def validate_integer_dimension(
    value: object,
    *,
    label: str,
    owner: str,
    positive: bool = True,
    maximum: int | None = MAX_WEB_WINDOW_DIMENSION,
) -> int:
    """Return a validated integer dimension."""

    if not isinstance(value, int) or isinstance(value, bool):
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, f"{owner} {label} must be an integer.")
    if positive and value <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, f"{owner} {label} must be a positive integer.")
    if maximum is not None and value > maximum:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            f"{owner} {label} must be at most {maximum} pixels.",
        )
    return value


def validate_integer_pair(value: object, *, label: str, owner: str) -> tuple[int, int]:
    """Return a validated ``(width, height)`` integer pair."""

    if not isinstance(value, tuple):
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, f"{owner} {label} must be a (width, height) pair.")
    values = cast(tuple[object, ...], value)
    if len(values) != 2:
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, f"{owner} {label} must be a (width, height) pair.")
    return (
        validate_integer_dimension(values[0], label=f"{label}[0]", owner=owner),
        validate_integer_dimension(values[1], label=f"{label}[1]", owner=owner),
    )


def validate_float_pair(
    value: object,
    *,
    label: str,
    owner: str,
    minimum: float | None = None,
) -> tuple[float, float]:
    """Return a validated ``(x, y)`` finite-float pair."""

    if not isinstance(value, tuple):
        raise WebSessionError(WebSessionErrorCode.INVALID_WINDOW_PLACEMENT, f"{owner} {label} must be an (x, y) pair.")
    values = cast(tuple[object, ...], value)
    if len(values) != 2:
        raise WebSessionError(WebSessionErrorCode.INVALID_WINDOW_PLACEMENT, f"{owner} {label} must be an (x, y) pair.")
    return (
        validate_finite_float(values[0], label=f"{label}[0]", owner=owner, minimum=minimum),
        validate_finite_float(values[1], label=f"{label}[1]", owner=owner, minimum=minimum),
    )


def validate_finite_float(
    value: object,
    *,
    label: str,
    owner: str,
    minimum: float | None = None,
) -> float:
    """Return a validated finite float."""

    if not is_number(value):
        raise WebSessionError(WebSessionErrorCode.INVALID_WINDOW_PLACEMENT, f"{owner} {label} must be a finite number.")
    try:
        number = float(value)
    except OverflowError as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_WINDOW_PLACEMENT, f"{owner} {label} must be finite.") from exc
    if number != number or number in {float("inf"), float("-inf")}:
        raise WebSessionError(WebSessionErrorCode.INVALID_WINDOW_PLACEMENT, f"{owner} {label} must be finite.")
    if minimum is not None and number < minimum:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            f"{owner} {label} must be at least {minimum:g}.",
        )
    return number


def validate_bool(
    value: object,
    *,
    label: str,
    owner: str,
    error_code: WebSessionErrorCode = WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
) -> bool:
    """Return a validated boolean."""

    if not isinstance(value, bool):
        raise WebSessionError(error_code, f"{owner} {label} must be a boolean.")
    return value


def is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


__all__ = [
    "is_number",
    "normalize_web_mime_tuple",
    "validate_bool",
    "validate_finite_float",
    "validate_float_pair",
    "validate_integer_dimension",
    "validate_integer_pair",
    "validate_web_positive_int",
]
