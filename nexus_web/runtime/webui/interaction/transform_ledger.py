"""Ledger records and key helpers for transform interaction transactions."""

from __future__ import annotations

from dataclasses import dataclass, field

from ....contracts.session import WebSessionInfo
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from .transform_backend import (
    InteractionTransformBaseline,
    InteractionTransformRotationBaseline,
    InteractionTransformTargetSpec,
)


def new_latest_seq_map() -> dict[str, int]:
    return {}


def new_transaction_map() -> dict[str, InteractionTransformTransaction]:
    return {}


def new_lock_map() -> dict[tuple[str, str], str]:
    return {}


def new_latest_value_map() -> dict[str, InteractionTransformLatestValue]:
    return {}


@dataclass(frozen=True, slots=True)
class InteractionTransformTarget:
    target_id: str
    property_path: str
    baseline: tuple[float, float, float]
    rotation_baseline: InteractionTransformRotationBaseline | None = None


@dataclass(frozen=True, slots=True)
class InteractionTransformLatestValue:
    transaction_key: str
    target_id: str
    property_path: str
    value: tuple[float, float, float]
    seq: int
    page_timestamp_ms: float


@dataclass(slots=True)
class InteractionTransformTransaction:
    plugin_id: str
    client_key: str
    surface_id: str
    session_id: str
    document_id: str
    window_key: str
    connection_epoch: int
    interaction_id: str
    operation_key: str
    targets: tuple[InteractionTransformTarget, ...]
    last_activity_monotonic: float
    latest_seq_by_key: dict[str, int] = field(default_factory=new_latest_seq_map)
    preview_error_count: int = 0
    last_preview_error_code: str | None = None


def targets_from_baselines(
    specs: tuple[InteractionTransformTargetSpec, ...],
    baselines: tuple[InteractionTransformBaseline, ...],
) -> tuple[InteractionTransformTarget, ...]:
    by_key = {(baseline.target_id, baseline.property_path): baseline for baseline in baselines}
    targets: list[InteractionTransformTarget] = []
    for spec in specs:
        baseline = by_key.get((spec.target_id, spec.property_path))
        if baseline is None:
            raise WebUIProtocolError(WebUIErrorCode.STATE_NOT_FOUND, "WebUI interaction target is not available.")
        targets.append(
            InteractionTransformTarget(
                target_id=spec.target_id,
                property_path=spec.property_path,
                baseline=baseline.value,
                rotation_baseline=baseline.rotation_baseline,
            )
        )
    return tuple(targets)


def transaction_key(*, session: WebSessionInfo, interaction_id: str) -> str:
    return "\0".join(
        (session.plugin_id, session.client_key, session.session_id, session.document_id or "", interaction_id)
    )


def coalesce_key(transaction: InteractionTransformTransaction, *, target_id: str, property_path: str) -> str:
    return "\0".join(
        (
            transaction.session_id,
            transaction.document_id,
            transaction.client_key,
            transaction.operation_key,
            target_id,
            property_path,
        )
    )


def final_seq_is_stale(transaction: InteractionTransformTransaction, *, seq: int) -> bool:
    for target in transaction.targets:
        latest_key = coalesce_key(transaction, target_id=target.target_id, property_path=target.property_path)
        if seq < transaction.latest_seq_by_key.get(latest_key, -1):
            return True
    return False


__all__ = [
    "InteractionTransformLatestValue",
    "InteractionTransformTarget",
    "InteractionTransformTransaction",
    "coalesce_key",
    "final_seq_is_stale",
    "new_latest_value_map",
    "new_lock_map",
    "new_transaction_map",
    "targets_from_baselines",
    "transaction_key",
]
