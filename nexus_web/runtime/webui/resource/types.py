"""Shared resource ledger constants and value objects."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .protocol import WebUIResourceRef

RESOURCE_TOKEN_BYTES: Final[int] = 32
RESOURCE_TOKEN_LENGTH: Final[int] = 43
RESOURCE_MAX_BYTES: Final[int] = 256 * 1024 * 1024
RESOURCE_DOCUMENT_MAX_BYTES: Final[int] = 512 * 1024 * 1024
RESOURCE_MAX_IN_FLIGHT_READS: Final[int] = 4
RESOURCE_MAX_IN_FLIGHT_BYTES: Final[int] = 512 * 1024 * 1024
RESOURCE_ROLLING_DELIVERY_WINDOW_SECONDS: Final[int] = 60
RESOURCE_MAX_DELIVERED_BYTES_PER_WINDOW: Final[int] = 1024 * 1024 * 1024
RESOURCE_UPLOAD_MAX_BYTES: Final[int] = 64 * 1024 * 1024
RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES: Final[int] = 256 * 1024 * 1024
RESOURCE_UPLOAD_MAX_IN_FLIGHT: Final[int] = 2
DEFAULT_RESOURCE_TTL_SECONDS: Final[float] = 10.0 * 60.0
DEFAULT_RESOURCE_UPLOAD_TTL_SECONDS: Final[float] = 2.0 * 60.0
RESOURCE_MANIFEST_VERSION: Final[int] = 1


@dataclass(frozen=True, slots=True)
class WebResourceBinding:
    """Identity bound into a signed resource manifest."""

    plugin_id: str
    client_key: str
    window_key: str | None
    session_id: str
    document_id: str
    surface_id: str
    browser_state_key: str
    connection_epoch: int = 1


def same_resource_document(left: WebResourceBinding, right: WebResourceBinding) -> bool:
    """Return whether bindings share the stable resource-document identity.

    Window, surface, browser-state, and connection metadata are deliberately
    excluded from document ownership.
    """

    return (
        left.plugin_id == right.plugin_id
        and left.client_key == right.client_key
        and left.session_id == right.session_id
        and left.document_id == right.document_id
    )


@dataclass(frozen=True, slots=True)
class WebResourceRecord:
    """Current in-memory owner record for one resource revision."""

    resource_key: str
    binding: WebResourceBinding
    ref: WebUIResourceRef
    token: str
    token_digest: str
    manifest_filename: str
    data_filename: str
    expires_at_unix: float
    created_at_unix: float


@dataclass(frozen=True, slots=True)
class WebResourceUploadRecord:
    """Current in-memory owner record for one pending or staged upload."""

    resource_key: str
    resource_id: str
    binding: WebResourceBinding
    token: str
    token_digest: str
    manifest_filename: str
    data_filename: str
    mime: str
    byte_length: int
    expires_at_unix: float
    created_at_unix: float


@dataclass(frozen=True, slots=True)
class WebResourceIssue:
    """Result of registering data and publishing a signed manifest."""

    ref: WebUIResourceRef
    token: str
    token_digest: str
    manifest_path: Path
    data_path: Path
    expires_at_unix: float


@dataclass(frozen=True, slots=True)
class WebResourceUploadIssue:
    """Upload capability returned to a trusted local document."""

    resource_id: str
    token: str
    token_digest: str
    manifest_path: Path
    data_path: Path
    expires_at_unix: float
    mime: str
    byte_length: int


# INTENTIONAL_KEEP: Cache grooming is destructive and low-frequency; counts
# remain useful for focused diagnostics even when the lifecycle caller ignores them.
@dataclass(frozen=True, slots=True)
class WebResourceGroomingReport:
    """Summary of one conservative resource-cache grooming pass."""

    manifests_scanned: int
    expired_manifests_removed: int
    invalid_manifests_removed: int
    orphan_data_files_removed: int
    temp_files_removed: int


__all__ = [
    "DEFAULT_RESOURCE_TTL_SECONDS",
    "DEFAULT_RESOURCE_UPLOAD_TTL_SECONDS",
    "RESOURCE_DOCUMENT_MAX_BYTES",
    "RESOURCE_MANIFEST_VERSION",
    "RESOURCE_MAX_BYTES",
    "RESOURCE_MAX_DELIVERED_BYTES_PER_WINDOW",
    "RESOURCE_MAX_IN_FLIGHT_BYTES",
    "RESOURCE_MAX_IN_FLIGHT_READS",
    "RESOURCE_ROLLING_DELIVERY_WINDOW_SECONDS",
    "RESOURCE_TOKEN_BYTES",
    "RESOURCE_TOKEN_LENGTH",
    "RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES",
    "RESOURCE_UPLOAD_MAX_BYTES",
    "RESOURCE_UPLOAD_MAX_IN_FLIGHT",
    "WebResourceBinding",
    "WebResourceGroomingReport",
    "WebResourceIssue",
    "WebResourceUploadIssue",
    "WebResourceUploadRecord",
    "WebResourceRecord",
    "same_resource_document",
]
