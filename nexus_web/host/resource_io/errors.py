"""Stable Resource IO rejection codes.

These codes are the machine-readable ``code`` field carried in import wire
payloads and save outcomes. They are
deliberately a separate vocabulary from :class:`WebSessionErrorCode`, which
describes session runtime failures; policy rejections are user-facing outcomes,
not session faults. The string values are frozen because pages and tests branch
on them.
"""

from __future__ import annotations

from enum import StrEnum


class ResourceIORejectionCode(StrEnum):
    """Reason a resource was rejected by an import or export policy."""

    TOO_MANY_FILES = "too_many_files"
    TYPE_NOT_ALLOWED = "type_not_allowed"
    FILE_TOO_LARGE = "file_too_large"
    BATCH_TOO_LARGE = "batch_too_large"
    RESOURCE_BUDGET_EXCEEDED = "resource_budget_exceeded"
    INVALID_FILE = "invalid_file"
    UNREADABLE = "unreadable"


class SavePolicyError(ValueError):
    """An expected export-policy rejection, delivered as a save outcome."""

    def __init__(self, code: ResourceIORejectionCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class ResourceIOOperationCode(StrEnum):
    """Stable outcome code for an async Resource IO operation.

    Distinct from :class:`ResourceIORejectionCode`: rejections describe why one
    file was refused by policy, whereas these describe how a whole async
    operation (pick, save target, commit) ended.
    """

    CANCELLED = "cancelled"
    OPERATION_BUSY = "operation_busy"
    WRITE_FAILED = "write_failed"
    DESTINATION_NOT_AVAILABLE = "destination_not_available"


class ResourceReceiptKind(StrEnum):
    """Functional receipt from the page that drives import lease lifecycle.

    Only these three affect an item's lease; anything else is diagnostics and
    must not release resources.
    """

    RESOURCE_LOADED = "resource_loaded"
    FAILED = "failed"
    RELEASED = "released"


__all__ = [
    "ResourceIOOperationCode",
    "ResourceIORejectionCode",
    "ResourceReceiptKind",
    "SavePolicyError",
]
