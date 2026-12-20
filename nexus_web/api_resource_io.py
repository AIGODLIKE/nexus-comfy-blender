"""Resource IO declaration factories for the public ``nexus_web.web`` namespace.

Split from ``api.py`` to keep each declaration module within the maintainability
line budget. These helpers construct and validate the ``resource_io`` policy
objects; ``api.window`` re-exports them and owns the window-level conflict check
between ``external_files`` and ``resource_io``.
"""

from __future__ import annotations

from typing import cast, get_args

from .contracts.errors import WebSessionError, WebSessionErrorCode
from .contracts.window import (
    WebResourceExportsSpec,
    WebResourceImportSource,
    WebResourceImportsSpec,
    WebResourceIOSpec,
    WebResourceOverwritePolicy,
)
from .runtime.source.value_validation import normalize_web_mime_tuple, validate_bool, validate_web_positive_int
from .runtime.webui.resource.types import (
    RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES,
    RESOURCE_UPLOAD_MAX_BYTES,
)

_RESOURCE_IMPORT_SOURCES: frozenset[str] = frozenset(get_args(WebResourceImportSource))
_RESOURCE_OVERWRITE_POLICIES: frozenset[str] = frozenset(get_args(WebResourceOverwritePolicy))
_DEFAULT_RESOURCE_IMPORT_ACCEPT: tuple[str, ...] = WebResourceImportsSpec().accept
_DEFAULT_RESOURCE_EXPORT_ACCEPT: tuple[str, ...] = WebResourceExportsSpec().accept


def resource_imports(
    *,
    accept: tuple[str, ...] = _DEFAULT_RESOURCE_IMPORT_ACCEPT,
    sources: tuple[WebResourceImportSource, ...] = ("drop", "paste_files"),
    max_files: int = 16,
    max_file_bytes: int = 10 * 1024 * 1024,
    max_batch_bytes: int = 64 * 1024 * 1024,
    directory_recursive: bool = False,
    max_directory_files: int = 256,
) -> WebResourceImportsSpec:
    """Declare the import side of a Web window's Resource IO policy."""

    normalized_accept = _normalize_resource_accept(accept, label="resource_imports")
    normalized_sources = _normalize_resource_sources(sources)
    normalized_max_files = validate_web_positive_int(max_files, label="resource_imports.max_files")
    normalized_max_file_bytes = validate_web_positive_int(max_file_bytes, label="resource_imports.max_file_bytes")
    normalized_max_batch_bytes = validate_web_positive_int(max_batch_bytes, label="resource_imports.max_batch_bytes")
    if normalized_max_batch_bytes < normalized_max_file_bytes:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_imports() max_batch_bytes must be greater than or equal to max_file_bytes.",
        )
    normalized_recursive = validate_bool(
        cast(object, directory_recursive),
        label="resource_imports.directory_recursive",
        owner="WebResourceImports",
        error_code=WebSessionErrorCode.INVALID_SESSION_REQUEST,
    )
    normalized_max_directory_files = validate_web_positive_int(
        max_directory_files, label="resource_imports.max_directory_files"
    )
    return WebResourceImportsSpec(
        accept=normalized_accept,
        sources=normalized_sources,
        max_files=normalized_max_files,
        max_file_bytes=normalized_max_file_bytes,
        max_batch_bytes=normalized_max_batch_bytes,
        directory_recursive=normalized_recursive,
        max_directory_files=normalized_max_directory_files,
    )


def resource_exports(
    *,
    accept: tuple[str, ...] = _DEFAULT_RESOURCE_EXPORT_ACCEPT,
    max_file_bytes: int = 64 * 1024 * 1024,
    max_batch_bytes: int = 192 * 1024 * 1024,
    overwrite: WebResourceOverwritePolicy = "confirm",
) -> WebResourceExportsSpec:
    """Declare the export (save-to-local) side of a Resource IO policy."""

    normalized_accept = _normalize_resource_accept(accept, label="resource_exports")
    normalized_max_file_bytes = validate_web_positive_int(max_file_bytes, label="resource_exports.max_file_bytes")
    if normalized_max_file_bytes > RESOURCE_UPLOAD_MAX_BYTES:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_exports() max_file_bytes must not exceed the 64 MiB upload limit.",
        )
    normalized_max_batch_bytes = validate_web_positive_int(max_batch_bytes, label="resource_exports.max_batch_bytes")
    if normalized_max_batch_bytes > RESOURCE_UPLOAD_DOCUMENT_MAX_BYTES:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_exports() max_batch_bytes must not exceed the upload batch budget.",
        )
    if normalized_max_batch_bytes < normalized_max_file_bytes:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_exports() max_batch_bytes must be greater than or equal to max_file_bytes.",
        )
    normalized_overwrite = _normalize_overwrite(overwrite)
    return WebResourceExportsSpec(
        accept=normalized_accept,
        max_file_bytes=normalized_max_file_bytes,
        max_batch_bytes=normalized_max_batch_bytes,
        overwrite=normalized_overwrite,
    )


def resource_io(
    *,
    imports: WebResourceImportsSpec | None = None,
    exports: WebResourceExportsSpec | None = None,
) -> WebResourceIOSpec:
    """Combine import and export policy into one Resource IO declaration."""

    if imports is None and exports is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_io() requires imports=... or exports=...",
        )
    return WebResourceIOSpec(imports=imports, exports=exports)


def _normalize_resource_accept(value: object, *, label: str) -> tuple[str, ...]:
    return normalize_web_mime_tuple(value, label=label)


def _normalize_resource_sources(value: object) -> tuple[WebResourceImportSource, ...]:
    if not isinstance(value, tuple) or not value:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_imports() sources must be a non-empty tuple.",
        )
    normalized: list[WebResourceImportSource] = []
    seen: set[str] = set()
    items = cast(tuple[object, ...], value)
    for item in items:
        if not isinstance(item, str):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "web.resource_imports() sources values must be strings.",
            )
        source = item.strip().lower()
        if source not in _RESOURCE_IMPORT_SOURCES:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "web.resource_imports() sources values must be a known Resource IO source.",
            )
        if source in seen:
            continue
        seen.add(source)
        normalized.append(cast(WebResourceImportSource, source))
    return tuple(normalized)


def _normalize_overwrite(value: object) -> WebResourceOverwritePolicy:
    if not isinstance(value, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_exports() overwrite must be a string.",
        )
    normalized = value.strip().lower()
    if normalized not in _RESOURCE_OVERWRITE_POLICIES:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.resource_exports() overwrite must be 'confirm', 'overwrite', 'rename', or 'error'.",
        )
    return cast(WebResourceOverwritePolicy, normalized)


__all__ = [
    "resource_exports",
    "resource_imports",
    "resource_io",
]
