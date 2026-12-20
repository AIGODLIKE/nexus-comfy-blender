"""Host implementation of the eight Resource IO WebUI wire methods.

Bridges the runtime WebUI seam to Backend file dialogs and asynchronous operation machinery. Its responsibilities are:

* Policy resolution: the effective import/export policy for a window
  (``_import_spec_for`` / ``_export_spec_for``), read from ``host.registry``'s
  window record. Zero-declaration -- a window that declares no ``resource_io``
  still imports and exports under the framework default; a declared block only
  overrides the default accept list and limits, never gates by source.
* Completion transformation: Backend's async dialog completion only ever
  reports raw ``{status, paths}`` -- turning that into the page-safe
  "import payload" / ``{destinationRef}`` shape (never a real filesystem path)
  happens once in the operation drain. ``commit_save`` enters the same delivery queue with an already
  page-safe result, so its start response is accepted before completion.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception, report_exception
from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo
from ...contracts.thread_affinity import assert_main_thread
from ...contracts.window import WebResourceExportsSpec, WebResourceImportsSpec, WebResourceIOSpec
from ...runtime.webui.protocol import WebUIResourceIORequest
from ...runtime.webui.protocol_base import WebUIErrorCode
from ...runtime.webui.resource.import_lease import get_import_lease_registry
from ...runtime.webui.resource.io_wire import (
    WebUIResourceIOOutcome,
    discard_resource_io_wire_handler,
    register_resource_io_wire_handler,
    resource_io_error,
    resource_io_success,
)
from ...runtime.webui.resource.ledger import binding_from_session
from ..window.registry import get_web_window_registry
from .buffer import get_import_buffer_registry
from .errors import ResourceIOOperationCode, ResourceReceiptKind
from .ids import new_import_id
from .import_ import prepare_import_items, scan_import_directory
from .mime import clean_file_name
from .operations import (
    OperationCleanupHandle,
    OperationKind,
    PendingOperationDelivery,
    ResourceOperationBinding,
    get_resource_operation_registry,
)
from .policy import ImportPolicy
from .receipts import FunctionalReceipt, apply_receipts
from .save_batch import SaveCommitBatch
from .tickets import DestinationKind, destination_ticket_to_json, get_destination_ticket_registry

CompletionGatewayStatus = Literal["accepted", "would_block", "write_failed", "stale", "subscription_missing"]
_DialogOperationKind = Literal["pick_files", "import_directory", "pick_save_target", "pick_save_directory"]


class ResourceIOCompletionGateway(Protocol):
    def __call__(
        self,
        *,
        binding: ResourceOperationBinding,
        operation_id: str,
        result: JSONValue,
    ) -> CompletionGatewayStatus: ...


@dataclass(frozen=True, slots=True)
class ResourceIOCompletionFailure:
    message: str
    helper_unhealthy: bool


@dataclass(frozen=True, slots=True)
class ResourceIOCompletionDrainResult:
    delivered: int
    write_failures: int
    failures: tuple[ResourceIOCompletionFailure, ...]


def discard_resource_io_session_state(*, session: WebSessionInfo) -> None:
    """Drop every Resource IO record owned by one session."""

    assert_main_thread("resource_io.wire", "discard_resource_io_session_state")
    get_resource_operation_registry().discard_session(session=session)
    get_destination_ticket_registry().discard_session(session=session)
    get_import_lease_registry().discard_session(session=session)
    get_import_buffer_registry().discard_session(session=session)


# Effective import/export policy (zero-declaration: default when undeclared)

# Zero-declaration default: empty accept means "no type whitelist" (any file),
# paired with the framework default size / count limits.
_DEFAULT_IMPORTS_SPEC = WebResourceImportsSpec(accept=())


def _resource_io_spec_for_binding(binding: ResourceOperationBinding) -> WebResourceIOSpec | None:
    if binding.window_key is None:
        return None
    record = get_web_window_registry().get(plugin_id=binding.plugin_id, window_key=binding.window_key)
    return None if record is None else record.resource_io


def _export_spec_for(binding: ResourceOperationBinding) -> WebResourceExportsSpec | None:
    spec = _resource_io_spec_for_binding(binding)
    return None if spec is None else spec.exports


def _import_spec_for(binding: ResourceOperationBinding) -> WebResourceImportsSpec:
    spec = _resource_io_spec_for_binding(binding)
    if spec is not None and spec.imports is not None:
        return spec.imports
    return _DEFAULT_IMPORTS_SPEC


# File and directory dialog operation start


def _start_dialog_operation(
    *,
    session: WebSessionInfo,
    request: WebUIResourceIORequest,
    kind: _DialogOperationKind,
) -> WebUIResourceIOOutcome:
    binding = ResourceOperationBinding.from_session(session)
    registry = get_resource_operation_registry()
    start = registry.start_operation(binding=binding, kind=kind, modal=True)
    if start.operation_id is None:
        return resource_io_success(_operation_busy_result())
    try:
        opened = _invoke_dialog_backend(kind=kind, operation_id=start.operation_id, request=request)
    except RECOVERABLE_EXCEPTIONS:
        registry.abort_operation_start(operation_id=start.operation_id, binding=binding)
        raise
    if not opened:
        registry.abort_operation_start(operation_id=start.operation_id, binding=binding)
        return resource_io_error(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web file browser is not available.")
    return resource_io_success({"operationId": start.operation_id})


def _invoke_dialog_backend(*, kind: _DialogOperationKind, operation_id: str, request: WebUIResourceIORequest) -> bool:
    if kind in {"pick_files", "import_directory"}:
        return _invoke_pick_backend(kind=kind, operation_id=operation_id, request=request)
    return _invoke_save_pick_backend(kind=kind, operation_id=operation_id, request=request)


def _invoke_pick_backend(*, kind: OperationKind, operation_id: str, request: WebUIResourceIORequest) -> bool:
    if kind == "pick_files":
        from ...backend.resource_io.file_dialog import invoke_pick_files

        return invoke_pick_files(
            operation_id=operation_id,
            on_complete=_dialog_completion(operation_id),
            filter_glob=request.filter_glob,
            initial_directory=request.initial_path,
            multiple=request.multiple,
        )
    from ...backend.resource_io.file_dialog import invoke_pick_directory

    return invoke_pick_directory(
        operation_id=operation_id,
        on_complete=_dialog_completion(operation_id),
        initial_directory=request.initial_path,
    )


def _invoke_save_pick_backend(*, kind: OperationKind, operation_id: str, request: WebUIResourceIORequest) -> bool:
    if kind == "pick_save_target":
        from ...backend.resource_io.file_dialog import invoke_save_file

        return invoke_save_file(
            operation_id=operation_id,
            on_complete=_dialog_completion(operation_id, save_file=True),
            filter_glob=request.filter_glob,
            initial_filepath=_initial_save_filepath(request),
        )
    from ...backend.resource_io.file_dialog import invoke_pick_directory

    return invoke_pick_directory(
        operation_id=operation_id,
        on_complete=_dialog_completion(operation_id),
        initial_directory=request.initial_path,
    )


def _initial_save_filepath(request: WebUIResourceIORequest) -> str | None:
    if request.suggested_name is None:
        return request.initial_path
    name = clean_file_name(request.suggested_name)
    if request.initial_path:
        return str(Path(request.initial_path) / name)
    return name


def _operation_busy_result() -> JSONValue:
    return {"operationId": None, "busy": True, "code": ResourceIOOperationCode.OPERATION_BUSY.value}


def _dialog_completion(operation_id: str, *, save_file: bool = False) -> Callable[[tuple[str, ...] | None], None]:
    def complete(paths: tuple[str, ...] | None) -> None:
        result: JSONValue
        if paths is None:
            result = {
                "status": "cancelled",
                "code": ResourceIOOperationCode.CANCELLED.value,
                "paths": [],
            }
        else:
            result = {"status": "completed", "paths": list(paths)}
            if save_file and paths and os.path.isfile(paths[0]):
                result["existingFile"] = True
        _record_and_wake_dialog_result(operation_id=operation_id, result=result)

    return complete


def _record_and_wake_dialog_result(*, operation_id: str, result: JSONValue) -> None:
    try:
        recorded = record_operation_backend_result(operation_id=operation_id, result=result)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "ResourceIO",
            exc,
            "failed to record Resource IO dialog result",
            throttle_key="ResourceIO:dialog_record",
        )
        return
    if not recorded:
        return

    def fire() -> float | None:
        from ..draw_loop.event_pump import pump_web_host_events

        try:
            pump_web_host_events()
        except RECOVERABLE_EXCEPTIONS as exc:
            ignore_exception(
                "ResourceIO",
                exc,
                "failed to wake the Resource IO completion pump",
                throttle_key="ResourceIO:dialog_wakeup",
            )
        return None

    from ...backend.registry import register_timer

    try:
        register_timer(fire, first_interval=0.0, persistent=False)
    except RuntimeError as exc:
        ignore_exception(
            "ResourceIO",
            exc,
            "failed to schedule Resource IO dialog completion wakeup",
            throttle_key="ResourceIO:dialog_schedule",
        )


# commitSaveResource / commitSaveResources


def _register_commit_timer(callback: Callable[[], float | None]) -> None:
    from ...backend.registry import register_timer

    register_timer(callback, first_interval=0.0, persistent=False)


def _commit_save(*, session: WebSessionInfo, request: WebUIResourceIORequest, plural: bool) -> WebUIResourceIOOutcome:
    if not request.commit_items:
        return resource_io_error(WebUIErrorCode.INVALID_PARAMS, "Web save commit requires at least one item.")
    binding = ResourceOperationBinding.from_session(session)
    exports = _export_spec_for(binding)
    registry = get_resource_operation_registry()
    start = registry.start_operation(binding=binding, kind="commit_save", modal=False, backend_pending=True)
    if start.operation_id is None:
        return resource_io_success(_operation_busy_result())
    batch = SaveCommitBatch(
        session=session,
        items=request.commit_items,
        plural=plural,
        operation_id=start.operation_id,
        binding=binding,
        exports=exports,
    )
    cleanup = OperationCleanupHandle(cleanup=batch.cancel, finishes_backend=True)
    if not registry.add_cleanup_handle(
        operation_id=start.operation_id,
        binding=binding,
        handle=cleanup,
    ):
        registry.abort_operation_start(operation_id=start.operation_id, binding=binding)
        batch.cancel()
        return resource_io_error(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web save operation could not be retained.")
    try:
        _register_commit_timer(batch.tick)
    except RECOVERABLE_EXCEPTIONS:
        registry.abort_operation_start(operation_id=start.operation_id, binding=binding)
        return resource_io_error(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web save scheduler is not available.")
    return resource_io_success({"operationId": start.operation_id})


# cancelOperation / reportImport


def _cancel_operation(*, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome:
    if request.operation_id is None:
        return resource_io_error(WebUIErrorCode.INVALID_PARAMS, "Web cancelOperation requires operationId.")
    binding = ResourceOperationBinding.from_session(session)
    get_resource_operation_registry().cancel_operation(operation_id=request.operation_id, binding=binding)
    get_destination_ticket_registry().discard_by_operation(operation_id=request.operation_id, binding=binding)
    return resource_io_success({"cancelled": True})


def _report_import(*, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome:
    if not request.import_records:
        return resource_io_error(WebUIErrorCode.INVALID_PARAMS, "Web reportImport requires at least one record.")
    binding = binding_from_session(session)
    receipts = tuple(
        FunctionalReceipt(
            import_id=record.import_id,
            trace_id=record.trace_id,
            receipt=ResourceReceiptKind(record.receipt),
            item_ids=record.item_ids,
            ok=record.ok,
            message=record.message,
            error=record.error,
        )
        for record in request.import_records
    )
    apply_receipts(binding=binding, receipts=receipts)
    return resource_io_success({"recorded": True})


# Operation completion: record, transform once, then write after the response


def record_operation_backend_result(*, operation_id: str, result: JSONValue) -> bool:
    """Store one real Blender dialog callback and release its modal gate."""

    assert_main_thread("resource_io.wire", "record_operation_backend_result")
    return get_resource_operation_registry().record_backend_result(operation_id=operation_id, result=result)


def drain_resource_io_completions(
    *,
    session: WebSessionInfo,
    gateway: ResourceIOCompletionGateway,
) -> ResourceIOCompletionDrainResult:
    """Attempt each current-document completion at most once in this pump tick."""

    assert_main_thread("resource_io.wire", "drain_resource_io_completions")
    registry = get_resource_operation_registry()
    if session.document_id is None:
        # No active document: completions cannot be delivered now. Retire any
        # leftovers as stale without treating the empty drain as an error, so
        # the draw loop stays quiet during the registration window.
        for pending in registry.pending_deliveries(session=session):
            registry.mark_stale(operation_id=pending.operation_id, binding=pending.binding)
        return ResourceIOCompletionDrainResult(delivered=0, write_failures=0, failures=())
    current_binding = ResourceOperationBinding.from_session(session)
    delivered = 0
    write_failures = 0
    failures: list[ResourceIOCompletionFailure] = []
    for pending in registry.pending_deliveries(session=session):
        if pending.binding != current_binding:
            registry.mark_stale(operation_id=pending.operation_id, binding=pending.binding)
            continue
        preparation_error: Exception | None = None
        try:
            page_result = _page_result_for_delivery(pending=pending, session=session)
        except RECOVERABLE_EXCEPTIONS as exc:
            preparation_error = exc
            page_result = None
        if page_result is None:
            try:
                registry.mark_delivery_failed(operation_id=pending.operation_id, binding=pending.binding)
            finally:
                if preparation_error is not None:
                    report_exception(
                        "ResourceIO",
                        preparation_error,
                        "failed to prepare a Resource IO completion",
                        throttle_key="ResourceIO:completion_prepare",
                    )
            failures.append(
                ResourceIOCompletionFailure(
                    message="Nexus UI Web Resource IO completion could not be prepared.",
                    helper_unhealthy=False,
                )
            )
            break
        status = gateway(
            binding=pending.binding,
            operation_id=pending.operation_id,
            result=page_result,
        )
        if status == "accepted":
            if registry.mark_delivered(operation_id=pending.operation_id, binding=pending.binding):
                delivered += 1
            continue
        if status == "would_block":
            break
        if status == "stale":
            registry.mark_stale(operation_id=pending.operation_id, binding=pending.binding)
            continue
        if status == "subscription_missing":
            registry.mark_delivery_failed(operation_id=pending.operation_id, binding=pending.binding)
            failures.append(
                ResourceIOCompletionFailure(
                    message="Nexus UI Web Resource IO completion subscription is missing.",
                    helper_unhealthy=False,
                )
            )
            break
        write_failures += 1
        exhausted = registry.record_delivery_write_failure(
            operation_id=pending.operation_id,
            binding=pending.binding,
        )
        if exhausted:
            failures.append(
                ResourceIOCompletionFailure(
                    message="Nexus UI Web helper failed to accept a Resource IO completion after three attempts.",
                    helper_unhealthy=True,
                )
            )
            break
    return ResourceIOCompletionDrainResult(
        delivered=delivered,
        write_failures=write_failures,
        failures=tuple(failures),
    )


def _page_result_for_delivery(*, pending: PendingOperationDelivery, session: WebSessionInfo) -> JSONValue | None:
    if pending.page_result_ready:
        return pending.page_result
    if not pending.raw_result_recorded:
        return None
    transformed = _transform_completion(
        operation_id=pending.operation_id,
        kind=pending.kind,
        binding=pending.binding,
        session=session,
        raw=pending.raw_result,
    )
    if transformed is None:
        return None
    if not get_resource_operation_registry().set_transformed_result(
        operation_id=pending.operation_id,
        binding=pending.binding,
        result=transformed,
    ):
        return None
    return transformed


def _transform_completion(
    *,
    operation_id: str,
    kind: OperationKind,
    binding: ResourceOperationBinding,
    session: WebSessionInfo,
    raw: JSONValue,
) -> JSONValue | None:
    if not isinstance(raw, dict):
        return None
    status = raw.get("status")
    if status == "cancelled":
        return {"cancelled": True}
    if status != "completed":
        return None
    paths = _string_list(raw.get("paths"))
    if kind == "pick_files":
        return _import_payload(
            operation_id=operation_id,
            session=session,
            binding=binding,
            source="pick_files",
            paths=paths,
        )
    if kind == "import_directory":
        expanded, scan_rejected = _expand_directory(binding=binding, paths=paths)
        return _import_payload(
            operation_id=operation_id,
            session=session,
            binding=binding,
            source="import_directory",
            paths=expanded,
            initial_rejected=scan_rejected,
        )
    if kind in {"pick_save_target", "pick_save_directory"}:
        return _issue_destination_payload(
            operation_id=operation_id,
            binding=binding,
            kind="file" if kind == "pick_save_target" else "directory",
            paths=paths,
            existing_file=raw.get("existingFile") is True,
        )
    return None  # commit_save always builds its own final result and never reaches here.


def _string_list(value: JSONValue) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


def _import_payload(
    *,
    operation_id: str,
    session: WebSessionInfo,
    binding: ResourceOperationBinding,
    source: str,
    paths: tuple[Path | str, ...],
    initial_rejected: tuple[JSONValue, ...] = (),
) -> JSONValue:
    imports_spec = _import_spec_for(binding)
    policy = ImportPolicy(
        accept=frozenset(imports_spec.accept) or None,
        max_files=imports_spec.max_files,
        max_file_bytes=imports_spec.max_file_bytes,
        max_batch_bytes=imports_spec.max_batch_bytes,
    )
    import_id = new_import_id()
    files, prepared_rejected = prepare_import_items(
        session=session, paths=paths, policy=policy, import_id=import_id, operation_id=operation_id
    )
    rejected = [*initial_rejected, *prepared_rejected]
    return {"importId": import_id, "source": source, "clientPoint": None, "files": files, "rejected": rejected}


def _expand_directory(
    *, binding: ResourceOperationBinding, paths: tuple[str, ...]
) -> tuple[tuple[Path, ...], tuple[JSONValue, ...]]:
    if not paths:
        return (), ()
    imports_spec = _import_spec_for(binding)
    return scan_import_directory(
        root=paths[0],
        recursive=imports_spec.directory_recursive,
        max_directory_files=imports_spec.max_directory_files,
    )


def _issue_destination_payload(
    *,
    operation_id: str,
    binding: ResourceOperationBinding,
    kind: DestinationKind,
    paths: tuple[str, ...],
    existing_file: bool = False,
) -> JSONValue | None:
    if not paths:
        return None
    tickets = get_destination_ticket_registry()
    destination_id = tickets.issue_destination(
        binding=binding, kind=kind, real_path=Path(paths[0]), operation_id=operation_id
    )

    def cleanup_destination_ticket() -> None:
        tickets.discard_by_operation(operation_id=operation_id, binding=binding)

    cleanup = OperationCleanupHandle(
        cleanup=cleanup_destination_ticket,
    )
    if not get_resource_operation_registry().add_cleanup_handle(
        operation_id=operation_id,
        binding=binding,
        handle=cleanup,
    ):
        cleanup.cleanup()
        return None
    ticket = tickets.resolve_destination(destination_id=destination_id, binding=binding)
    if ticket is None:
        return None
    if existing_file:
        exports = _export_spec_for(binding)
        existing_file = exports is None or exports.overwrite not in {"error", "rename"}
    return {"destinationRef": destination_ticket_to_json(ticket, existing_file=existing_file)}


# Protocol implementation + install/uninstall


class ResourceIOWireHandlerImpl:
    """Default Resource IO wire handler: bridges wire methods to host mechanisms."""

    def pick_files(self, *, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome:
        return _start_dialog_operation(session=session, request=request, kind="pick_files")

    def import_directory(self, *, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome:
        return _start_dialog_operation(session=session, request=request, kind="import_directory")

    def pick_save_target(self, *, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome:
        return _start_dialog_operation(session=session, request=request, kind="pick_save_target")

    def pick_save_directory(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome:
        return _start_dialog_operation(session=session, request=request, kind="pick_save_directory")

    def commit_save_resource(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome:
        return _commit_save(session=session, request=request, plural=False)

    def commit_save_resources(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome:
        return _commit_save(session=session, request=request, plural=True)

    def cancel_operation(self, *, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome:
        return _cancel_operation(session=session, request=request)

    def report_import(self, *, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome:
        return _report_import(session=session, request=request)


def install_resource_io_wire() -> None:
    """Register the default handler used by the Web host event lifecycle."""

    register_resource_io_wire_handler(ResourceIOWireHandlerImpl())


def uninstall_resource_io_wire() -> None:
    """Remove the handler and stale page state without releasing live modal gates."""

    discard_resource_io_wire_handler()
    get_resource_operation_registry().discard_all()


__all__ = [
    "CompletionGatewayStatus",
    "ResourceIOWireHandlerImpl",
    "ResourceIOCompletionDrainResult",
    "ResourceIOCompletionFailure",
    "drain_resource_io_completions",
    "discard_resource_io_session_state",
    "install_resource_io_wire",
    "record_operation_backend_result",
    "uninstall_resource_io_wire",
]
