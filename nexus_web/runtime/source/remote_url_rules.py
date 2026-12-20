"""Remote URL normalization and authority checks for Web."""

from __future__ import annotations

import ipaddress
from urllib.parse import SplitResult, urlsplit

from ...contracts.errors import WebSessionError, WebSessionErrorCode

LOOPBACK_HOSTS = frozenset({"localhost", "::1"})
# 2048 chars: the de-facto browser practical limit for URLs; IE historically
# capped at exactly 2048 and many servers reject longer request-URIs.
MAX_REMOTE_URL_LENGTH = 2048
_HOST_FORBIDDEN_CHARS = frozenset("/\\@?#[]")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def normalize_browser_navigation_url(url: str) -> str:
    """Normalize a user-entered address-bar URL before permission checks."""

    raw_url = str(url).strip()
    if not raw_url:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_NAVIGATION_URL, "Web browser navigation URL must be non-empty."
        )
    if "\0" in raw_url:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_NAVIGATION_URL, "Web browser navigation URL must not contain NUL."
        )
    validate_remote_url_length(
        raw_url,
        error_code=WebSessionErrorCode.INVALID_NAVIGATION_URL,
        subject="Web browser navigation URL",
    )
    parts = split_remote_url(
        raw_url,
        error_code=WebSessionErrorCode.INVALID_NAVIGATION_URL,
        subject="Web browser navigation URL",
    )
    explicit_scheme = "://" in raw_url or parts.scheme in {"data", "file", "http", "https", "javascript"}
    if not explicit_scheme:
        raw_url = f"{_default_navigation_scheme(raw_url)}://{raw_url}"
        parts = split_remote_url(
            raw_url,
            error_code=WebSessionErrorCode.INVALID_NAVIGATION_URL,
            subject="Web browser navigation URL",
        )
    if not parts.scheme:
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_REMOTE_SCHEME,
            "Web browser navigation URL requires a supported scheme.",
        )
    validate_remote_url_length(
        raw_url,
        error_code=WebSessionErrorCode.INVALID_NAVIGATION_URL,
        subject="Web browser navigation URL",
    )
    return raw_url


def validate_remote_url_length(url: str, *, error_code: WebSessionErrorCode, subject: str) -> None:
    if len(url) > MAX_REMOTE_URL_LENGTH:
        raise WebSessionError(
            error_code,
            f"{subject} must be at most {MAX_REMOTE_URL_LENGTH} characters.",
        )


def split_remote_url(url: str, *, error_code: WebSessionErrorCode, subject: str) -> SplitResult:
    try:
        return urlsplit(url)
    except ValueError as exc:
        raise WebSessionError(error_code, f"{subject} has an invalid host.") from exc


def validate_remote_authority(
    parts: SplitResult,
    *,
    allow_loopback: bool,
    error_code: WebSessionErrorCode = WebSessionErrorCode.INVALID_REMOTE_URL,
    subject: str = "Web remote URL",
) -> str:
    raw_hostname = parts.hostname
    if raw_hostname is None or not raw_hostname:
        raise WebSessionError(
            error_code,
            f"{subject} requires a host.",
        )
    if parts.username is not None or parts.password is not None:
        raise WebSessionError(
            error_code,
            f"{subject} must not include userinfo.",
        )
    try:
        port = parts.port
    except ValueError as exc:
        raise WebSessionError(
            error_code,
            f"{subject} has an invalid port.",
        ) from exc
    if port == 0:
        raise WebSessionError(
            error_code,
            f"{subject} has an invalid port.",
        )
    hostname = _normalized_authority_hostname(parts, error_code=error_code, subject=subject)
    if not allow_loopback and is_loopback_host(hostname):
        raise WebSessionError(
            WebSessionErrorCode.REMOTE_HTTPS_LOOPBACK,
            "Nexus UI Web HTTPS sources must not point at loopback hosts.",
        )
    return hostname


def is_loopback_host(hostname: str | None) -> bool:
    normalized = _normalized_hostname(hostname)
    if normalized is None:
        return False
    if normalized in LOOPBACK_HOSTS:
        return True
    address = _parse_standard_ip_address(normalized)
    if address is None:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return False
    return bool(address.is_loopback)


def _default_navigation_scheme(raw_url: str) -> str:
    authority = raw_url.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    host = _host_from_navigation_authority(authority)
    return "http" if is_loopback_host(host) else "https"


def _host_from_navigation_authority(authority: str) -> str:
    host_port = authority.rsplit("@", 1)[-1]
    if host_port.startswith("["):
        end = host_port.find("]")
        if end > 0:
            return host_port[1:end]
    return host_port.split(":", 1)[0].strip("[]")


def _normalized_hostname(hostname: str | None) -> str | None:
    if hostname is None:
        return None
    normalized = hostname.rstrip(".").lower()
    if not normalized:
        return None
    if not _host_has_valid_chars(normalized):
        return None
    return normalized


def _normalized_authority_hostname(parts: SplitResult, *, error_code: WebSessionErrorCode, subject: str) -> str:
    normalized = _normalized_hostname(parts.hostname)
    if normalized is None:
        raise WebSessionError(error_code, f"{subject} has an invalid host.")
    if ":" in normalized and not _authority_host_is_bracketed(parts):
        raise WebSessionError(error_code, f"{subject} has an invalid host.")
    return normalized


def _authority_host_is_bracketed(parts: SplitResult) -> bool:
    authority = parts.netloc.rsplit("@", 1)[-1]
    return authority.startswith("[")


def _host_has_valid_chars(hostname: str) -> bool:
    for char in hostname:
        if ord(char) <= 0x20 or ord(char) == 0x7F or char in _HOST_FORBIDDEN_CHARS:
            return False
    return "%" not in hostname or _host_has_valid_percent_escapes(hostname)


def _host_has_valid_percent_escapes(hostname: str) -> bool:
    index = 0
    while index < len(hostname):
        if hostname[index] != "%":
            index += 1
            continue
        if index + 2 >= len(hostname):
            return False
        if hostname[index + 1] not in _HEX_DIGITS or hostname[index + 2] not in _HEX_DIGITS:
            return False
        index += 3
    return True


def _parse_standard_ip_address(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        return None


__all__ = [
    "LOOPBACK_HOSTS",
    "MAX_REMOTE_URL_LENGTH",
    "is_loopback_host",
    "normalize_browser_navigation_url",
    "split_remote_url",
    "validate_remote_authority",
    "validate_remote_url_length",
]
