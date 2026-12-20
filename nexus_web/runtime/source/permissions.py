"""Nexus Web source and browser-navigation checks."""

from __future__ import annotations

from dataclasses import replace
from urllib.parse import SplitResult

from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.source import WebSourceInfo, WebSourceKind, WebSourceRole
from .page_validation import (
    validate_dev_server_app,
    validate_local_app,
    validate_remote_page_app,
    validate_window_size,
)
from .remote_url_rules import (
    is_loopback_host,
    normalize_browser_navigation_url,
    split_remote_url,
    validate_remote_authority,
    validate_remote_url_length,
)


def validate_web_source(source: WebSourceInfo) -> WebSourceInfo:
    """Validate the basic source shape without permission-token gates."""

    if source.kind == WebSourceKind.LOCAL_PLUGIN:
        return source
    if source.kind == WebSourceKind.REMOTE_URL:
        value = _validate_remote_source_url(source.value, source_role=source.source_role)
        return source if value == source.value else replace(source, value=value)
    raise WebSessionError(
        WebSessionErrorCode.UNSUPPORTED_SOURCE_KIND,
        f"Unsupported Web source kind: {source.kind}.",
    )


def validate_browser_navigation_url(url: str) -> str:
    """Normalize and validate an address-bar navigation target."""

    normalized_url = normalize_browser_navigation_url(url)
    _validate_http_url(
        normalized_url,
        error_code=WebSessionErrorCode.INVALID_NAVIGATION_URL,
        subject="Web browser navigation URL",
        allow_loopback=True,
    )
    return normalized_url


def _validate_remote_source_url(url: str, *, source_role: WebSourceRole | None) -> str:
    if source_role == "dev_server":
        return _validate_dev_server_url(url)
    if source_role == "remote_page":
        return _validate_remote_page_url(url)
    return _validate_http_url(
        url,
        error_code=WebSessionErrorCode.INVALID_REMOTE_URL,
        subject="Web remote URL",
        allow_loopback=True,
    )


def _validate_dev_server_url(url: str) -> str:
    value, parts = _http_url_parts(
        url,
        error_code=WebSessionErrorCode.INVALID_DEV_SERVER_URL,
        subject="Web dev-server URL",
    )
    hostname = validate_remote_authority(
        parts,
        allow_loopback=True,
        error_code=WebSessionErrorCode.INVALID_DEV_SERVER_URL,
        subject="Web dev-server URL",
    )
    if not is_loopback_host(hostname):
        raise WebSessionError(
            WebSessionErrorCode.DEV_SERVER_NOT_LOOPBACK,
            "Web dev-server sources are limited to loopback hosts.",
        )
    return value


def _validate_remote_page_url(url: str) -> str:
    value, parts = _url_parts(
        url,
        error_code=WebSessionErrorCode.INVALID_REMOTE_PAGE_URL,
        subject="Web remote-page URL",
    )
    scheme = parts.scheme.lower()
    if scheme != "https":
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_REMOTE_SCHEME,
            f"Unsupported Web remote-page URL scheme: {scheme or '<empty>'}.",
        )
    validate_remote_authority(
        parts,
        allow_loopback=False,
        error_code=WebSessionErrorCode.INVALID_REMOTE_PAGE_URL,
        subject="Web remote-page URL",
    )
    return value


def _validate_http_url(
    url: str,
    *,
    error_code: WebSessionErrorCode,
    subject: str,
    allow_loopback: bool,
) -> str:
    value, parts = _http_url_parts(url, error_code=error_code, subject=subject)
    validate_remote_authority(
        parts,
        allow_loopback=allow_loopback,
        error_code=error_code,
        subject=subject,
    )
    return value


def _http_url_parts(url: str, *, error_code: WebSessionErrorCode, subject: str) -> tuple[str, SplitResult]:
    value, parts = _url_parts(url, error_code=error_code, subject=subject)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_REMOTE_SCHEME,
            f"Unsupported {subject} scheme: {scheme or '<empty>'}.",
        )
    return value, parts


def _url_parts(url: str, *, error_code: WebSessionErrorCode, subject: str) -> tuple[str, SplitResult]:
    value = str(url).strip()
    if "\0" in value:
        raise WebSessionError(error_code, f"{subject} must not contain NUL.")
    validate_remote_url_length(value, error_code=error_code, subject=subject)
    return value, split_remote_url(value, error_code=error_code, subject=subject)


__all__ = [
    "normalize_browser_navigation_url",
    "validate_browser_navigation_url",
    "validate_dev_server_app",
    "validate_local_app",
    "validate_remote_page_app",
    "validate_web_source",
    "validate_window_size",
]
