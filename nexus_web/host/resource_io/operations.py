"""Single state machine for asynchronous Resource IO operations.

The registry owns both the page-visible delivery lifecycle and the orthogonal
native-backend responsibility.  A page can cancel or become stale while a
Blender file selector is still open; in that case the record is intentionally
kept as a small tombstone until the real operator callback arrives.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, cast

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, WebSessionError, WebSessionErrorCode
from ...contracts.json import JSONValue
from ...contracts.provider import (
    PROVIDER_TRANSITION_WAKE_ABI,
    PROVIDER_TRANSITION_WAKE_NAME,
    PROVIDER_TRANSITION_WAKE_NAMESPACE,
)
from ...contracts.session import WebSessionInfo
from ...contracts.thread_affinity import assert_main_thread
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state, get_owned_state, get_owner_capability

_HOST_NAMESPACE = shared_namespace("host")
_OPERATIONS_REGISTRY_NAME = "resource_operations"
_OPERATIONS_STATE_KIND = "host.resource_io.operations"
_OPERATIONS_STATE_ABI = 3

MAX_DELIVERY_ATTEMPTS = 3

OperationKind = Literal[
    "pick_files",
    "import_directory",
    "pick_save_target",
    "pick_save_directory",
    "commit_save",
]
OperationState = Literal[
    "awaiting_result",
    "delivery_pending",
    "delivered",
    "client_cancelled",
    "delivery_failed",
    "stale",
]
OperationCleanupState = Literal["none", "pending", "failed"]
_TERMINAL_OPERATION_STATES = frozenset({"delivered", "client_cancelled", "delivery_failed", "stale"})


@dataclass(frozen=True, slots=True)
class ResourceOperationBinding:
    """Document-level identity for one Resource IO operation."""

    plugin_id: str
    client_key: str
    session_id: str
    document_id: str
    window_key: str | None
    connection_epoch: int

    @classmethod
    def from_session(cls, session: WebSessionInfo) -> ResourceOperationBinding:
        if session.document_id is None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "Resource IO operations require an active document.",
            )
        return cls(
            plugin_id=session.plugin_id,
            client_key=session.client_key,
            session_id=session.session_id,
            document_id=session.document_id,
            window_key=session.window_key,
            connection_epoch=session.connection_epoch,
        )


@dataclass(frozen=True, slots=True)
class OperationStart:
    """Result of acquiring an operation id and, when needed, the modal gate."""

    operation_id: str | None
    busy: bool


@dataclass(frozen=True, slots=True)
class OperationCleanupHandle:
    """A cleanup may also stop the backend work itself, as with a save batch."""

    cleanup: Callable[[], None]
    finishes_backend: bool = False


@dataclass(frozen=True, slots=True)
class PendingOperationDelivery:
    """Immutable delivery input consumed by the runtime completion gateway."""

    operation_id: str
    binding: ResourceOperationBinding
    kind: OperationKind
    raw_result: JSONValue
    raw_result_recorded: bool
    page_result: JSONValue
    page_result_ready: bool


@dataclass(frozen=True, slots=True)
class ResourceOperationSnapshot:
    """Read-only operation state for diagnostics and focused tests."""

    operation_id: str
    binding: ResourceOperationBinding
    kind: OperationKind
    state: OperationState
    backend_pending: bool
    modal_owned: bool
    raw_result_recorded: bool
    page_result_ready: bool
    delivery_attempts: int
    cleanup_handle_count: int
    cleanup_state: OperationCleanupState


def _new_cleanup_handles() -> list[OperationCleanupHandle]:
    return []


@dataclass(slots=True)
class _ResourceOperation:
    operation_id: str
    binding: ResourceOperationBinding
    kind: OperationKind
    state: OperationState = "awaiting_result"
    backend_pending: bool = False
    modal_owned: bool = False
    raw_result: JSONValue = None
    raw_result_recorded: bool = False
    page_result: JSONValue = None
    page_result_ready: bool = False
    delivery_attempts: int = 0
    cleanup_handles: list[OperationCleanupHandle] = field(default_factory=_new_cleanup_handles)
    cleanup_state: OperationCleanupState = "none"


def _new_operations() -> dict[str, _ResourceOperation]:
    return {}


@dataclass(slots=True)
class ResourceOperationRegistry:
    """Process-shared owner of Resource IO identity, terminal state, and cleanup."""

    _operations: dict[str, _ResourceOperation] = field(default_factory=_new_operations)
    _active_modal_operation_id: str | None = field(default=None)
    _provider_transition_wakeup_pending: bool = field(default=False)

    def start_operation(
        self,
        *,
        binding: ResourceOperationBinding,
        kind: OperationKind,
        modal: bool,
        backend_pending: bool = False,
    ) -> OperationStart:
        assert_main_thread("ResourceOperationRegistry", "start_operation")
        if modal and self._active_modal_operation_id is not None:
            return OperationStart(operation_id=None, busy=True)
        operation_id = _new_operation_id()
        self._operations[operation_id] = _ResourceOperation(
            operation_id=operation_id,
            binding=binding,
            kind=kind,
            backend_pending=modal or backend_pending,
            modal_owned=modal,
        )
        if modal:
            self._active_modal_operation_id = operation_id
        return OperationStart(operation_id=operation_id, busy=False)

    def abort_operation_start(self, *, operation_id: str, binding: ResourceOperationBinding) -> bool:
        """Release a backend that never started and roll back its preparation."""

        assert_main_thread("ResourceOperationRegistry", "abort_operation_start")
        operation = self._matching(operation_id, binding)
        if operation is None or operation.state != "awaiting_result":
            return False
        operation.backend_pending = False
        self._release_modal(operation)
        self._provider_transition_wakeup_pending = True
        self._terminalize_and_cleanup(operation, state="stale")
        return True

    def record_backend_result(self, *, operation_id: str, result: JSONValue) -> bool:
        """Record the real native callback and release its modal ownership immediately."""

        assert_main_thread("ResourceOperationRegistry", "record_backend_result")
        operation = self._operations.get(operation_id)
        if operation is None or not operation.backend_pending:
            return False
        operation.backend_pending = False
        self._release_modal(operation)
        self._provider_transition_wakeup_pending = True
        if operation.state in {"client_cancelled", "delivery_failed", "stale"}:
            self._cleanup_and_forget(operation)
            return True
        if operation.state != "awaiting_result":
            return False
        operation.raw_result = result
        operation.raw_result_recorded = True
        operation.state = "delivery_pending"
        return True

    def record_async_page_result(
        self,
        *,
        operation_id: str,
        binding: ResourceOperationBinding,
        result: JSONValue,
    ) -> bool:
        """Finish a non-modal backend task with an already page-safe result."""

        assert_main_thread("ResourceOperationRegistry", "record_async_page_result")
        operation = self._matching(operation_id, binding)
        if operation is None or not operation.backend_pending:
            return False
        operation.backend_pending = False
        self._release_modal(operation)
        self._provider_transition_wakeup_pending = True
        if operation.state in {"client_cancelled", "delivery_failed", "stale"}:
            self._cleanup_and_forget(operation)
            return True
        if operation.state != "awaiting_result":
            return False
        operation.page_result = result
        operation.page_result_ready = True
        operation.state = "delivery_pending"
        return True

    def set_transformed_result(
        self,
        *,
        operation_id: str,
        binding: ResourceOperationBinding,
        result: JSONValue,
    ) -> bool:
        """Persist the one-time raw-to-page transformation before any write attempt."""

        assert_main_thread("ResourceOperationRegistry", "set_transformed_result")
        operation = self._matching(operation_id, binding)
        if operation is None or operation.state != "delivery_pending" or operation.page_result_ready:
            return False
        if not operation.raw_result_recorded:
            return False
        operation.page_result = result
        operation.page_result_ready = True
        return True

    def add_cleanup_handle(
        self,
        *,
        operation_id: str,
        binding: ResourceOperationBinding,
        handle: OperationCleanupHandle,
    ) -> bool:
        assert_main_thread("ResourceOperationRegistry", "add_cleanup_handle")
        operation = self._matching(operation_id, binding)
        if operation is None or operation.state not in {"awaiting_result", "delivery_pending"}:
            return False
        operation.cleanup_handles.append(handle)
        operation.cleanup_state = "pending"
        return True

    def cancel_operation(self, *, operation_id: str, binding: ResourceOperationBinding) -> bool:
        """Set the page terminal state without pretending a live dialog has exited."""

        assert_main_thread("ResourceOperationRegistry", "cancel_operation")
        operation = self._matching(operation_id, binding)
        if operation is None:
            return False
        if operation.state == "client_cancelled":
            return self.retry_cleanup(operation_id=operation_id, binding=binding)
        if operation.state in _TERMINAL_OPERATION_STATES:
            return False
        self._terminalize_and_cleanup(operation, state="client_cancelled")
        return True

    def mark_stale(self, *, operation_id: str, binding: ResourceOperationBinding) -> bool:
        assert_main_thread("ResourceOperationRegistry", "mark_stale")
        operation = self._matching(operation_id, binding)
        if operation is None:
            return False
        if operation.state == "stale":
            return self.retry_cleanup(operation_id=operation_id, binding=binding)
        if operation.state in _TERMINAL_OPERATION_STATES:
            return False
        self._terminalize_and_cleanup(operation, state="stale")
        return True

    def mark_delivered(self, *, operation_id: str, binding: ResourceOperationBinding) -> bool:
        """Transfer derived resources to their normal receipt/ticket lifecycles."""

        assert_main_thread("ResourceOperationRegistry", "mark_delivered")
        operation = self._matching(operation_id, binding)
        if operation is None or operation.state != "delivery_pending" or not operation.page_result_ready:
            return False
        operation.state = "delivered"
        operation.cleanup_handles.clear()
        operation.cleanup_state = "none"
        self._forget_if_backend_finished(operation)
        return True

    def mark_delivery_failed(self, *, operation_id: str, binding: ResourceOperationBinding) -> bool:
        assert_main_thread("ResourceOperationRegistry", "mark_delivery_failed")
        operation = self._matching(operation_id, binding)
        if operation is None:
            return False
        if operation.state == "delivery_failed":
            return self.retry_cleanup(operation_id=operation_id, binding=binding)
        if operation.state != "delivery_pending":
            return False
        self._terminalize_and_cleanup(operation, state="delivery_failed")
        return True

    def record_delivery_write_failure(
        self,
        *,
        operation_id: str,
        binding: ResourceOperationBinding,
    ) -> bool:
        """Count one real write failure; return whether the retry budget is exhausted."""

        assert_main_thread("ResourceOperationRegistry", "record_delivery_write_failure")
        operation = self._matching(operation_id, binding)
        if operation is None:
            return False
        if operation.state == "delivery_failed":
            return self.retry_cleanup(operation_id=operation_id, binding=binding)
        if operation.state != "delivery_pending" or not operation.page_result_ready:
            return False
        operation.delivery_attempts += 1
        if operation.delivery_attempts < MAX_DELIVERY_ATTEMPTS:
            return False
        self._terminalize_and_cleanup(operation, state="delivery_failed")
        return True

    def retry_cleanup(self, *, operation_id: str, binding: ResourceOperationBinding) -> bool:
        """Retry retained cleanup without changing the page-visible terminal state."""

        assert_main_thread("ResourceOperationRegistry", "retry_cleanup")
        operation = self._matching(operation_id, binding)
        if operation is None or operation.state not in _TERMINAL_OPERATION_STATES or not operation.cleanup_handles:
            return False
        self._run_cleanup_handles(operation)
        self._forget_if_backend_finished(operation)
        return True

    def pending_deliveries(self, *, session: WebSessionInfo) -> tuple[PendingOperationDelivery, ...]:
        assert_main_thread("ResourceOperationRegistry", "pending_deliveries")
        return tuple(
            PendingOperationDelivery(
                operation_id=operation.operation_id,
                binding=operation.binding,
                kind=operation.kind,
                raw_result=operation.raw_result,
                raw_result_recorded=operation.raw_result_recorded,
                page_result=operation.page_result,
                page_result_ready=operation.page_result_ready,
            )
            for operation in self._operations.values()
            if operation.state == "delivery_pending"
            and operation.binding.plugin_id == session.plugin_id
            and operation.binding.client_key == session.client_key
            and operation.binding.session_id == session.session_id
        )

    def describe_operation(self, operation_id: str) -> ResourceOperationSnapshot | None:
        operation = self._operations.get(operation_id)
        if operation is None:
            return None
        return ResourceOperationSnapshot(
            operation_id=operation.operation_id,
            binding=operation.binding,
            kind=operation.kind,
            state=operation.state,
            backend_pending=operation.backend_pending,
            modal_owned=operation.modal_owned,
            raw_result_recorded=operation.raw_result_recorded,
            page_result_ready=operation.page_result_ready,
            delivery_attempts=operation.delivery_attempts,
            cleanup_handle_count=len(operation.cleanup_handles),
            cleanup_state=operation.cleanup_state,
        )

    def active_modal_operation(self) -> str | None:
        return self._active_modal_operation_id

    def has_native_responsibilities(self) -> bool:
        return any(operation.backend_pending for operation in self._operations.values())

    def has_owner_responsibilities(self) -> bool:
        return self.has_native_responsibilities() or any(
            operation.state in _TERMINAL_OPERATION_STATES and bool(operation.cleanup_handles)
            for operation in self._operations.values()
        )

    def provider_transition_wakeup_ready(self) -> bool:
        return self._provider_transition_wakeup_pending and not self.has_owner_responsibilities()

    def acknowledge_provider_transition_wakeup(self) -> None:
        self._provider_transition_wakeup_pending = False

    def discard_session(self, *, session: WebSessionInfo) -> int:
        """Mark every page operation stale while preserving live backend tombstones."""

        assert_main_thread("ResourceOperationRegistry", "discard_session")
        matching = tuple(
            operation
            for operation in self._operations.values()
            if operation.binding.plugin_id == session.plugin_id
            and operation.binding.client_key == session.client_key
            and operation.binding.session_id == session.session_id
        )
        return self._discard_operations(matching)

    def discard_all(self) -> int:
        assert_main_thread("ResourceOperationRegistry", "discard_all")
        return self._discard_operations(tuple(self._operations.values()))

    def _discard_operations(self, operations: tuple[_ResourceOperation, ...]) -> int:
        changed = 0
        errors: list[RuntimeError] = []
        for operation in operations:
            try:
                if operation.state in _TERMINAL_OPERATION_STATES:
                    self.retry_cleanup(operation_id=operation.operation_id, binding=operation.binding)
                elif self.mark_stale(operation_id=operation.operation_id, binding=operation.binding):
                    changed += 1
            except RuntimeError as exc:
                errors.append(exc)
        if errors:
            for cleanup_error in errors[1:]:
                errors[0].add_note(f"Additional Resource IO operation cleanup failed: {cleanup_error}")
            raise errors[0]
        return changed

    def _matching(self, operation_id: str, binding: ResourceOperationBinding) -> _ResourceOperation | None:
        operation = self._operations.get(operation_id)
        if operation is None or operation.binding != binding:
            return None
        return operation

    def _release_modal(self, operation: _ResourceOperation) -> None:
        operation.modal_owned = False
        if self._active_modal_operation_id == operation.operation_id:
            self._active_modal_operation_id = None

    def _run_cleanup_handles(self, operation: _ResourceOperation) -> None:
        if not operation.cleanup_handles:
            operation.cleanup_state = "none"
            return
        operation.cleanup_state = "pending"
        while operation.cleanup_handles:
            handle = operation.cleanup_handles[0]
            try:
                handle.cleanup()
            except RECOVERABLE_EXCEPTIONS as exc:
                operation.cleanup_state = "failed"
                if isinstance(exc, RuntimeError):
                    raise
                raise RuntimeError("Nexus Web Resource IO operation cleanup failed.") from exc
            operation.cleanup_handles.pop(0)
            if handle.finishes_backend:
                operation.backend_pending = False
                self._provider_transition_wakeup_pending = True
        operation.cleanup_state = "none"

    def _terminalize_and_cleanup(
        self,
        operation: _ResourceOperation,
        *,
        state: Literal["client_cancelled", "delivery_failed", "stale"],
    ) -> None:
        operation.state = state
        self._run_cleanup_handles(operation)
        self._forget_if_backend_finished(operation)

    def _forget_if_backend_finished(self, operation: _ResourceOperation) -> None:
        if not operation.backend_pending:
            self._operations.pop(operation.operation_id, None)

    def _cleanup_and_forget(self, operation: _ResourceOperation) -> None:
        self._run_cleanup_handles(operation)
        self._operations.pop(operation.operation_id, None)


def _new_operation_id() -> str:
    return f"op_{secrets.token_hex(12)}"


def get_resource_operation_registry() -> ResourceOperationRegistry:
    """Return the active provider's Resource IO operation registry."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_OPERATIONS_REGISTRY_NAME,
            state_kind=_OPERATIONS_STATE_KIND,
            state_abi=_OPERATIONS_STATE_ABI,
            factory=ResourceOperationRegistry,
        ),
    )
    if isinstance(raw, ResourceOperationRegistry):
        return raw
    raise RuntimeError("Nexus Web resource operation registry slot is invalid.")


def _existing_resource_operation_registry() -> ResourceOperationRegistry | None:
    raw = get_owned_state(
        namespace=_HOST_NAMESPACE,
        name=_OPERATIONS_REGISTRY_NAME,
        state_kind=_OPERATIONS_STATE_KIND,
        state_abi=_OPERATIONS_STATE_ABI,
    )
    if raw is None:
        return None
    if isinstance(raw, ResourceOperationRegistry):
        return raw
    raise RuntimeError("Nexus Web resource operation registry slot is invalid.")


def has_pending_native_resource_operations() -> bool:
    registry = _existing_resource_operation_registry()
    return registry is not None and registry.has_native_responsibilities()


def has_pending_resource_operation_responsibilities() -> bool:
    registry = _existing_resource_operation_registry()
    return registry is not None and registry.has_owner_responsibilities()


def flush_resource_operation_provider_transition() -> bool:
    """Resume a deferred election only after the native callback has returned."""

    assert_main_thread("ResourceOperationRegistry", "flush_provider_transition")
    registry = _existing_resource_operation_registry()
    if registry is None or not registry.provider_transition_wakeup_ready():
        return False
    capability = get_owner_capability(
        namespace=PROVIDER_TRANSITION_WAKE_NAMESPACE,
        name=PROVIDER_TRANSITION_WAKE_NAME,
        capability_abi=PROVIDER_TRANSITION_WAKE_ABI,
    )
    if capability is None:
        return False
    capability()
    registry.acknowledge_provider_transition_wakeup()
    return True


__all__ = [
    "MAX_DELIVERY_ATTEMPTS",
    "OperationCleanupHandle",
    "OperationKind",
    "OperationStart",
    "OperationState",
    "PendingOperationDelivery",
    "ResourceOperationBinding",
    "ResourceOperationRegistry",
    "ResourceOperationSnapshot",
    "flush_resource_operation_provider_transition",
    "get_resource_operation_registry",
    "has_pending_native_resource_operations",
    "has_pending_resource_operation_responsibilities",
]
