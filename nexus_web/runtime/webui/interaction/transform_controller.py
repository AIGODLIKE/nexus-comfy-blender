"""Runtime ledger and latest-value funnel for transform interactions."""

from __future__ import annotations

import time
import weakref
from dataclasses import dataclass, field

from ...._typing import override
from ....contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ....contracts.session import WebSessionInfo
from ..protocol import WebUIResponse
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from ..session_identity import current_document_id_for_request
from ..state.types import StateReconcileRequest
from .transform_backend import (
    InteractionTransformBackendPort,
    InteractionTransformCommitResult,
    InteractionTransformPreviewError,
    InteractionTransformPreviewValue,
    InteractionTransformTargetSpec,
    current_interaction_transform_backend,
    errors_for_values,
)
from .transform_controller_runtime import (
    InteractionTransformControllerRuntimeMixin,
    PendingInteractionFinalize,
    new_pending_finalize_map,
    new_response_list,
)
from .transform_controller_support import (
    interaction_error_response,
    interaction_success_response,
    release_interaction_request_budget,
    reserve_interaction_request_budget,
)
from .transform_finalize import final_values_from_end_payload
from .transform_ledger import (
    InteractionTransformLatestValue,
    InteractionTransformTransaction,
    coalesce_key,
    final_seq_is_stale,
    new_latest_value_map,
    new_lock_map,
    new_transaction_map,
    targets_from_baselines,
)
from .transform_ledger import (
    transaction_key as interaction_transaction_key,
)
from .transform_payload import (
    MAX_INTERACTION_TRANSFORM_TARGETS,
    MAX_INTERACTION_TRANSFORM_UPDATES,
    parse_interaction_transform_begin_payload,
    parse_interaction_transform_cancel_payload,
    parse_interaction_transform_end_payload,
    parse_interaction_transform_update_payload,
    transform_lock_key,
)
from .transform_protocol import WebUIInteractionTransformRequest, WebUIInteractionTransformUpdate
from .transform_smoothing import (
    InteractionTransformSmoothingState,
    new_smoothing_map,
)

INTERACTION_TRANSFORM_TIMEOUT_SECONDS = 5.0
MAX_INTERACTION_TRANSFORM_UPDATES_PER_PUMP = 240
_NO_BACKEND_MESSAGE = "WebUI interaction transform backend is not ready."
_UNDO_LABEL = "Nexus Web Transform"
_CONTROLLERS: weakref.WeakSet[WebUIInteractionTransformController] = weakref.WeakSet()


def _new_state_reconcile_list() -> list[StateReconcileRequest]:
    return []


@dataclass(eq=False, slots=True)
class WebUIInteractionTransformController(InteractionTransformControllerRuntimeMixin):
    """Own active transform transactions and flush only the latest value per target."""

    backend: InteractionTransformBackendPort | None = None
    transactions: dict[str, InteractionTransformTransaction] = field(default_factory=new_transaction_map)
    locks: dict[tuple[str, str], str] = field(default_factory=new_lock_map)
    latest_values: dict[str, InteractionTransformLatestValue] = field(default_factory=new_latest_value_map)
    smoothing: dict[str, InteractionTransformSmoothingState] = field(default_factory=new_smoothing_map)
    pending_finalizations: dict[str, PendingInteractionFinalize] = field(default_factory=new_pending_finalize_map)
    pending_responses: list[WebUIResponse] = field(default_factory=new_response_list)
    pending_state_reconciles: list[StateReconcileRequest] = field(default_factory=_new_state_reconcile_list)
    timer_requested: bool = False
    adaptive_preview_interval_seconds: float | None = None
    last_preview_beat_monotonic: float | None = None

    def __post_init__(self) -> None:
        _CONTROLLERS.add(self)

    def handle_request(
        self,
        *,
        session: WebSessionInfo,
        request: WebUIInteractionTransformRequest,
        trusted_document: bool,
    ) -> WebUIResponse | None:
        if not trusted_document:
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.ORIGIN_NOT_ALLOWED,
                message="WebUI interaction requests are only accepted from local plugin pages.",
            )
        if current_document_id_for_request(session=session, request=request) is None:
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI request target is no longer current.",
            )
        budget_error = reserve_interaction_request_budget(session=session)
        if budget_error is not None:
            return interaction_error_response(
                request=request,
                session=session,
                code=budget_error,
                message="WebUI request budget exceeded.",
            )
        try:
            return self._dispatch_budgeted_request(session=session, request=request)
        finally:
            release_interaction_request_budget(session=session)

    def handle_update(
        self,
        *,
        session: WebSessionInfo,
        update: WebUIInteractionTransformUpdate,
    ) -> bool:
        self._discard_expired_transactions(now=time.monotonic())
        payload = parse_interaction_transform_update_payload(update.payload)
        transaction_key = interaction_transaction_key(session=session, interaction_id=payload.interaction_id)
        transaction = self.transactions.get(transaction_key)
        if (
            transaction is None
            or transaction.document_id != update.document_id
            or transaction.operation_key != update.operation_key
        ):
            return False
        if transaction_key in self.pending_finalizations:
            return False
        target_keys = {(target.target_id, target.property_path) for target in transaction.targets}
        accepted = False
        for item in payload.updates:
            if (item.target_id, item.property_path) not in target_keys:
                continue
            latest_key = coalesce_key(transaction, target_id=item.target_id, property_path=item.property_path)
            if payload.seq <= transaction.latest_seq_by_key.get(latest_key, -1):
                continue
            transaction.latest_seq_by_key[latest_key] = payload.seq
            self.latest_values[latest_key] = InteractionTransformLatestValue(
                transaction_key=transaction_key,
                target_id=item.target_id,
                property_path=item.property_path,
                value=item.value,
                seq=payload.seq,
                page_timestamp_ms=payload.page_timestamp_ms,
            )
            accepted = True
        if accepted:
            transaction.last_activity_monotonic = time.monotonic()
            timer_error = self._ensure_timer()
            if timer_error is not None:
                self._record_transaction_preview_error(transaction, code=timer_error.value)
        return accepted

    def clear_session(self, *, session: WebSessionInfo) -> None:
        self._drop_pending_responses_for_session(session=session)
        for key, transaction in tuple(self.transactions.items()):
            if transaction.session_id == session.session_id:
                self._queue_cancel_transaction(key, request=None, session=None)
        if self.pending_finalizations:
            self._ensure_timer()

    def clear_client(self, *, plugin_id: str, client_key: str) -> None:
        for key, transaction in tuple(self.transactions.items()):
            if transaction.plugin_id == plugin_id and transaction.client_key == client_key:
                self._queue_cancel_transaction(key, request=None, session=None)
        if self.pending_finalizations:
            self._ensure_timer()

    def cancel_all_transactions(self, *, flush: bool = False) -> None:
        self._cancel_all_transactions()
        if flush:
            self._flush_pending_finalizations_now()
            return
        if self.pending_finalizations:
            self._ensure_timer()

    def flush_preview_values(self) -> float | None:
        try:
            return self._flush_preview_values_unchecked()
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "WebUIInteractionTransform",
                exc,
                "failed to flush transform interaction timer",
                throttle_key="WebUIInteractionTransform:timer_flush",
            )
            self._record_pending_preview_error(code=WebUIErrorCode.INTERNAL_ERROR.value)
            self.latest_values.clear()
            return self._next_timer_interval(backend=self.backend or current_interaction_transform_backend())

    def _dispatch_budgeted_request(
        self,
        *,
        session: WebSessionInfo,
        request: WebUIInteractionTransformRequest,
    ) -> WebUIResponse | None:
        if request.method == "interaction.transform.begin":
            return self._begin(session=session, request=request)
        if request.method == "interaction.transform.end":
            return self._end(session=session, request=request)
        if request.method == "interaction.transform.cancel":
            return self._cancel(session=session, request=request)
        return interaction_error_response(
            request=request,
            session=session,
            code=WebUIErrorCode.INVALID_MESSAGE,
            message="Unsupported WebUI interaction transform request.",
        )

    def _begin(self, *, session: WebSessionInfo, request: WebUIInteractionTransformRequest) -> WebUIResponse:
        try:
            payload = parse_interaction_transform_begin_payload(request.payload)
        except WebUIProtocolError as exc:
            return interaction_error_response(
                request=request,
                session=session,
                code=exc.code,
                message=exc.message,
            )
        self._discard_expired_transactions(now=time.monotonic())
        transaction_key = interaction_transaction_key(session=session, interaction_id=payload.interaction_id)
        if transaction_key in self.transactions:
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.INVALID_MESSAGE,
                message="WebUI interaction transform is already active.",
            )
        conflict = self._first_conflicting_target(payload.targets)
        if conflict is not None:
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.INTERACTION_CONFLICT,
                message="WebUI interaction transform target is already active.",
            )
        backend = self.backend or current_interaction_transform_backend()
        if backend is None:
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.BRIDGE_NOT_READY,
                message=_NO_BACKEND_MESSAGE,
            )
        try:
            baselines = backend.read_baselines(payload.targets)
            targets = targets_from_baselines(payload.targets, baselines)
        except WebUIProtocolError as exc:
            return interaction_error_response(
                request=request,
                session=session,
                code=exc.code,
                message=exc.message,
            )
        now = time.monotonic()
        self.transactions[transaction_key] = InteractionTransformTransaction(
            plugin_id=session.plugin_id,
            client_key=session.client_key,
            surface_id=session.surface_id,
            session_id=session.session_id,
            document_id=request.document_id,
            window_key=session.window_key or "",
            connection_epoch=session.connection_epoch,
            interaction_id=payload.interaction_id,
            operation_key=request.operation_key,
            targets=targets,
            last_activity_monotonic=now,
        )
        for target in targets:
            self.locks[transform_lock_key(target.target_id, target.property_path)] = transaction_key
        timer_error = self._ensure_timer()
        if timer_error is not None:
            self._discard_transaction(transaction_key)
            return interaction_error_response(
                request=request,
                session=session,
                code=timer_error,
                message="WebUI interaction transform timer is unavailable.",
            )
        return interaction_success_response(
            request=request,
            session=session,
            result={
                "interactionId": payload.interaction_id,
                "targetCount": len(targets),
                "timeoutMs": int(INTERACTION_TRANSFORM_TIMEOUT_SECONDS * 1000),
            },
        )

    def _end(self, *, session: WebSessionInfo, request: WebUIInteractionTransformRequest) -> WebUIResponse | None:
        try:
            payload = parse_interaction_transform_end_payload(request.payload)
        except WebUIProtocolError as exc:
            return interaction_error_response(
                request=request,
                session=session,
                code=exc.code,
                message=exc.message,
            )
        transaction_key = interaction_transaction_key(session=session, interaction_id=payload.interaction_id)
        transaction = self.transactions.get(transaction_key)
        if (
            transaction is None
            or transaction.document_id != request.document_id
            or transaction.operation_key != request.operation_key
        ):
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.INTERACTION_NOT_ACTIVE,
                message="WebUI interaction transform is not active.",
            )
        if transaction_key in self.pending_finalizations:
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.INTERACTION_NOT_ACTIVE,
                message="WebUI interaction transform is already finalizing.",
            )
        try:
            final_values = final_values_from_end_payload(payload, transaction.targets)
        except WebUIProtocolError as exc:
            return interaction_error_response(
                request=request,
                session=session,
                code=exc.code,
                message=exc.message,
            )
        if final_seq_is_stale(transaction, seq=final_values.seq):
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.INTERACTION_STALE,
                message="WebUI interaction transform final value is stale.",
            )
        self._queue_commit_transaction(
            transaction_key,
            request=request,
            session=session,
            values=final_values.values,
        )
        timer_error = self._ensure_timer()
        if timer_error is not None:
            self.pending_finalizations.pop(transaction_key, None)
            return interaction_error_response(
                request=request,
                session=session,
                code=timer_error,
                message="WebUI interaction transform timer is unavailable.",
            )
        return None

    def _cancel(self, *, session: WebSessionInfo, request: WebUIInteractionTransformRequest) -> WebUIResponse | None:
        try:
            payload = parse_interaction_transform_cancel_payload(request.payload)
        except WebUIProtocolError as exc:
            return interaction_error_response(
                request=request,
                session=session,
                code=exc.code,
                message=exc.message,
            )
        transaction_key = interaction_transaction_key(session=session, interaction_id=payload.interaction_id)
        transaction = self.transactions.get(transaction_key)
        if (
            transaction is None
            or transaction.document_id != request.document_id
            or transaction.operation_key != request.operation_key
        ):
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.INTERACTION_NOT_ACTIVE,
                message="WebUI interaction transform is not active.",
            )
        if transaction_key in self.pending_finalizations:
            return interaction_error_response(
                request=request,
                session=session,
                code=WebUIErrorCode.INTERACTION_NOT_ACTIVE,
                message="WebUI interaction transform is already finalizing.",
            )
        self._queue_cancel_transaction(transaction_key, request=request, session=session)
        timer_error = self._ensure_timer()
        if timer_error is not None:
            self.pending_finalizations.pop(transaction_key, None)
            return interaction_error_response(
                request=request,
                session=session,
                code=timer_error,
                message="WebUI interaction transform timer is unavailable.",
            )
        return None

    def _first_conflicting_target(
        self,
        targets: tuple[InteractionTransformTargetSpec, ...],
    ) -> InteractionTransformTargetSpec | None:
        for target in targets:
            if transform_lock_key(target.target_id, target.property_path) in self.locks:
                return target
        return None

    def _ensure_timer(self) -> WebUIErrorCode | None:
        backend = self.backend or current_interaction_transform_backend()
        if backend is None:
            return WebUIErrorCode.BRIDGE_NOT_READY
        if self.timer_requested and backend.is_preview_timer_registered(self.flush_preview_values):
            return None
        self.timer_requested = False
        try:
            backend.ensure_preview_timer(
                self.flush_preview_values, first_interval=self._preview_interval(backend=backend)
            )
        except RuntimeError:
            return WebUIErrorCode.PROVIDER_FAILED
        self.timer_requested = True
        return None

    @override
    def _discard_expired_transactions(self, *, now: float) -> None:
        for key, transaction in tuple(self.transactions.items()):
            if now - transaction.last_activity_monotonic > INTERACTION_TRANSFORM_TIMEOUT_SECONDS:
                self._queue_cancel_transaction(key, request=None, session=None)

    @override
    def _record_preview_errors(
        self,
        errors: tuple[InteractionTransformPreviewError, ...],
        *,
        values_by_target: dict[tuple[str, str], InteractionTransformSmoothingState],
    ) -> None:
        for error in errors:
            latest = values_by_target.get((error.target_id, error.property_path))
            if latest is None:
                continue
            transaction = self.transactions.get(latest.transaction_key)
            if transaction is None:
                continue
            self._record_transaction_preview_error(transaction, code=error.code)

    def _record_transaction_preview_error(
        self,
        transaction: InteractionTransformTransaction,
        *,
        code: str,
    ) -> None:
        transaction.preview_error_count += 1
        transaction.last_preview_error_code = code

    @override
    def _record_pending_preview_error(self, *, code: str) -> None:
        for latest in self.latest_values.values():
            transaction = self.transactions.get(latest.transaction_key)
            if transaction is None:
                continue
            self._record_transaction_preview_error(transaction, code=code)

    @override
    def _apply_preview_values(
        self,
        backend: InteractionTransformBackendPort,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> tuple[InteractionTransformPreviewError, ...]:
        try:
            return backend.apply_preview_values(values)
        except WebUIProtocolError as exc:
            return errors_for_values(values, code=exc.code.value)
        except RuntimeError:
            return errors_for_values(values, code=WebUIErrorCode.PROVIDER_FAILED.value)

    @override
    def _commit_values(
        self,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> InteractionTransformCommitResult:
        backend = self.backend or current_interaction_transform_backend()
        if backend is None:
            return InteractionTransformCommitResult(
                errors=errors_for_values(values, code=WebUIErrorCode.BRIDGE_NOT_READY.value),
                undo_pushed=False,
            )
        try:
            return backend.commit_transform_values(values, undo_label=_UNDO_LABEL)
        except WebUIProtocolError as exc:
            return InteractionTransformCommitResult(
                errors=errors_for_values(values, code=exc.code.value),
                undo_pushed=False,
            )
        except RuntimeError:
            return InteractionTransformCommitResult(
                errors=errors_for_values(values, code=WebUIErrorCode.PROVIDER_FAILED.value),
                undo_pushed=False,
            )

    @override
    def _restore_values(
        self,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> tuple[InteractionTransformPreviewError, ...]:
        backend = self.backend or current_interaction_transform_backend()
        if backend is None:
            return errors_for_values(values, code=WebUIErrorCode.BRIDGE_NOT_READY.value)
        try:
            return backend.restore_transform_values(values)
        except WebUIProtocolError as exc:
            return errors_for_values(values, code=exc.code.value)
        except RuntimeError:
            return errors_for_values(values, code=WebUIErrorCode.PROVIDER_FAILED.value)


def discard_interaction_transform_client(*, plugin_id: str, client_key: str) -> None:
    for controller in tuple(_CONTROLLERS):
        controller.clear_client(plugin_id=plugin_id, client_key=client_key)


def cancel_all_interaction_transform_transactions(*, flush: bool = False) -> None:
    for controller in tuple(_CONTROLLERS):
        controller.cancel_all_transactions(flush=flush)


def reconcile_stale_interaction_rotation_transactions() -> int:
    return sum(controller.reconcile_stale_rotation_transactions() for controller in tuple(_CONTROLLERS))


__all__ = [
    "cancel_all_interaction_transform_transactions",
    "INTERACTION_TRANSFORM_TIMEOUT_SECONDS",
    "MAX_INTERACTION_TRANSFORM_TARGETS",
    "MAX_INTERACTION_TRANSFORM_UPDATES",
    "MAX_INTERACTION_TRANSFORM_UPDATES_PER_PUMP",
    "WebUIInteractionTransformController",
    "discard_interaction_transform_client",
    "reconcile_stale_interaction_rotation_transactions",
]
