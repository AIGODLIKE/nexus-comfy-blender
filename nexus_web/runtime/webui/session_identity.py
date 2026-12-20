"""Shared identity rules for WebUI documents and connections."""

from __future__ import annotations

from typing import Protocol

from ...contracts.session import WebSessionInfo, WebSessionStatus

_MESSAGE_BLOCKED_SESSION_STATUSES: frozenset[WebSessionStatus] = frozenset(
    {WebSessionStatus.HIDDEN, WebSessionStatus.CLOSED, WebSessionStatus.ERROR}
)


class _DocumentRequestLike(Protocol):
    @property
    def session_id(self) -> str: ...

    @property
    def document_id(self) -> str: ...


class _DocumentIdentityLike(Protocol):
    @property
    def plugin_id(self) -> str: ...

    @property
    def client_key(self) -> str: ...

    @property
    def surface_id(self) -> str: ...

    @property
    def session_id(self) -> str: ...

    @property
    def document_id(self) -> str | None: ...


class _ConnectionIdentityLike(_DocumentIdentityLike, Protocol):
    @property
    def connection_epoch(self) -> int: ...


def current_document_id_for_request(*, session: WebSessionInfo, request: _DocumentRequestLike) -> str | None:
    """Return the current document id when the request targets it."""

    document_id = session.document_id
    if document_id is None or request.session_id != session.session_id or request.document_id != document_id:
        return None
    return document_id


def document_identity_matches_request(
    identity: _DocumentIdentityLike,
    *,
    session: WebSessionInfo,
    request: _DocumentRequestLike,
) -> bool:
    """Match the five-field document identity, intentionally ignoring connection epoch."""

    return _document_identity_matches(
        identity,
        plugin_id=session.plugin_id,
        client_key=session.client_key,
        surface_id=session.surface_id,
        session_id=session.session_id,
        document_id=request.document_id,
    )


def connection_identity_matches(left: _ConnectionIdentityLike, right: _ConnectionIdentityLike) -> bool:
    """Match the full six-field WebUI connection identity."""

    return (
        _document_identity_matches(
            left,
            plugin_id=right.plugin_id,
            client_key=right.client_key,
            surface_id=right.surface_id,
            session_id=right.session_id,
            document_id=right.document_id,
        )
        and left.connection_epoch == right.connection_epoch
    )


def session_can_receive_messages(session: WebSessionInfo) -> bool:
    """Return whether the current document may receive queued WebUI messages."""

    return (
        session.document_id is not None
        and not session.hidden
        and session.status not in _MESSAGE_BLOCKED_SESSION_STATUSES
    )


def _document_identity_matches(
    identity: _DocumentIdentityLike,
    *,
    plugin_id: str,
    client_key: str,
    surface_id: str,
    session_id: str,
    document_id: str | None,
) -> bool:
    return (
        identity.plugin_id == plugin_id
        and identity.client_key == client_key
        and identity.surface_id == surface_id
        and identity.session_id == session_id
        and identity.document_id == document_id
    )


__all__ = [
    "connection_identity_matches",
    "current_document_id_for_request",
    "document_identity_matches_request",
    "session_can_receive_messages",
]
