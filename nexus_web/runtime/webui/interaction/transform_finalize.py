"""Commit and cancel helpers for transform interaction transactions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ....contracts.json import JSONValue
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from .transform_backend import (
    InteractionTransformCommitResult,
    InteractionTransformPreviewError,
    InteractionTransformPreviewValue,
    InteractionTransformRotationBaseline,
)
from .transform_payload import InteractionTransformEndPayload


class InteractionTransformTargetRecord(Protocol):
    @property
    def target_id(self) -> str: ...

    @property
    def property_path(self) -> str: ...

    @property
    def baseline(self) -> tuple[float, float, float]: ...

    @property
    def rotation_baseline(self) -> InteractionTransformRotationBaseline | None: ...


@dataclass(frozen=True, slots=True)
class InteractionTransformFinalValues:
    values: tuple[InteractionTransformPreviewValue, ...]
    seq: int


@dataclass(frozen=True, slots=True)
class InteractionTransformWriteSummary:
    error_count: int
    last_error_code: str | None


def final_values_from_end_payload(
    payload: InteractionTransformEndPayload,
    targets: tuple[InteractionTransformTargetRecord, ...],
) -> InteractionTransformFinalValues:
    target_keys = {(target.target_id, target.property_path) for target in targets}
    updates_by_key = {(update.target_id, update.property_path): update for update in payload.updates}
    if set(updates_by_key) != target_keys:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            "WebUI interaction final values must cover every active target.",
        )
    values = tuple(
        InteractionTransformPreviewValue(
            target_id=target.target_id,
            property_path=target.property_path,
            value=updates_by_key[(target.target_id, target.property_path)].value,
            rotation_baseline=target.rotation_baseline,
        )
        for target in targets
    )
    return InteractionTransformFinalValues(values=values, seq=payload.seq)


def baseline_values_from_targets(
    targets: tuple[InteractionTransformTargetRecord, ...],
) -> tuple[InteractionTransformPreviewValue, ...]:
    return tuple(
        InteractionTransformPreviewValue(
            target_id=target.target_id,
            property_path=target.property_path,
            value=target.baseline,
            rotation_baseline=target.rotation_baseline,
        )
        for target in targets
    )


def write_summary(errors: tuple[InteractionTransformPreviewError, ...]) -> InteractionTransformWriteSummary:
    last_error = errors[-1].code if errors else None
    return InteractionTransformWriteSummary(error_count=len(errors), last_error_code=last_error)


def finalize_result(
    *,
    action: str,
    interaction_id: str,
    target_count: int,
    preview_error_count: int,
    last_preview_error_code: str | None,
    write_errors: tuple[InteractionTransformPreviewError, ...],
    commit_result: InteractionTransformCommitResult | None = None,
) -> dict[str, JSONValue]:
    summary = write_summary(write_errors)
    result: dict[str, JSONValue] = {
        "interactionId": interaction_id,
        "action": action,
        "targetCount": target_count,
        "previewErrors": preview_error_count,
        "writeErrors": summary.error_count,
    }
    if last_preview_error_code is not None:
        result["lastPreviewErrorCode"] = last_preview_error_code
    if summary.last_error_code is not None:
        result["lastWriteErrorCode"] = summary.last_error_code
    if commit_result is not None:
        result["undoPushed"] = commit_result.undo_pushed
        if commit_result.undo_error_code is not None:
            result["undoErrorCode"] = commit_result.undo_error_code
    return result


__all__ = [
    "InteractionTransformFinalValues",
    "InteractionTransformTargetRecord",
    "InteractionTransformWriteSummary",
    "baseline_values_from_targets",
    "final_values_from_end_payload",
    "finalize_result",
    "write_summary",
]
