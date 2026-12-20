"""Document-bound, pull-driven page translation. Only one batch can be in flight."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TypedDict, cast

from ....contracts.availability import WebHelperProcessInfo, WebHelperStatus
from ....contracts.json import is_object_mapping
from ....contracts.session import WebSessionInfo, WebSessionStatus
from ...webui.helper_event import WebUIHelperEvent


class _TextRow(TypedDict):
    id: int
    text: str


@dataclass(slots=True)
class _Document:
    token: str
    owner: tuple[str, str, str, int]
    task: str = ""
    request: str = ""
    deadline: float = 0.0
    result: dict[str, object] = field(default_factory=lambda: {"status": "ready"})
    pending_ids: frozenset[int] = frozenset()


def _owner(session: WebSessionInfo, epoch: int) -> tuple[str, str, str, int]:
    return session.client_key, session.session_id, session.surface_id, epoch


class PageTranslations:
    def __init__(self) -> None:
        self._documents: dict[str, _Document] = {}

    def discard(self, session_id: str) -> None:
        self._documents.pop(session_id, None)

    def receive(self, session: WebSessionInfo, event: WebUIHelperEvent) -> None:
        if session.source.source_role != "remote_page" or not event.helper_epoch:
            return
        parsed = _event_payload(event.payload)
        if parsed is None:
            return
        token, value = parsed
        owner = _owner(session, event.helper_epoch)
        state = self._documents.get(session.session_id)
        status = value.get("status")
        same_document = state is not None and (state.token, state.owner) == (token, owner)
        if status == "ready" and value.get("request") == "":
            if not same_document:
                self._documents[session.session_id] = _Document(token, owner)
            return
        if state is None or not same_document:
            return
        if status == "expired" and value.get("request") == "":
            self.discard(session.session_id)
            return
        if not state.request or value.get("request") != state.request:
            return
        _expire_request(state)
        if state.request:
            _accept_result(state, value)

    def operate(
        self,
        session: WebSessionInfo,
        epoch: int,
        command: dict[str, object],
        send: Callable[[str, str], WebHelperProcessInfo],
    ) -> dict[str, object]:
        state = self._documents.get(session.session_id)
        if (
            session.source.source_role != "remote_page"
            or session.hidden
            or session.loading
            or session.status != WebSessionStatus.RUNNING
            or state is None
            or state.owner != _owner(session, epoch)
        ):
            return {"status": "unavailable"}
        op = command.get("op")
        immediate = _check_operation(state, command)
        if immediate is not None:
            return immediate
        request = uuid.uuid4().hex
        payload: dict[str, object] = {"document": state.token, "request": request, "task": state.task, "op": op}
        if op == "apply":
            rows = _validated_rows(command.get("rows"))
            if rows is None or frozenset(row["id"] for row in rows) != state.pending_ids:
                return {"status": "invalid"}
            payload["rows"] = rows
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > 24 * 1024:
            return {"status": "invalid"}
        state.request = request
        state.pending_ids = frozenset()
        state.deadline = time.monotonic() + 7
        state.result = {"status": "pending"}
        try:
            sent = send(session.surface_id, encoded)
        except RuntimeError:
            state.result = {"status": "failed"}
            state.request = ""
            raise
        if sent.status != WebHelperStatus.RUNNING:
            state.request = ""
            state.result = {"status": "failed"}
        return {"task": state.task, **state.result}


def _event_payload(payload: str) -> tuple[str, dict[str, object]] | None:
    if len(payload) > 32768:
        return None
    try:
        value: object = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    fields = cast(dict[str, object], value)
    token = fields.get("document")
    return (token, fields) if isinstance(token, str) and len(token) == 36 else None


def _accept_result(state: _Document, value: dict[str, object]) -> None:
    status = value.get("status")
    state.request = ""
    state.pending_ids = frozenset()
    if status == "batch":
        rows = _validated_rows(value.get("rows"))
        if rows is None:
            state.result = {"status": "failed"}
            return
        state.pending_ids = frozenset(row["id"] for row in rows)
        state.result = {"status": "batch", "rows": rows}
    elif status in (
        "more",
        "complete",
        "partial",
        "applied",
        "restored",
        "cancelled",
        "stale",
        "failed",
        "busy",
        "invalid",
    ):
        state.result = {"status": status}
        for key in ("written", "skipped", "restored"):
            count = value.get(key)
            if type(count) is int and 0 <= count <= 2048:
                state.result[key] = count
    else:
        state.result = {"status": "failed"}


def _expire_request(state: _Document) -> None:
    if state.request and time.monotonic() >= state.deadline:
        state.request = ""
        state.pending_ids = frozenset()
        state.result = {"status": "failed"}


def _check_operation(state: _Document, command: dict[str, object]) -> dict[str, object] | None:
    op = command.get("op")
    _expire_request(state)
    if op == "begin":
        if state.request or state.result["status"] in ("batch", "more", "applied"):
            return {"status": "busy"}
        state.task = uuid.uuid4().hex
    elif op == "restore":
        state.task = uuid.uuid4().hex
    elif not state.task or command.get("task") != state.task:
        return {"status": "stale"}
    if op == "poll":
        return {"task": state.task, **deepcopy(state.result)}
    if op not in ("begin", "next", "apply", "cancel", "restore"):
        return {"status": "invalid"}
    if state.request and op not in ("cancel", "restore"):
        return {"status": "busy"}
    if op == "next" and state.result["status"] not in ("more", "applied"):
        return {"status": "invalid"}
    return None


def _validated_rows(value: object) -> list[_TextRow] | None:
    if not isinstance(value, list):
        return None
    items = cast(list[object], value)
    if not 1 <= len(items) <= 16:
        return None
    seen: set[int] = set()
    rows: list[_TextRow] = []
    for row in items:
        if not is_object_mapping(row) or set(row) != {"id", "text"}:
            return None
        key, text = row["id"], row["text"]
        if type(key) is not int or not 1 <= key <= 2**31 - 1 or key in seen:
            return None
        if not isinstance(text, str) or not text.strip() or len(text) > 4096:
            return None
        try:
            if len(text.encode("utf-8")) > 4096:
                return None
        except UnicodeEncodeError:
            return None
        seen.add(key)
        rows.append({"id": key, "text": text})
    return rows
