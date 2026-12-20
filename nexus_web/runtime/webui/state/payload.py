"""Host message payload helpers for WebUI state subscriptions."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import cast

from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ..host_message import CHANNEL_STATE, HostMessage, encode_host_message
from ..protocol import WebUIResponse, WebUIStateRequest, encode_response, success_response
from ..protocol_base import WEBUI_MAX_JSON_BYTES, WebUIErrorCode, WebUIProtocolError
from .provider_context import StateProviderContext
from .registry import canonicalize_state_query, get_state_snapshot
from .types import StateSnapshotResult, StateSubscription

_MAX_ENCODED_HOST_MESSAGE_BYTES = ((WEBUI_MAX_JSON_BYTES + 2) // 3) * 4
_STATE_REF_PLACEHOLDER = "ref_" + ("0" * 32)
IssueStateRef = Callable[[str, dict[str, JSONValue], frozenset[str]], str]


def snapshot_or_error_message(subscription: StateSubscription, *, is_current: Callable[[], bool]) -> HostMessage | None:
    """Build a state message while its subscription still owns the request."""

    try:
        snapshot = _snapshot_for_subscription(subscription, query=subscription.query)
    except WebUIProtocolError as exc:
        return state_error_message(subscription, code=exc.code, message=exc.message) if is_current() else None
    if not is_current():
        return None
    message = snapshot_message(subscription=subscription, snapshot=snapshot.snapshot)
    if _message_fits(message):
        return message
    for narrowed_query in narrow_state_queries(subscription.query):
        try:
            narrowed_snapshot = _snapshot_for_subscription(subscription, query=narrowed_query)
        except WebUIProtocolError:
            if not is_current():
                return None
            continue
        if not is_current():
            return None
        narrowed_payload = dict(narrowed_snapshot.snapshot)
        narrowed_payload["truncated"] = True
        narrowed_message = snapshot_message(subscription=subscription, snapshot=narrowed_payload)
        if _message_fits(narrowed_message):
            return narrowed_message
    return state_error_message(
        subscription,
        code=WebUIErrorCode.RESYNC_REQUIRED,
        message="WebUI state snapshot exceeds the single-message payload limit.",
    )


def state_get_response(
    *,
    key: str,
    request: WebUIStateRequest,
    session: WebSessionInfo,
    origin: str,
    issue_state_ref: IssueStateRef | None = None,
) -> WebUIResponse:
    """Return a size-safe state.get response."""

    canonical = canonicalize_state_query(
        key,
        request.query,
        plugin_id=session.plugin_id,
        client_key=session.client_key,
    )
    response = _state_get_response_from_query(
        key=key,
        request=request,
        session=session,
        origin=origin,
        query=canonical.query,
        truncated=False,
    )
    final_response = _state_get_response_with_state_ref(
        response, query=canonical.query, issue_state_ref=issue_state_ref
    )
    if final_response is not None:
        return final_response
    for narrowed_query in narrow_state_queries(canonical.query):
        narrowed = _state_get_response_from_query(
            key=key,
            request=request,
            session=session,
            origin=origin,
            query=narrowed_query,
            truncated=True,
        )
        final_narrowed = _state_get_response_with_state_ref(
            narrowed,
            query=narrowed_query,
            issue_state_ref=issue_state_ref,
        )
        if final_narrowed is not None:
            return final_narrowed
    raise WebUIProtocolError(
        WebUIErrorCode.PAYLOAD_TOO_LARGE,
        "WebUI state snapshot exceeds the single-message payload limit.",
    )


def snapshot_message(
    *,
    subscription: StateSubscription,
    snapshot: dict[str, JSONValue],
) -> HostMessage:
    """Return one state.snapshot host message."""

    return HostMessage(
        channel=CHANNEL_STATE,
        kind="state.snapshot",
        session_id=subscription.session_id,
        document_id=subscription.document_id,
        payload={
            "subscriptionId": subscription.subscription_id,
            "canonicalKey": subscription.canonical_key,
            "connectionEpoch": subscription.connection_epoch,
            "snapshot": snapshot,
        },
    )


def state_error_message(
    subscription: StateSubscription,
    *,
    code: WebUIErrorCode,
    message: str,
) -> HostMessage:
    """Return one state.error host message."""

    return HostMessage(
        channel=CHANNEL_STATE,
        kind="state.error",
        session_id=subscription.session_id,
        document_id=subscription.document_id,
        payload={
            "subscriptionId": subscription.subscription_id,
            "canonicalKey": subscription.canonical_key,
            "connectionEpoch": subscription.connection_epoch,
            "error": {"code": code.value, "message": message},
        },
    )


def state_error_from_message(message: HostMessage) -> tuple[WebUIErrorCode, str] | None:
    """Return the structured error carried by one state.error host message."""

    if message.kind != "state.error":
        return None
    payload = message.payload
    if not isinstance(payload, dict):
        return (WebUIErrorCode.INTERNAL_ERROR, "WebUI state subscription failed.")
    error = payload.get("error")
    if not isinstance(error, dict):
        return (WebUIErrorCode.INTERNAL_ERROR, "WebUI state subscription failed.")
    raw_code = error.get("code")
    raw_message = error.get("message")
    code = WebUIErrorCode.INTERNAL_ERROR
    if isinstance(raw_code, str):
        try:
            code = WebUIErrorCode(raw_code)
        except ValueError:
            code = WebUIErrorCode.INTERNAL_ERROR
    message_text = raw_message if isinstance(raw_message, str) and raw_message else "WebUI state subscription failed."
    return (code, message_text)


def _state_get_response_from_query(
    *,
    key: str,
    request: WebUIStateRequest,
    session: WebSessionInfo,
    origin: str,
    query: dict[str, JSONValue],
    truncated: bool,
) -> WebUIResponse:
    snapshot = get_state_snapshot(
        key,
        query,
        plugin_id=session.plugin_id,
        client_key=session.client_key,
        origin=origin,
        window_key=session.window_key,
        provider_context=_provider_context_for_session(session),
    )
    payload = dict(snapshot.snapshot)
    if truncated:
        payload["truncated"] = True
    result: dict[str, JSONValue] = {
        "canonicalKey": snapshot.canonical_key,
        "snapshot": payload,
    }
    return success_response(
        request_id=request.request_id,
        session_id=session.session_id,
        document_id=request.document_id,
        channel="state",
        method=request.method,
        result=result,
    )


def _state_get_response_with_state_ref(
    response: WebUIResponse,
    *,
    query: dict[str, JSONValue],
    issue_state_ref: IssueStateRef | None,
) -> WebUIResponse | None:
    if issue_state_ref is None:
        return response if _response_fits(response) else None
    probe = _response_with_state_ref(response, _STATE_REF_PLACEHOLDER)
    if not _response_fits(probe):
        return None
    result = cast(dict[str, JSONValue], response.result)
    canonical_key = cast(str, result["canonicalKey"])
    snapshot = cast(dict[str, JSONValue], result["snapshot"])
    state_ref = issue_state_ref(canonical_key, query, state_guard_member_ids(snapshot))
    return _response_with_state_ref(response, state_ref)


def _response_with_state_ref(response: WebUIResponse, state_ref: str) -> WebUIResponse:
    result = dict(cast(dict[str, JSONValue], response.result))
    result["stateRef"] = state_ref
    return replace(response, result=result)


def state_guard_member_ids(snapshot: dict[str, JSONValue]) -> frozenset[str]:
    """Return object-style member ids carried by one projected state snapshot."""

    ids = _string_ids(snapshot.get("ids"))
    item = snapshot.get("item")
    if isinstance(item, dict):
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            ids.add(item_id)
        ids.update(_string_ids(item.get("ids")))
        ids.update(_ids_from_items(item.get("items")))
    ids.update(_ids_from_items(snapshot.get("items")))
    return frozenset(ids)


def snapshot_content_fingerprint(message: HostMessage) -> str | None:
    """Stable fingerprint of a snapshot message's projected content.

    ``snapshotRevision`` is excluded on purpose: the fingerprint answers
    "did the projection change", which is what gates advancing the outward
    revision of a subscription.
    """

    payload = message.payload
    if not isinstance(payload, dict):
        return None
    snapshot = payload.get("snapshot")
    if not isinstance(snapshot, dict):
        return None
    content = {key: value for key, value in snapshot.items() if key != "snapshotRevision"}
    return json.dumps(content, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def subscription_with_snapshot_guard(
    subscription: StateSubscription,
    message: HostMessage,
    *,
    update_fingerprint: bool = True,
) -> StateSubscription:
    payload = message.payload
    snapshot: dict[str, JSONValue] = {}
    if isinstance(payload, dict):
        raw_snapshot = payload.get("snapshot")
        if isinstance(raw_snapshot, dict):
            snapshot = raw_snapshot
    # Ref-count replays recompute the projection for a late subscriber without
    # pushing a canonical update; they must not update the fingerprint or the
    # pending dirty flush would be skipped as "unchanged".
    fingerprint = snapshot_content_fingerprint(message) if update_fingerprint else subscription.last_pushed_fingerprint
    return replace(
        subscription,
        allow_missing_result=True,
        guard_member_ids=state_guard_member_ids(snapshot),
        last_pushed_fingerprint=fingerprint,
    )


def _string_ids(value: JSONValue | None) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {item for item in value if isinstance(item, str) and item}


def _ids_from_items(value: JSONValue | None) -> set[str]:
    if not isinstance(value, list):
        return set()
    ids: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            ids.add(item_id)
    return ids


def _response_fits(response: WebUIResponse) -> bool:
    try:
        encode_response(response)
    except WebUIProtocolError:
        return False
    return True


def _snapshot_for_subscription(subscription: StateSubscription, *, query: dict[str, JSONValue]) -> StateSnapshotResult:
    return get_state_snapshot(
        subscription.state_key,
        query,
        plugin_id=subscription.plugin_id,
        client_key=subscription.client_key,
        origin=subscription.origin,
        window_key=subscription.window_key,
        snapshot_revision=subscription.snapshot_revision,
        allow_missing_result=subscription.allow_missing_result,
        provider_context=_provider_context_for_subscription(subscription),
    )


def _provider_context_for_session(session: WebSessionInfo) -> StateProviderContext:
    document_id = session.document_id or ""
    return StateProviderContext(
        plugin_id=session.plugin_id,
        client_key=session.client_key,
        window_key=session.window_key,
        session_id=session.session_id,
        surface_id=session.surface_id,
        document_id=document_id,
        connection_epoch=session.connection_epoch,
    )


def _provider_context_for_subscription(subscription: StateSubscription) -> StateProviderContext:
    return StateProviderContext(
        plugin_id=subscription.plugin_id,
        client_key=subscription.client_key,
        window_key=subscription.window_key,
        session_id=subscription.session_id,
        surface_id=subscription.surface_id,
        document_id=subscription.document_id,
        connection_epoch=subscription.connection_epoch,
    )


def _message_fits(message: HostMessage) -> bool:
    try:
        encoded = encode_host_message(message)
    except WebUIProtocolError:
        return False
    return len(encoded.encode("ascii")) <= _MAX_ENCODED_HOST_MESSAGE_BYTES


def narrow_state_queries(query: dict[str, JSONValue]) -> tuple[dict[str, JSONValue], ...]:
    attempts: list[dict[str, JSONValue]] = []
    fields = query.get("fields")
    limit = query.get("limit")
    if isinstance(fields, list) and len(fields) > 1:
        narrowed = dict(query)
        narrowed["fields"] = [fields[0]]
        attempts.append(narrowed)
    if isinstance(limit, int) and limit > 1:
        next_limit = max(1, limit // 2)
        while next_limit >= 1:
            narrowed = dict(query)
            narrowed["limit"] = next_limit
            attempts.append(narrowed)
            if next_limit == 1:
                break
            next_limit = max(1, next_limit // 2)
    if isinstance(fields, list) and len(fields) > 1 and isinstance(limit, int) and limit > 1:
        narrowed = dict(query)
        narrowed["fields"] = [fields[0]]
        narrowed["limit"] = 1
        attempts.append(narrowed)
    return tuple(attempts)


__all__ = [
    "narrow_state_queries",
    "snapshot_content_fingerprint",
    "snapshot_message",
    "snapshot_or_error_message",
    "state_error_from_message",
    "state_error_message",
    "state_get_response",
    "state_guard_member_ids",
    "subscription_with_snapshot_guard",
]
