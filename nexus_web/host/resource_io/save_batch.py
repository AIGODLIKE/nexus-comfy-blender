"""Timer-driven transaction for one ordered batch of save commits."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, WebSessionError, report_exception
from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo
from ...contracts.window import WebResourceExportsSpec
from ...runtime.webui.protocol import WebUISaveCommitItem
from ...runtime.webui.protocol_base import WebUIProtocolError
from .errors import ResourceIOOperationCode, SavePolicyError
from .export import IncrementalSaveCommit, SaveNameConflictPolicy, discard_plan_source, plan_save_commit_with_ticket
from .operations import ResourceOperationBinding, get_resource_operation_registry
from .tickets import DestinationTicket, get_destination_ticket_registry

SAVE_COPY_CHUNK_BYTES = 1024 * 1024
SAVE_COPY_TICK_INTERVAL_SECONDS = 0.001
_SAVE_FINALIZE_RETRY_INTERVAL_SECONDS = 0.1


@dataclass(frozen=True, slots=True)
class _CommitOutcome:
    """Page-facing outcome of one item; it never contains a real path."""

    ok: bool
    code: str | None
    file_name: str | None
    byte_length: int | None
    message: str


def _outcome_to_json(outcome: _CommitOutcome) -> JSONValue:
    return {
        "ok": outcome.ok,
        "code": outcome.code,
        "fileName": outcome.file_name,
        "byteLength": outcome.byte_length,
        "message": outcome.message,
    }


def _new_outcomes() -> list[_CommitOutcome]:
    return []


def _new_destination_tickets() -> dict[str, DestinationTicket | None]:
    return {}


def _write_failed_outcome() -> _CommitOutcome:
    return _CommitOutcome(
        False,
        ResourceIOOperationCode.WRITE_FAILED.value,
        None,
        None,
        "Save operation failed.",
    )


@dataclass(slots=True)
class SaveCommitBatch:
    """Main-thread timer state for one ordered save transaction."""

    session: WebSessionInfo
    items: tuple[WebUISaveCommitItem, ...]
    plural: bool
    operation_id: str
    binding: ResourceOperationBinding
    exports: WebResourceExportsSpec | None
    outcomes: list[_CommitOutcome] = field(default_factory=_new_outcomes)
    item_index: int = 0
    saved_bytes: int = 0
    active_commit: IncrementalSaveCommit | None = None
    destination_tickets: dict[str, DestinationTicket | None] = field(default_factory=_new_destination_tickets)
    reservations_ready: bool = False
    cancel_requested: bool = False
    completed: bool = False
    pending_page_result: JSONValue | None = None

    def tick(self) -> float | None:
        if self.completed:
            return None
        if self.cancel_requested or self.pending_page_result is not None:
            return self._finalize()
        try:
            return self._tick_once()
        except RECOVERABLE_EXCEPTIONS as exc:
            return self._abort_after_tick_failure(exc)

    def _tick_once(self) -> float | None:
        if not self.reservations_ready:
            self.destination_tickets = self._take_destinations()
        if self.active_commit is None:
            immediate = self._prepare_next()
            if immediate is not None:
                self.outcomes.append(immediate)
                self.item_index += 1
                return self._continue_or_complete()
            return SAVE_COPY_TICK_INTERVAL_SECONDS
        result = self.active_commit.advance(max_bytes=SAVE_COPY_CHUNK_BYTES)
        if result is None:
            return SAVE_COPY_TICK_INTERVAL_SECONDS
        if result.ok:
            self.saved_bytes += self.active_commit.plan.byte_length
        self.outcomes.append(
            _CommitOutcome(
                ok=result.ok,
                code=None if result.operation_code is None else str(result.operation_code),
                file_name=(
                    self.active_commit.plan.file_name
                    if result.operation_code == "name_conflict"
                    else None
                    if result.written_path is None
                    else result.written_path.name
                ),
                byte_length=result.byte_length,
                message=result.message,
            )
        )
        self.active_commit = None
        self.item_index += 1
        return self._continue_or_complete()

    def cancel(self) -> None:
        self.cancel_requested = True
        self._release_resources()
        self.pending_page_result = None
        self.completed = True

    def _release_resources(self) -> None:
        if self.active_commit is not None:
            self.active_commit.cancel()
            self.active_commit = None
        if not self.reservations_ready:
            self._take_destinations()
        self.destination_tickets.clear()

    def _prepare_next(self) -> _CommitOutcome | None:
        item = self.items[self.item_index]
        ticket = self.destination_tickets.get(item.destination_id)
        if ticket is None:
            return _CommitOutcome(
                False,
                ResourceIOOperationCode.DESTINATION_NOT_AVAILABLE.value,
                None,
                None,
                "Save destination is not available.",
            )
        if ticket.kind == "file":
            self.destination_tickets[item.destination_id] = None
        try:
            plan = plan_save_commit_with_ticket(
                session=self.session,
                ticket=ticket,
                resource_id=item.resource_id,
                suggested_name=item.suggested_name,
                on_conflict=cast(SaveNameConflictPolicy, item.on_conflict),
                exports=self.exports,
                saved_bytes=self.saved_bytes,
            )
            if plan.needs_confirmation or plan.blocked_by_conflict:
                discard_plan_source(plan)
                return _CommitOutcome(
                    False,
                    "name_conflict",
                    plan.file_name,
                    None,
                    "A file with this name already exists.",
                )
        except SavePolicyError as exc:
            return _CommitOutcome(False, exc.code.value, None, None, str(exc))
        except WebUIProtocolError as exc:
            return _CommitOutcome(False, "resource_not_available", None, None, exc.message)
        except WebSessionError as exc:
            return _CommitOutcome(False, exc.code.value, None, None, str(exc))
        except OSError as exc:
            report_exception(
                "ResourceIO",
                exc,
                "failed to prepare save commit",
                throttle_key="ResourceIO:save_commit_prepare",
            )
            return _write_failed_outcome()
        self.active_commit = IncrementalSaveCommit(plan)
        return None

    def _continue_or_complete(self) -> float | None:
        if self.item_index < len(self.items):
            return SAVE_COPY_TICK_INTERVAL_SECONDS
        self.pending_page_result = (
            [_outcome_to_json(outcome) for outcome in self.outcomes]
            if self.plural
            else _outcome_to_json(self.outcomes[0])
        )
        return self._finalize()

    def _finalize(self) -> float | None:
        registry = None
        try:
            registry = get_resource_operation_registry()
            if self.cancel_requested:
                registry.retry_cleanup(operation_id=self.operation_id, binding=self.binding)
            else:
                self._release_resources()
                registry.record_async_page_result(
                    operation_id=self.operation_id,
                    binding=self.binding,
                    result=self.pending_page_result,
                )
        except RECOVERABLE_EXCEPTIONS as exc:
            cancelled = self.cancel_requested
            report_exception(
                "ResourceIO",
                exc,
                "failed to finish cancelled save cleanup" if cancelled else "failed to finish save batch operation",
                throttle_key=("ResourceIO:cancelled_save_cleanup" if cancelled else "ResourceIO:save_batch_completion"),
            )
            if registry is None:
                return _SAVE_FINALIZE_RETRY_INTERVAL_SECONDS
            if cancelled:
                # The registry retained the failed cleanup for the next lifecycle retry.
                return None
            snapshot = registry.describe_operation(self.operation_id)
            if snapshot is not None and snapshot.backend_pending:
                return _SAVE_FINALIZE_RETRY_INTERVAL_SECONDS
        self.pending_page_result = None
        self.completed = True
        return None

    def _abort_after_tick_failure(self, error: Exception) -> float | None:
        report_exception(
            "ResourceIO",
            error,
            "save batch timer failed",
            throttle_key="ResourceIO:save_batch_timer",
        )
        while len(self.outcomes) < len(self.items):
            self.outcomes.append(_write_failed_outcome())
        self.item_index = len(self.items)
        return self._continue_or_complete()

    def _take_destinations(self) -> dict[str, DestinationTicket | None]:
        tickets = get_destination_ticket_registry()
        taken = {
            destination_id: tickets.take_destination(destination_id=destination_id, binding=self.binding)
            for destination_id in dict.fromkeys(item.destination_id for item in self.items)
        }
        self.reservations_ready = True
        return taken


__all__ = ["SAVE_COPY_CHUNK_BYTES", "SaveCommitBatch"]
