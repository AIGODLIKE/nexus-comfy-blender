"""Exponential preview smoothing between arrival goals and applied values.

Arrival, apply beat and viewport refresh run on unsynchronized clocks, so
applying raw arrivals per beat yields hold-then-jump judder. Easing every beat
toward the newest goal converts that phase jitter into evenly sized steps;
commit/cancel bypass smoothing entirely and write exact values.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .transform_backend import InteractionTransformPreviewValue, InteractionTransformRotationBaseline
from .transform_ledger import (
    InteractionTransformLatestValue,
    InteractionTransformTarget,
    InteractionTransformTransaction,
)


@dataclass(slots=True)
class InteractionTransformSmoothingState:
    """Per-target smoothing lane between arrival goals and applied values.

    ``current`` is the value last written to Blender, ``goal`` the newest
    arrival. Each preview beat eases current toward goal so unsynchronized
    arrival/beat/refresh clocks produce evenly sized steps instead of
    hold-then-jump judder.
    """

    transaction_key: str
    target_id: str
    property_path: str
    current: tuple[float, float, float]
    goal: tuple[float, float, float]
    rotation_baseline: InteractionTransformRotationBaseline | None = None


def new_smoothing_map() -> dict[str, InteractionTransformSmoothingState]:
    return {}


# Below this residual the eased value snaps onto the goal: 1e-4 Blender units /
# radians / scale factor sits far under anything visible, and snapping ends the
# write tail instead of chasing float dust forever.
PREVIEW_SMOOTHING_EPSILON = 1e-4
# Beats delayed past this (heavy scene, stalled main loop) apply the goal in one
# step; easing across a huge dt would read as rubber-banding, not smoothness.
PREVIEW_SMOOTHING_MAX_DT_SECONDS = 0.1


def ingest_smoothing_goals(
    *,
    latest_values: dict[str, InteractionTransformLatestValue],
    transactions: dict[str, InteractionTransformTransaction],
    smoothing: dict[str, InteractionTransformSmoothingState],
) -> None:
    """Fold the newest arrivals into per-target goals and drain the slots."""

    for latest_key, latest in latest_values.items():
        transaction = transactions.get(latest.transaction_key)
        if transaction is None:
            continue
        state = smoothing.get(latest_key)
        if state is None:
            # Seed the eased value from the begin-time baseline so the very
            # first preview ramps away from the object's real value.
            target = _transaction_target(transaction, latest)
            smoothing[latest_key] = InteractionTransformSmoothingState(
                transaction_key=latest.transaction_key,
                target_id=latest.target_id,
                property_path=latest.property_path,
                current=target.baseline if target is not None else latest.value,
                goal=latest.value,
                rotation_baseline=target.rotation_baseline if target is not None else None,
            )
            continue
        state.goal = latest.value
    latest_values.clear()


def step_smoothing_values(
    *,
    smoothing: dict[str, InteractionTransformSmoothingState],
    transactions: dict[str, InteractionTransformTransaction],
    alpha: float,
) -> tuple[
    tuple[InteractionTransformPreviewValue, ...],
    dict[tuple[str, str], InteractionTransformSmoothingState],
]:
    """Advance every unconverged lane one eased step and collect the writes."""

    values: list[InteractionTransformPreviewValue] = []
    values_by_target: dict[tuple[str, str], InteractionTransformSmoothingState] = {}
    for latest_key, state in tuple(smoothing.items()):
        if state.transaction_key not in transactions:
            smoothing.pop(latest_key, None)
            continue
        if state.current == state.goal:
            continue
        stepped = tuple(
            current + (goal - current) * alpha for current, goal in zip(state.current, state.goal, strict=True)
        )
        if max(abs(goal - value) for value, goal in zip(stepped, state.goal, strict=True)) <= PREVIEW_SMOOTHING_EPSILON:
            stepped = state.goal
        state.current = (stepped[0], stepped[1], stepped[2])
        values.append(
            InteractionTransformPreviewValue(
                target_id=state.target_id,
                property_path=state.property_path,
                value=state.current,
                rotation_baseline=state.rotation_baseline,
            )
        )
        values_by_target[(state.target_id, state.property_path)] = state
    return tuple(values), values_by_target


def smoothing_alpha(
    *,
    tau_seconds: float,
    elapsed_seconds: float | None,
    interval_seconds: float,
) -> float:
    """Return the per-beat easing factor for the elapsed wall time."""

    if tau_seconds <= 0.0:
        return 1.0
    elapsed = interval_seconds if elapsed_seconds is None else elapsed_seconds
    # Beats are timer-driven and cannot legitimately arrive faster than the
    # configured interval; clamp clock artifacts so easing always advances.
    elapsed = min(max(elapsed, interval_seconds * 0.5), PREVIEW_SMOOTHING_MAX_DT_SECONDS)
    return 1.0 - math.exp(-elapsed / tau_seconds)


def _transaction_target(
    transaction: InteractionTransformTransaction,
    latest: InteractionTransformLatestValue,
) -> InteractionTransformTarget | None:
    for target in transaction.targets:
        if target.target_id == latest.target_id and target.property_path == latest.property_path:
            return target
    return None


__all__ = [
    "PREVIEW_SMOOTHING_EPSILON",
    "PREVIEW_SMOOTHING_MAX_DT_SECONDS",
    "InteractionTransformSmoothingState",
    "ingest_smoothing_goals",
    "new_smoothing_map",
    "smoothing_alpha",
    "step_smoothing_values",
]
