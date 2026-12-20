"""Functional receipts from the page: the only thing that drives lease release.

Consumes batches of page-reported outcomes (resource loaded / adapter failed
/ explicitly released) and translates them into import-lease release calls.
Binary imports stay leased on ``resource_loaded`` because their SDK entry is
lazy metadata; ``released`` / ``failed`` and expiry still revoke them.
Diagnostics stages recorded here are purely informational -- see
``diagnostics.py``'s own docstring -- the lease release itself is what
actually frees the resource.

This module uses ``WebResourceBinding`` (the ledger's own binding type, from
``runtime/webui``), not the host-only ``ResourceOperationBinding``: it never
does its own bookkeeping, it only forwards into
``runtime/webui/resource/import_lease.py``, which is itself bound to ``WebResourceBinding``
because it calls ``WebResourceLedger.revoke_resource`` directly. Host code is
allowed to import ``runtime.webui`` (only the reverse is forbidden by
importlinter contract 15).
"""

from __future__ import annotations

from dataclasses import dataclass

from ...contracts.thread_affinity import assert_main_thread
from ...runtime.webui.resource.import_lease import get_import_lease_registry
from ...runtime.webui.resource.types import WebResourceBinding
from .diagnostics import record_import_stage
from .errors import ResourceReceiptKind


@dataclass(frozen=True, slots=True)
class FunctionalReceipt:
    """One page-reported outcome for a batch of previously-imported items."""

    import_id: str
    trace_id: str
    receipt: ResourceReceiptKind
    item_ids: tuple[str, ...]
    ok: bool
    message: str | None
    error: str | None


def apply_receipts(*, binding: WebResourceBinding, receipts: tuple[FunctionalReceipt, ...]) -> None:
    """Apply import receipts; ``failed`` also gets diagnosed.

    ``resource_loaded`` releases eagerly-materialized image/text items but
    preserves lazy binary items. ``failed`` and ``released`` revoke every kind.
    An item id that does not belong to the receipt's own ``import_id`` is
    ignored and diagnosed rather than released.
    """

    assert_main_thread("resource_io.receipts", "apply_receipts")
    registry = get_import_lease_registry()
    for receipt in receipts:
        matched = registry.matching_import_item_count(
            binding=binding,
            import_id=receipt.import_id,
            item_ids=receipt.item_ids,
        )
        registry.release_import_items(
            binding=binding,
            import_id=receipt.import_id,
            item_ids=receipt.item_ids,
            preserve_binary=receipt.receipt is ResourceReceiptKind.RESOURCE_LOADED,
        )
        gap = len(receipt.item_ids) - matched
        if gap > 0:
            record_import_stage(trace_id=receipt.trace_id, stage="failed", detail="cross_import_item_reference")
        if receipt.receipt is ResourceReceiptKind.FAILED:
            record_import_stage(
                trace_id=receipt.trace_id,
                stage="failed",
                detail=receipt.error or receipt.message,
            )


__all__ = [
    "FunctionalReceipt",
    "apply_receipts",
]
