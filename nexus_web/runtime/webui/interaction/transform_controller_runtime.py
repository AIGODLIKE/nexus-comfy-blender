"""Runtime finalization and timer helpers for transform interaction controller."""

from __future__ import annotations

import time
from dataclasses import dataclass

from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ..protocol import WebUIResponse
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from ..state.types import StateReconcileRequest, StateSubscription
from .transform_backend import (
    InteractionTransformBackendPort,
    InteractionTransformBaseline,
    InteractionTransformCommitResult,
    InteractionTransformPreviewError,
    InteractionTransformPreviewValue,
    current_interaction_transform_backend,
)
from .transform_controller_support import interaction_success_response, preview_interval
from .transform_finalize import baseline_values_from_targets, finalize_result
from .transform_ledger import InteractionTransformLatestValue, InteractionTransformTransaction
from .transform_payload import transform_lock_key
from .transform_protocol import WebUIInteractionTransformRequest
from .transform_smoothing import (
    InteractionTransformSmoothingState,
    ingest_smoothing_goals,
    smoothing_alpha,
    step_smoothing_values,
)

_ACTIVE_TRANSACTION_IDLE_INTERVAL_SECONDS = 0.25
_MAX_ADAPTIVE_PREVIEW_INTERVAL_SECONDS = 0.25
_TRANSFORM_RECONCILE_STATE_KEYS = ("blender.activeObject", "blender.object")


@dataclass(frozen=True, slots=True)
class PendingInteractionFinalize:
    action: str
    request: WebUIInteractionTransformRequest | None
    session: WebSessionInfo | None
    values: tuple[InteractionTransformPreviewValue, ...] | None = None


def new_pending_finalize_map() -> dict[str, PendingInteractionFinalize]:
    return {}


def new_response_list() -> list[WebUIResponse]:
    return []


class InteractionTransformControllerRuntimeMixin:
    backend: InteractionTransformBackendPort | None
    transactions: dict[str, InteractionTransformTransaction]
    locks: dict[tuple[str, str], str]
    latest_values: dict[str, InteractionTransformLatestValue]
    smoothing: dict[str, InteractionTransformSmoothingState]
    pending_finalizations: dict[str, PendingInteractionFinalize]
    pending_responses: list[WebUIResponse]
    pending_state_reconciles: list[StateReconcileRequest]
    timer_requested: bool
    adaptive_preview_interval_seconds: float | None
    last_preview_beat_monotonic: float | None

    def _commit_values(
        self,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> InteractionTransformCommitResult:
        raise NotImplementedError

    def _restore_values(
        self,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> tuple[InteractionTransformPreviewError, ...]:
        raise NotImplementedError

    def _apply_preview_values(
        self,
        backend: InteractionTransformBackendPort,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> tuple[InteractionTransformPreviewError, ...]:
        raise NotImplementedError

    def _record_preview_errors(
        self,
        errors: tuple[InteractionTransformPreviewError, ...],
        *,
        values_by_target: dict[tuple[str, str], InteractionTransformSmoothingState],
    ) -> None:
        raise NotImplementedError

    def _record_pending_preview_error(self, *, code: str) -> None:
        raise NotImplementedError

    def _discard_expired_transactions(self, *, now: float) -> None:
        raise NotImplementedError

    def _flush_preview_values_unchecked(self) -> float | None:
        started = time.perf_counter()
        self._discard_expired_transactions(now=time.monotonic())
        self.reconcile_stale_rotation_transactions()
        had_timer_work = bool(self.latest_values or self.pending_finalizations or self._smoothing_pending())
        if not had_timer_work:
            self.last_preview_beat_monotonic = None
            return self._next_timer_interval(backend=self.backend)
        backend = self.backend or current_interaction_transform_backend()
        if backend is None:
            self._record_pending_preview_error(code=WebUIErrorCode.BRIDGE_NOT_READY.value)
            self.latest_values.clear()
            self.smoothing.clear()
            self.last_preview_beat_monotonic = None
            self._flush_finalizations()
            return self._next_timer_interval(backend=None, recently_active=had_timer_work)
        ingest_smoothing_goals(
            latest_values=self.latest_values,
            transactions=self.transactions,
            smoothing=self.smoothing,
        )
        values, values_by_target = step_smoothing_values(
            smoothing=self.smoothing,
            transactions=self.transactions,
            alpha=self._smoothing_alpha(backend=backend),
        )
        errors = self._apply_preview_values(backend, values) if values else ()
        self._record_preview_errors(errors, values_by_target=values_by_target)
        self._terminate_resync_preview_transactions(errors)
        self._flush_finalizations()
        self._adapt_preview_interval(
            base_interval=preview_interval(backend=backend), elapsed_seconds=time.perf_counter() - started
        )
        return self._next_timer_interval(backend=backend, recently_active=had_timer_work)

    def reconcile_stale_rotation_transactions(self) -> int:
        backend = self.backend or current_interaction_transform_backend()
        if backend is None:
            return 0
        baselines = tuple(
            InteractionTransformBaseline(
                target_id=target.target_id,
                property_path=target.property_path,
                value=target.baseline,
                rotation_baseline=target.rotation_baseline,
            )
            for transaction_key, transaction in tuple(self.transactions.items())
            if transaction_key not in self.pending_finalizations
            for target in transaction.targets
            if target.rotation_baseline is not None
        )
        if not baselines:
            return 0
        try:
            stale_keys = set(backend.stale_rotation_targets(baselines))
        except (WebUIProtocolError, RuntimeError):
            return 0
        if not stale_keys:
            return 0
        return self._terminate_stale_rotation_transactions(stale_keys)

    def _terminate_stale_rotation_transactions(self, stale_keys: set[tuple[str, str]]) -> int:
        terminated = 0
        for transaction_key, transaction in tuple(self.transactions.items()):
            if transaction_key in self.pending_finalizations:
                continue
            if any((target.target_id, target.property_path) in stale_keys for target in transaction.targets):
                self._queue_state_reconcile(transaction)
                self._discard_transaction(transaction_key)
                terminated += 1
        return terminated

    def _terminate_resync_preview_transactions(
        self,
        errors: tuple[InteractionTransformPreviewError, ...],
    ) -> None:
        stale_keys = {
            (error.target_id, error.property_path)
            for error in errors
            if error.code == WebUIErrorCode.RESYNC_REQUIRED.value
        }
        if stale_keys:
            self._terminate_stale_rotation_transactions(stale_keys)

    def _smoothing_alpha(self, *, backend: InteractionTransformBackendPort) -> float:
        now = time.monotonic()
        previous = self.last_preview_beat_monotonic
        self.last_preview_beat_monotonic = now
        return smoothing_alpha(
            tau_seconds=backend.preview_smoothing_tau_seconds(),
            elapsed_seconds=None if previous is None else now - previous,
            interval_seconds=preview_interval(backend=backend),
        )

    def _drop_latest_values_for_transaction(self, transaction_key: str) -> None:
        for key, value in tuple(self.latest_values.items()):
            if value.transaction_key == transaction_key:
                self.latest_values.pop(key, None)
        # Smoothing lanes must die with the transaction: a commit/cancel writes
        # exact values, and a trailing eased write would fight that result.
        for key, state in tuple(self.smoothing.items()):
            if state.transaction_key == transaction_key:
                self.smoothing.pop(key, None)

    def _smoothing_pending(self) -> bool:
        return any(state.current != state.goal for state in self.smoothing.values())

    def _queue_commit_transaction(
        self,
        transaction_key: str,
        *,
        request: WebUIInteractionTransformRequest,
        session: WebSessionInfo,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> None:
        self._drop_latest_values_for_transaction(transaction_key)
        transaction = self.transactions.get(transaction_key)
        if transaction is not None:
            transaction.last_activity_monotonic = time.monotonic()
        self.pending_finalizations[transaction_key] = PendingInteractionFinalize(
            action="commit",
            request=request,
            session=session,
            values=values,
        )

    def _queue_cancel_transaction(
        self,
        transaction_key: str,
        *,
        request: WebUIInteractionTransformRequest | None,
        session: WebSessionInfo | None,
    ) -> None:
        self._drop_latest_values_for_transaction(transaction_key)
        transaction = self.transactions.get(transaction_key)
        if transaction is not None:
            transaction.last_activity_monotonic = time.monotonic()
        self.pending_finalizations.setdefault(
            transaction_key,
            PendingInteractionFinalize(action="cancel", request=request, session=session),
        )

    def _flush_finalizations(self) -> None:
        for transaction_key, task in tuple(self.pending_finalizations.items()):
            self.pending_finalizations.pop(transaction_key, None)
            if task.action == "commit" and task.values is not None:
                self._commit_transaction(transaction_key, task)
                continue
            self._cancel_transaction(transaction_key, task)

    def _commit_transaction(self, transaction_key: str, task: PendingInteractionFinalize) -> None:
        transaction = self.transactions.get(transaction_key)
        if transaction is None:
            return
        commit_result = self._commit_values(task.values or ())
        result = finalize_result(
            action="commit",
            interaction_id=transaction.interaction_id,
            target_count=len(transaction.targets),
            preview_error_count=transaction.preview_error_count,
            last_preview_error_code=transaction.last_preview_error_code,
            write_errors=commit_result.errors,
            commit_result=commit_result,
        )
        self._append_finalize_response(task, result=result)
        self._queue_state_reconcile(transaction)
        self._discard_transaction(transaction_key)

    def _cancel_transaction(self, transaction_key: str, task: PendingInteractionFinalize) -> None:
        transaction = self.transactions.get(transaction_key)
        if transaction is None:
            return
        values = baseline_values_from_targets(transaction.targets)
        errors = self._restore_values(values)
        result = finalize_result(
            action="cancel",
            interaction_id=transaction.interaction_id,
            target_count=len(transaction.targets),
            preview_error_count=transaction.preview_error_count,
            last_preview_error_code=transaction.last_preview_error_code,
            write_errors=errors,
        )
        self._append_finalize_response(task, result=result)
        self._queue_state_reconcile(transaction)
        self._discard_transaction(transaction_key)

    def _append_finalize_response(self, task: PendingInteractionFinalize, *, result: dict[str, JSONValue]) -> None:
        if task.request is None or task.session is None:
            return
        self.pending_responses.append(
            interaction_success_response(request=task.request, session=task.session, result=result)
        )

    def pop_pending_responses(self, *, session: WebSessionInfo) -> tuple[WebUIResponse, ...]:
        responses: list[WebUIResponse] = []
        retained: list[WebUIResponse] = []
        for response in self.pending_responses:
            if response.session_id == session.session_id and response.document_id == session.document_id:
                responses.append(response)
                continue
            if response.session_id != session.session_id:
                retained.append(response)
        self.pending_responses = retained
        return tuple(responses)

    def pop_pending_state_reconciles(self) -> tuple[StateReconcileRequest, ...]:
        reconciles = tuple(self.pending_state_reconciles)
        self.pending_state_reconciles.clear()
        return reconciles

    def owns_active_transform(self, subscription: StateSubscription) -> bool:
        return any(
            transaction.plugin_id == subscription.plugin_id
            and transaction.client_key == subscription.client_key
            and transaction.surface_id == subscription.surface_id
            and transaction.session_id == subscription.session_id
            and transaction.document_id == subscription.document_id
            and transaction.connection_epoch == subscription.connection_epoch
            for transaction in self.transactions.values()
        )

    def _drop_pending_responses_for_session(self, *, session: WebSessionInfo) -> None:
        self.pending_responses = [
            response for response in self.pending_responses if response.session_id != session.session_id
        ]

    def _cancel_all_transactions(self) -> None:
        for transaction_key in tuple(self.transactions):
            self._queue_cancel_transaction(transaction_key, request=None, session=None)

    def _flush_pending_finalizations_now(self) -> None:
        if self.pending_finalizations:
            self._flush_finalizations()
        if not self._has_timer_work():
            self.timer_requested = False

    def _discard_transaction(self, transaction_key: str) -> None:
        transaction = self.transactions.pop(transaction_key, None)
        if transaction is None:
            return
        for target in transaction.targets:
            lock_key = transform_lock_key(target.target_id, target.property_path)
            if self.locks.get(lock_key) == transaction_key:
                self.locks.pop(lock_key, None)
        self._drop_latest_values_for_transaction(transaction_key)
        self.pending_finalizations.pop(transaction_key, None)
        if not self._has_timer_work():
            self.timer_requested = False

    def _queue_state_reconcile(self, transaction: InteractionTransformTransaction) -> None:
        self.pending_state_reconciles.append(
            StateReconcileRequest(
                plugin_id=transaction.plugin_id,
                client_key=transaction.client_key,
                surface_id=transaction.surface_id,
                session_id=transaction.session_id,
                document_id=transaction.document_id,
                connection_epoch=transaction.connection_epoch,
                state_keys=_TRANSFORM_RECONCILE_STATE_KEYS,
            )
        )

    def _has_timer_work(self) -> bool:
        return bool(self.latest_values or self.pending_finalizations or self.transactions)

    def _preview_interval(self, *, backend: InteractionTransformBackendPort | None) -> float:
        base_interval = preview_interval(backend=backend)
        if self.adaptive_preview_interval_seconds is None:
            return base_interval
        return max(base_interval, self.adaptive_preview_interval_seconds)

    def _next_timer_interval(
        self,
        *,
        backend: InteractionTransformBackendPort | None,
        recently_active: bool = False,
    ) -> float | None:
        if self.latest_values or self.pending_finalizations or self._smoothing_pending():
            return self._preview_interval(backend=backend)
        if self.transactions:
            if recently_active:
                return self._preview_interval(backend=backend)
            return _ACTIVE_TRANSACTION_IDLE_INTERVAL_SECONDS
        self.timer_requested = False
        return None

    def _adapt_preview_interval(self, *, base_interval: float, elapsed_seconds: float) -> None:
        if elapsed_seconds <= 0.0:
            return
        current = self.adaptive_preview_interval_seconds
        if elapsed_seconds > base_interval * 0.75:
            self.adaptive_preview_interval_seconds = min(
                _MAX_ADAPTIVE_PREVIEW_INTERVAL_SECONDS,
                max(current or base_interval, elapsed_seconds * 1.5),
            )
            return
        if current is None:
            return
        next_interval = max(base_interval, current * 0.9)
        self.adaptive_preview_interval_seconds = None if next_interval <= base_interval * 1.05 else next_interval


__all__ = [
    "InteractionTransformControllerRuntimeMixin",
    "PendingInteractionFinalize",
    "new_pending_finalize_map",
    "new_response_list",
]
