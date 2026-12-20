"""Resource IO host core: the single place local resource interaction lives.

This subpackage centralizes import policy, MIME handling, resource publishing,
stable error codes, async operations, destination tickets, subscription
buffering, functional receipts, diagnostics, and save orchestration for
user-initiated local resource interaction. Entry points elsewhere (declaration
layer, backend dialogs, runtime wire) stay thin and route through here.
"""

from __future__ import annotations

from .buffer import BufferOutcome, get_import_buffer_registry
from .diagnostics import (
    import_summary,
    record_import_stage,
)
from .errors import ResourceIOOperationCode, ResourceIORejectionCode, ResourceReceiptKind
from .ids import new_import_id, new_item_id, new_resource_id
from .import_ import prepare_import_items
from .mime import clean_file_name, mime_for_path
from .operations import OperationKind, ResourceOperationBinding, get_resource_operation_registry
from .policy import ImportPolicy, batch_rejection_code
from .publish import publish_local_file, rejection_code_for_publish_error
from .receipts import FunctionalReceipt, apply_receipts
from .tickets import get_destination_ticket_registry

__all__ = [
    "BufferOutcome",
    "FunctionalReceipt",
    "ImportPolicy",
    "OperationKind",
    "ResourceIOOperationCode",
    "ResourceIORejectionCode",
    "ResourceOperationBinding",
    "ResourceReceiptKind",
    "apply_receipts",
    "batch_rejection_code",
    "clean_file_name",
    "get_destination_ticket_registry",
    "get_import_buffer_registry",
    "get_resource_operation_registry",
    "import_summary",
    "mime_for_path",
    "new_import_id",
    "new_item_id",
    "new_resource_id",
    "prepare_import_items",
    "publish_local_file",
    "record_import_stage",
    "rejection_code_for_publish_error",
]
