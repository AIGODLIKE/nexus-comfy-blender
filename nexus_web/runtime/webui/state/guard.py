"""State guard ledger for guarded WebUI actions."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from ..session_identity import connection_identity_matches
from .scheduler_support import require_document_id
from .types import StateSubscription

StateGuardSource = Literal["stateRef", "subscription"]
_MAX_STATE_REFS = 4096


@dataclass(frozen=True, slots=True)
class ValidatedStateGuard:
    """Host-validated source snapshot guard carried by a dangerous action."""

    state_key: str
    canonical_key: str
    query: dict[str, JSONValue]
    member_ids: frozenset[str]
    source: StateGuardSource


@dataclass(frozen=True, slots=True)
class _StateRefRecord:
    token: str
    plugin_id: str
    client_key: str
    surface_id: str
    session_id: str
    document_id: str
    connection_epoch: int
    state_key: str
    canonical_key: str
    query: dict[str, JSONValue]
    member_ids: frozenset[str]
    revision: int


@dataclass(frozen=True, slots=True)
class _StateGuardTokens:
    state_ref: str | None
    subscription_id: str | None


class StateGuardLedger:
    """Own opaque stateRef records and validate dangerous action guards."""

    def __init__(self) -> None:
        self._state_refs: dict[str, _StateRefRecord] = {}
        self._state_ref_revisions: dict[tuple[str, str, str, str, str, str, str, str], int] = {}

    def issue_state_ref(
        self,
        *,
        session: WebSessionInfo,
        state_key: str,
        canonical_key: str,
        query: dict[str, JSONValue],
        member_ids: frozenset[str],
    ) -> str:
        document_id = require_document_id(session)
        token = f"ref_{uuid.uuid4().hex}"
        scope = _state_ref_scope(
            plugin_id=session.plugin_id,
            client_key=session.client_key,
            surface_id=session.surface_id,
            session_id=session.session_id,
            document_id=document_id,
            connection_epoch=session.connection_epoch,
            state_key=state_key,
            canonical_key=canonical_key,
        )
        record = _StateRefRecord(
            token=token,
            plugin_id=session.plugin_id,
            client_key=session.client_key,
            surface_id=session.surface_id,
            session_id=session.session_id,
            document_id=document_id,
            connection_epoch=session.connection_epoch,
            state_key=state_key,
            canonical_key=canonical_key,
            query=dict(query),
            member_ids=member_ids,
            revision=self._state_ref_revisions.get(scope, 1),
        )
        self._state_refs[token] = record
        overflow = len(self._state_refs) - _MAX_STATE_REFS
        if overflow > 0:
            for stale_token in tuple(self._state_refs)[:overflow]:
                self._discard_state_ref_token(stale_token)
        return token

    def validate(
        self,
        *,
        session: WebSessionInfo,
        payload: JSONValue,
        allowed_state_keys: tuple[str, ...],
        subscriptions: Mapping[str, StateSubscription],
    ) -> ValidatedStateGuard:
        if not isinstance(payload, dict):
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action payload must be an object.")
        state_key = _nonempty_string(payload.get("stateKey"), label="stateKey")
        canonical_key = _nonempty_string(payload.get("canonicalKey"), label="canonicalKey")
        if state_key not in allowed_state_keys:
            raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action state guard key is not allowed.")
        tokens = _state_guard_tokens(payload)
        if tokens.state_ref is not None:
            return self._validate_state_ref_guard(
                session=session,
                token=tokens.state_ref,
                state_key=state_key,
                canonical_key=canonical_key,
            )
        if tokens.subscription_id is not None:
            return self._validate_subscription_guard(
                session=session,
                subscriptions=subscriptions,
                subscription_id=tokens.subscription_id,
                state_key=state_key,
                canonical_key=canonical_key,
                snapshot_revision=_snapshot_revision(payload.get("snapshotRevision")),
            )
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action state guard is required.")

    def bump_revisions(self, *, key: str, plugin_id: str | None = None, client_key: str | None = None) -> None:
        for record in tuple(self._state_refs.values()):
            if record.state_key != key:
                continue
            if plugin_id is not None and record.plugin_id != plugin_id:
                continue
            if client_key is not None and record.client_key != client_key:
                continue
            scope = _state_ref_record_scope(record)
            self._state_ref_revisions[scope] = self._state_ref_revisions.get(scope, 1) + 1

    def discard_session(self, session: WebSessionInfo) -> None:
        if not self._state_refs:
            return
        stale_scopes: set[tuple[str, str, str, str, str, str, str, str]] = set()
        for token, record in tuple(self._state_refs.items()):
            if record.session_id != session.session_id or record.surface_id != session.surface_id:
                continue
            stale_scopes.add(_state_ref_record_scope(record))
            self._state_refs.pop(token, None)
        for scope in stale_scopes:
            self._state_ref_revisions.pop(scope, None)

    def discard_client(self, *, plugin_id: str, client_key: str) -> None:
        if not self._state_refs:
            return
        stale_scopes: set[tuple[str, str, str, str, str, str, str, str]] = set()
        for token, record in tuple(self._state_refs.items()):
            if record.plugin_id != plugin_id or record.client_key != client_key:
                continue
            stale_scopes.add(_state_ref_record_scope(record))
            self._state_refs.pop(token, None)
        for scope in stale_scopes:
            self._state_ref_revisions.pop(scope, None)

    def _validate_state_ref_guard(
        self,
        *,
        session: WebSessionInfo,
        token: str,
        state_key: str,
        canonical_key: str,
    ) -> ValidatedStateGuard:
        record = self._state_refs.get(token)
        if record is None:
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action stateRef is not current.")
        if not connection_identity_matches(record, session):
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action stateRef is not current.")
        if record.state_key != state_key or record.canonical_key != canonical_key:
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action stateRef does not match state.")
        scope = _state_ref_record_scope(record)
        if record.revision != self._state_ref_revisions.get(scope, 1):
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action stateRef is stale.")
        return ValidatedStateGuard(
            state_key=record.state_key,
            canonical_key=record.canonical_key,
            query=dict(record.query),
            member_ids=record.member_ids,
            source="stateRef",
        )

    def _validate_subscription_guard(
        self,
        *,
        session: WebSessionInfo,
        subscriptions: Mapping[str, StateSubscription],
        subscription_id: str,
        state_key: str,
        canonical_key: str,
        snapshot_revision: int,
    ) -> ValidatedStateGuard:
        subscription = subscriptions.get(subscription_id)
        if subscription is None:
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action subscription is not current.")
        if not connection_identity_matches(subscription, session):
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action subscription is not current.")
        if subscription.state_key != state_key or subscription.canonical_key != canonical_key:
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action subscription does not match state.")
        if subscription.snapshot_revision != snapshot_revision:
            raise WebUIProtocolError(WebUIErrorCode.RESYNC_REQUIRED, "WebUI action snapshot is stale.")
        return ValidatedStateGuard(
            state_key=subscription.state_key,
            canonical_key=subscription.canonical_key,
            query=dict(subscription.query),
            member_ids=subscription.guard_member_ids,
            source="subscription",
        )

    def _discard_state_ref_token(self, token: str) -> None:
        record = self._state_refs.pop(token, None)
        if record is None:
            return
        scope = _state_ref_record_scope(record)
        if not any(_state_ref_record_scope(current) == scope for current in self._state_refs.values()):
            self._state_ref_revisions.pop(scope, None)


def _nonempty_string(value: JSONValue | None, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI action {label} must be a non-empty string.")
    return value


def _state_guard_tokens(payload: Mapping[str, JSONValue]) -> _StateGuardTokens:
    state_ref = _optional_nonempty_string(payload.get("stateRef"), label="stateRef")
    subscription_id = _optional_nonempty_string(payload.get("subscriptionId"), label="subscriptionId")
    if state_ref is not None and subscription_id is not None:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI action state guard source is ambiguous.")
    return _StateGuardTokens(state_ref=state_ref, subscription_id=subscription_id)


def _optional_nonempty_string(value: JSONValue | None, *, label: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and value:
        return value
    raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI action {label} must be a non-empty string.")


def _snapshot_revision(value: JSONValue | None) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise WebUIProtocolError(
        WebUIErrorCode.INVALID_PARAMS,
        "WebUI action snapshotRevision must be a positive integer.",
    )


def _state_ref_scope(
    *,
    plugin_id: str,
    client_key: str,
    surface_id: str,
    session_id: str,
    document_id: str,
    connection_epoch: int,
    state_key: str,
    canonical_key: str,
) -> tuple[str, str, str, str, str, str, str, str]:
    return (
        plugin_id,
        client_key,
        surface_id,
        session_id,
        document_id,
        str(connection_epoch),
        state_key,
        canonical_key,
    )


def _state_ref_record_scope(record: _StateRefRecord) -> tuple[str, str, str, str, str, str, str, str]:
    return (
        record.plugin_id,
        record.client_key,
        record.surface_id,
        record.session_id,
        record.document_id,
        str(record.connection_epoch),
        record.state_key,
        record.canonical_key,
    )


__all__ = [
    "StateGuardLedger",
    "StateGuardSource",
    "ValidatedStateGuard",
]
