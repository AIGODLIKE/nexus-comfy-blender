"""Interaction event handling helpers for WebUI visible-session pumping."""

from __future__ import annotations

from dataclasses import dataclass, field

from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ...webui.host_message import HostMessage
from ...webui.interaction.snapshot import parse_interaction_update
from ...webui.interaction.transform_controller import (
    MAX_INTERACTION_TRANSFORM_UPDATES_PER_PUMP,
    WebUIInteractionTransformController,
)
from ...webui.interaction.transform_payload import parse_interaction_transform_update_payload
from ...webui.interaction.transform_protocol import (
    WebUIInteractionTransformUpdate,
    parse_interaction_transform_request,
    parse_interaction_transform_update,
)
from ...webui.protocol import WebUIRequest, WebUIResponse
from ...webui.protocol_base import WebUIProtocolError
from ...webui.state.types import StateReconcileRequest, StateSubscription
from ..state.store import WebSessionStore
from .support import request_error_response


def _new_transform_update_map() -> dict[str, tuple[int, WebUIInteractionTransformUpdate]]:
    return {}


@dataclass(slots=True)
class WebUIInteractionTransformPump:
    """Per-pump limits and controller state for transform interactions."""

    controller: WebUIInteractionTransformController = field(default_factory=WebUIInteractionTransformController)
    updates_remaining: int = MAX_INTERACTION_TRANSFORM_UPDATES_PER_PUMP
    deferred_updates: dict[str, tuple[int, WebUIInteractionTransformUpdate]] = field(
        default_factory=_new_transform_update_map
    )

    def begin_pump(self) -> None:
        self.updates_remaining = MAX_INTERACTION_TRANSFORM_UPDATES_PER_PUMP
        self.deferred_updates.clear()

    def handle_request(
        self,
        *,
        session: WebSessionInfo,
        request: WebUIRequest,
        value: JSONValue,
        trusted_document: bool,
        operation_key: str,
    ) -> tuple[WebUIResponse | None, tuple[HostMessage, ...]]:
        try:
            interaction_request = parse_interaction_transform_request(value, request, operation_key=operation_key)
        except WebUIProtocolError as exc:
            return request_error_response(request=request, session=session, code=exc.code, message=exc.message), ()
        return (
            self.controller.handle_request(
                session=session,
                request=interaction_request,
                trusted_document=trusted_document,
            ),
            (),
        )

    def pop_pending_responses(self, *, session: WebSessionInfo) -> tuple[WebUIResponse, ...]:
        return self.controller.pop_pending_responses(session=session)

    def pop_pending_state_reconciles(self) -> tuple[StateReconcileRequest, ...]:
        return self.controller.pop_pending_state_reconciles()

    def owns_active_transform(self, subscription: StateSubscription) -> bool:
        return self.controller.owns_active_transform(subscription)

    def handle_update(
        self,
        *,
        session: WebSessionInfo,
        value: JSONValue,
        trusted_document: bool,
        operation_key: str,
    ) -> bool:
        if not trusted_document:
            return False
        if self.updates_remaining <= 0:
            self._defer_latest_update(session=session, value=value, operation_key=operation_key)
            return False
        self.updates_remaining -= 1
        try:
            update = parse_interaction_transform_update(value, operation_key=operation_key)
        except WebUIProtocolError:
            return False
        if update.session_id != session.session_id or update.document_id != session.document_id:
            return False
        try:
            return self.controller.handle_update(session=session, update=update)
        except WebUIProtocolError:
            return False

    def flush_deferred_updates(self, *, session: WebSessionInfo) -> int:
        count = 0
        for _, update in tuple(self.deferred_updates.values()):
            if update.session_id != session.session_id or update.document_id != session.document_id:
                continue
            try:
                if self.controller.handle_update(session=session, update=update):
                    count += 1
            except WebUIProtocolError:
                continue
        self.deferred_updates.clear()
        return count

    def flush_preview_values(self) -> None:
        self.controller.flush_preview_values()

    def _defer_latest_update(self, *, session: WebSessionInfo, value: JSONValue, operation_key: str) -> None:
        try:
            update = parse_interaction_transform_update(value, operation_key=operation_key)
            payload = parse_interaction_transform_update_payload(update.payload)
        except WebUIProtocolError:
            return
        if update.session_id != session.session_id or update.document_id != session.document_id:
            return
        key = "\0".join((update.session_id, update.document_id, update.operation_key))
        previous = self.deferred_updates.get(key)
        if previous is None or payload.seq > previous[0]:
            self.deferred_updates[key] = (payload.seq, update)

    def clear_session(self, *, session: WebSessionInfo) -> None:
        self.controller.clear_session(session=session)


def handle_web_interaction_update(
    *,
    session_store: WebSessionStore,
    session: WebSessionInfo,
    value: JSONValue,
    trusted_document: bool,
) -> bool:
    """Apply one legacy hit/drag interaction snapshot update."""

    if not trusted_document:
        return False
    try:
        update = parse_interaction_update(value)
    except WebUIProtocolError:
        return False
    if update.session_id != session.session_id or update.document_id != session.document_id:
        return False
    return session_store.update_interaction_snapshot(
        session.session_id,
        document_metrics=update.document_metrics,
        hit_snapshot=update.hit_snapshot,
        drag_snapshot=update.drag_snapshot,
        layout_generation=update.layout_generation,
    )


__all__ = [
    "WebUIInteractionTransformPump",
    "handle_web_interaction_update",
]
