"""Resolve Blender Area targets for target-aware Web window opens."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .contracts.errors import WebSessionError, WebSessionErrorCode
from .contracts.window import WebAreaTarget
from .public import WebAreaSummary

if TYPE_CHECKING:
    from .host import WebHostAreaKey, WebHostPlacementRect


@dataclass(frozen=True, slots=True)
class WebResolvedArea:
    """Resolved internal target for one area-aware open instance."""

    logical_window_key: str
    window_key: str
    area_key: WebHostAreaKey
    container_rect: WebHostPlacementRect
    target_index: int
    target: WebAreaSummary


def validate_area_target(target: WebAreaTarget) -> None:
    """Validate the public target declaration before resolving Blender state."""

    if target.scope not in {"current", "same_type"}:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "WebWindow target scope must be 'current' or 'same_type'.",
        )
    if target.existing not in {"error", "reuse"}:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "WebWindow target existing policy must be 'error' or 'reuse'.",
        )
    for label, value in (
        ("area_type", target.area_type),
        ("space_type", target.space_type),
        ("tree_type", target.tree_type),
    ):
        _validate_target_filter(label=label, value=value)


def _validate_target_filter(*, label: str, value: object | None) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            f"WebWindow target {label} must be a string when provided.",
        )
    if not value or "\0" in value:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            f"WebWindow target {label} must be non-empty and must not contain NUL.",
        )


def resolve_area_targets(*, logical_window_key: str, target: WebAreaTarget) -> tuple[WebResolvedArea, ...]:
    from .backend import list_area_candidates
    from .host import WebHostAreaKey, WebHostPlacementRect

    candidates = list_area_candidates()
    filters = _area_target_filters(candidates, target=target)
    matched = tuple(candidate for candidate in candidates if _candidate_matches(candidate, filters=filters))
    if target.scope == "current":
        matched = tuple(candidate for candidate in matched if candidate.is_current)
    if not matched:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "WebWindow target did not match any bindable Blender Area.",
        )
    resolved: list[WebResolvedArea] = []
    for index, candidate in enumerate(matched):
        window_key = (
            logical_window_key
            if target.scope == "current"
            else _area_instance_window_key(logical_window_key=logical_window_key, candidate=candidate)
        )
        resolved.append(
            WebResolvedArea(
                logical_window_key=logical_window_key,
                window_key=window_key,
                area_key=WebHostAreaKey(
                    window_pointer=candidate.window_pointer,
                    area_pointer=candidate.area_pointer,
                ),
                container_rect=WebHostPlacementRect(
                    x=0.0,
                    y=0.0,
                    width=float(candidate.window_region.width),
                    height=float(candidate.window_region.height),
                ),
                target_index=index,
                target=WebAreaSummary(
                    area_type=candidate.area_type,
                    space_type=candidate.space_type,
                    tree_type=candidate.tree_type,
                    is_current=candidate.is_current,
                ),
            )
        )
    _ensure_unique_resolved_window_keys(resolved)
    return tuple(resolved)


def _area_target_filters(candidates: tuple[object, ...], *, target: WebAreaTarget) -> WebAreaSummary:
    current = _current_candidate(candidates)
    if target.scope == "same_type" and current is None and _target_has_no_filter(target):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "WebWindow same_type target needs a current Area or an explicit filter.",
        )
    return WebAreaSummary(
        area_type=target.area_type if target.area_type is not None else _candidate_area_type(current, target=target),
        space_type=target.space_type
        if target.space_type is not None
        else _candidate_space_type(current, target=target),
        tree_type=target.tree_type if target.tree_type is not None else _candidate_tree_type(current, target=target),
        is_current=False,
    )


def _candidate_matches(candidate: object, *, filters: WebAreaSummary) -> bool:
    return (
        _matches_filter(getattr(candidate, "area_type", None), filters.area_type)
        and _matches_filter(getattr(candidate, "space_type", None), filters.space_type)
        and _matches_filter(getattr(candidate, "tree_type", None), filters.tree_type)
    )


def _matches_filter(value: object, expected: str | None) -> bool:
    return expected is None or value == expected


def _current_candidate(candidates: tuple[object, ...]) -> object | None:
    for candidate in candidates:
        if bool(getattr(candidate, "is_current", False)):
            return candidate
    return None


def _target_has_no_filter(target: WebAreaTarget) -> bool:
    return target.area_type is None and target.space_type is None and target.tree_type is None


def _candidate_area_type(candidate: object | None, *, target: WebAreaTarget) -> str | None:
    if target.scope != "same_type" or candidate is None:
        return None
    value = getattr(candidate, "area_type", None)
    return value if isinstance(value, str) else None


def _candidate_space_type(candidate: object | None, *, target: WebAreaTarget) -> str | None:
    if target.scope != "same_type" or candidate is None:
        return None
    value = getattr(candidate, "space_type", None)
    return value if isinstance(value, str) else None


def _candidate_tree_type(candidate: object | None, *, target: WebAreaTarget) -> str | None:
    if target.scope != "same_type" or candidate is None:
        return None
    value = getattr(candidate, "tree_type", None)
    return value if isinstance(value, str) else None


def _area_instance_window_key(*, logical_window_key: str, candidate: object) -> str:
    window_pointer = _area_pointer_fragment(getattr(candidate, "window_pointer", 0))
    area_pointer = _area_pointer_fragment(getattr(candidate, "area_pointer", 0))
    return f"{logical_window_key}#area-{window_pointer}-{area_pointer}"


def _area_pointer_fragment(value: object) -> str:
    return f"{value:x}" if isinstance(value, int) and value > 0 else "0"


def _ensure_unique_resolved_window_keys(resolved: list[WebResolvedArea]) -> None:
    seen: set[str] = set()
    for item in resolved:
        if item.window_key in seen:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WINDOW_KEY,
                f"WebWindow target generated a duplicate key: {item.window_key}.",
            )
        seen.add(item.window_key)
