"""Plugin action guard helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import cast

from ....contracts.json import JSONValue
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from ..state.guard import ValidatedStateGuard
from ..state.query import validate_plugin_state_key

StateGuardValidator = Callable[[JSONValue, tuple[str, ...]], ValidatedStateGuard]


def validate_state_guard_keys(keys: tuple[str, ...]) -> tuple[str, ...]:
    """Validate plugin action state guard declarations."""

    normalized: list[str] = []
    for raw_key in keys:
        try:
            value = validate_plugin_state_key(raw_key)
        except WebUIProtocolError as exc:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action state guard key is invalid.") from exc
        normalized.append(value)
    return tuple(dict.fromkeys(normalized))


def validate_plugin_action_guard(
    *,
    payload: JSONValue,
    allowed_state_keys: tuple[str, ...],
    validate_state_guard: StateGuardValidator | None,
    require_guarded_target: bool = False,
) -> ValidatedStateGuard | None:
    """Validate the state guard for actions that declare guarded state keys."""

    if not allowed_state_keys:
        return None
    if validate_state_guard is None:
        raise WebUIProtocolError(WebUIErrorCode.INTERNAL_ERROR, "WebUI action state guard validator is unavailable.")
    state_guard = validate_state_guard(payload, allowed_state_keys)
    if require_guarded_target:
        _validate_payload_targets_in_guard(payload, state_guard)
    return state_guard


def _validate_payload_targets_in_guard(payload: JSONValue, state_guard: ValidatedStateGuard) -> None:
    target_ids = _payload_guard_target_ids(payload)
    if not target_ids:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS,
            "WebUI resource write action target guard is required.",
        )
    missing = tuple(target_id for target_id in sorted(target_ids) if target_id not in state_guard.member_ids)
    if missing:
        raise WebUIProtocolError(
            WebUIErrorCode.RESYNC_REQUIRED,
            "WebUI resource write action target is not current.",
        )


def _payload_guard_target_ids(payload: JSONValue) -> frozenset[str]:
    if not isinstance(payload, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action payload must be an object.")
    target_ids: set[str] = set()
    if "targetId" in payload:
        target_ids.add(_required_target_id(payload.get("targetId"), label="targetId"))
    if "targetIds" in payload:
        target_ids.update(_required_target_ids(payload.get("targetIds"), label="targetIds"))
    target_ref = payload.get("targetRef")
    if target_ref is not None:
        if not isinstance(target_ref, dict):
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action targetRef must be an object.")
        target_ids.update(_target_ids_from_ref(target_ref))
    return frozenset(target_ids)


def _target_ids_from_ref(target_ref: Mapping[str, JSONValue]) -> set[str]:
    target_ids: set[str] = set()
    if "id" in target_ref:
        target_ids.add(_required_target_id(target_ref.get("id"), label="targetRef.id"))
    if "ids" in target_ref:
        target_ids.update(_required_target_ids(target_ref.get("ids"), label="targetRef.ids"))
    return target_ids


def _required_target_id(value: object, *, label: str) -> str:
    if isinstance(value, str) and value:
        return value
    raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI action {label} must be a non-empty string.")


def _required_target_ids(value: object, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS, f"WebUI action {label} must be a non-empty string array."
        )
    result = [_required_target_id(item, label=label) for item in cast(list[object], value)]
    return tuple(dict.fromkeys(result))


__all__ = [
    "StateGuardValidator",
    "validate_plugin_action_guard",
    "validate_state_guard_keys",
]
