"""Online runtime transfer: manifest, package selection, and resumable download.

The six compatibility fields (platform, arch, CEF, Chromium, Web protocol,
bridge ABI) select an artifact.  A per-compatibility-stream runtime revision
orders published artifacts independently from the plugin release version.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import ssl
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPException, InvalidURL
from typing import BinaryIO, Final, TypeVar, cast
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..identity.runtime import RUNTIME_MANIFEST_URL_ENV_NAME
from .model import (
    ErrorCode,
    ParentGone,
    PauseRequested,
    RuntimeArtifactTarget,
    RuntimeCompatibilityIdentity,
    StopRequested,
    WorkStage,
)
from .update_model import (
    HostRequirement,
    accepts_artifact,
    compatibility_identity,
    identity_payload,
    parse_identity_fields,
    parse_release_version,
)

_DEFAULT_DOWNLOAD_BASE: Final = "https://acggit-addon.oss-cn-beijing.aliyuncs.com/nexusui"
DEFAULT_MANIFEST_URL: Final = f"{_DEFAULT_DOWNLOAD_BASE}/v3/current.json"

_NETWORK_TIMEOUT_SECONDS: Final = 15.0
_MANIFEST_MAX_BYTES: Final = 64 * 1024
_MANIFEST_MAX_PACKAGES: Final = 64
_TRANSFER_INTEGER_MIN: Final = -(1 << 63)
_TRANSFER_INTEGER_MAX: Final = (1 << 63) - 1
_MANIFEST_READ_CHUNK: Final = 8192
_DOWNLOAD_READ_CHUNK: Final = 256 * 1024
_RETRY_DELAYS: Final = (1.0, 2.0, 4.0)
_ResultT = TypeVar("_ResultT")

_ARTIFACT_ID_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_SHA256_RE: Final = re.compile(r"[0-9a-fA-F]{64}")
_STRONG_ETAG_RE: Final = re.compile(r'"[!#-~\x80-\xff]*"')
_DISALLOWED_URL_CHAR_RE: Final = re.compile(r"[\x00-\x20\x7f]")
_MANIFEST_KEYS: Final = frozenset({"schema_version", "packages"})
_LEGACY_ARTIFACT_KEYS: Final = frozenset(
    {
        "artifact_id",
        "platform",
        "arch",
        "cef_version",
        "chromium_version",
        "web_protocol",
        "bridge_abi",
        "nexus_web_ui_version",
        "url",
        "size_bytes",
        "unpacked_size_bytes",
        "sha256",
    }
)
_VERSIONED_ARTIFACT_KEYS: Final = _LEGACY_ARTIFACT_KEYS | {"runtime_revision"}


class TransferError(RuntimeError):
    """A classified transfer failure carrying a user-actionable error code."""

    def __init__(self, code: ErrorCode, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


class RetryableTransfer(RuntimeError):
    """A transient network failure eligible for the 1/2/4 second retry ladder."""


@dataclass(frozen=True, slots=True)
class RemoteArtifact:
    """One runtime artifact entry from the server manifest."""

    artifact_id: str
    platform: str
    arch: str
    cef_version: str
    chromium_version: str
    web_protocol: int
    bridge_abi: int
    runtime_revision: int
    nexus_web_ui_version: str
    url: str
    size_bytes: int
    unpacked_size_bytes: int
    sha256: str
    runtime_release_version: str | None = None


@dataclass(frozen=True, slots=True)
class RuntimeManifest:
    """Strictly validated server manifest."""

    schema_version: int
    packages: tuple[RemoteArtifact, ...]


@dataclass(frozen=True, slots=True)
class TransferHooks:
    """Control, progress, and time ports supplied by the worker."""

    check_control: Callable[[WorkStage], None]
    report_stage: Callable[[WorkStage], None]
    report_progress: Callable[[int, int | None, float], None]
    report_lock_wait: Callable[[], None]
    sleep: Callable[[float], None]
    monotonic: Callable[[], float]


def resolve_manifest_url(environ: Mapping[str, str]) -> str | None:
    """Return the development override or the formal manifest URL constant."""

    override = environ.get(RUNTIME_MANIFEST_URL_ENV_NAME)
    if override:
        return override
    return DEFAULT_MANIFEST_URL


def source_key_for_manifest_url(manifest_url: str) -> str:
    """Return the cache isolation key for one manifest source."""

    return hashlib.sha256(manifest_url.encode("utf-8")).hexdigest()


def fetch_manifest(manifest_url: str, hooks: TransferHooks) -> RuntimeManifest:
    """Fetch and strictly validate the server manifest."""

    _require_url(manifest_url, code=ErrorCode.NO_PACKAGE)

    def _attempt() -> RuntimeManifest:
        text = _fetch_manifest_text(manifest_url, hooks)
        try:
            return parse_manifest_text(text)
        except TransferError as exc:
            raise TransferError(ErrorCode.INVALID_MANIFEST, str(exc)) from exc

    return run_with_retries(_attempt, hooks=hooks, stage=WorkStage.FETCH)


def select_artifact(manifest: RuntimeManifest, identity: HostRequirement) -> RemoteArtifact:
    """Select the unique artifact compatible with this host or legacy request."""

    matches = tuple(
        package for package in manifest.packages if accepts_artifact(identity, compatibility_identity(package))
    )
    if len(matches) > 1:
        raise TransferError(ErrorCode.INVALID_MANIFEST, "multiple compatible runtime artifacts in the manifest")
    if not matches:
        if any((item.platform, item.arch) == (identity.platform, identity.arch) for item in manifest.packages):
            raise TransferError(ErrorCode.INCOMPATIBLE, "the available runtime requires a different host interface")
        raise TransferError(ErrorCode.NO_PACKAGE, "no compatible runtime artifact in the manifest")
    return matches[0]


def runtime_artifact_target(artifact: RemoteArtifact) -> RuntimeArtifactTarget:
    """Freeze one validated manifest artifact as an immutable update target."""

    return RuntimeArtifactTarget(
        artifact_id=artifact.artifact_id,
        **identity_payload(compatibility_identity(artifact)),
        runtime_revision=artifact.runtime_revision,
        nexus_web_ui_version=artifact.nexus_web_ui_version,
        url=artifact.url,
        size_bytes=artifact.size_bytes,
        unpacked_size_bytes=artifact.unpacked_size_bytes,
        sha256=artifact.sha256,
        runtime_release_version=artifact.runtime_release_version,
    )


def parse_manifest_text(text: str) -> RuntimeManifest:
    """Parse the manifest, rejecting duplicates, unknown fields, and bad values."""

    try:
        raw: object = json.loads(text, object_pairs_hook=strict_pairs, parse_int=parse_transfer_int)
    except TransferError:
        raise
    except (ValueError, RecursionError) as exc:
        raise TransferError(ErrorCode.NO_PACKAGE, f"manifest is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise TransferError(ErrorCode.NO_PACKAGE, "manifest root must be an object")
    payload: dict[str, object] = cast("dict[str, object]", raw)
    unknown = tuple(key for key in payload if key not in _MANIFEST_KEYS)
    if unknown:
        raise TransferError(ErrorCode.NO_PACKAGE, f"manifest carries unknown fields: {unknown!r}")
    schema_version = expect_int(payload, "schema_version")
    if schema_version not in {1, 2, 3}:
        raise TransferError(ErrorCode.NO_PACKAGE, "manifest schema_version is not supported")
    packages_raw = payload.get("packages")
    if not isinstance(packages_raw, list):
        raise TransferError(ErrorCode.NO_PACKAGE, "manifest packages must be a list of at most 64 entries")
    package_entries = cast("list[object]", packages_raw)
    if len(package_entries) > _MANIFEST_MAX_PACKAGES:
        raise TransferError(ErrorCode.NO_PACKAGE, "manifest packages must be a list of at most 64 entries")
    packages = tuple(_parse_artifact(entry, schema_version=schema_version) for entry in package_entries)
    _assert_unique_artifacts(packages)
    return RuntimeManifest(schema_version=schema_version, packages=packages)


def manifest_payload(manifest: RuntimeManifest, *, schema_version: int = 3) -> dict[str, object]:
    """Project the same immutable packages for current and already shipped readers."""
    if schema_version not in (1, 2, 3):
        raise ValueError("unsupported manifest schema")
    packages = [asdict(package) for package in manifest.packages]
    for package in packages:
        if schema_version < 3:
            package.pop("runtime_release_version")
        if schema_version == 1:
            package.pop("runtime_revision")
    return {"schema_version": schema_version, "packages": packages}


def open_response(
    url: str,
    *,
    headers: Mapping[str, str],
    allow_416: bool = False,
) -> object:
    _require_url(url, code=ErrorCode.NETWORK)
    context = ssl.create_default_context()
    try:
        request = Request(url, headers={"Accept-Encoding": "identity", **headers})
        response = urlopen(request, timeout=_NETWORK_TIMEOUT_SECONDS, context=context)
    except HTTPError as exc:
        if allow_416 and exc.code == 416:
            response = exc
        elif exc.code in (408, 429) or 500 <= exc.code < 600:
            raise RetryableTransfer(f"HTTP {exc.code} for {url}") from exc
        else:
            raise TransferError(ErrorCode.NETWORK, f"HTTP {exc.code} for {url}", http_status=exc.code) from exc
    except InvalidURL as exc:
        raise TransferError(ErrorCode.NETWORK, f"invalid request URL: {url!r}") from exc
    except (HTTPException, URLError, TimeoutError, OSError) as exc:
        raise RetryableTransfer(f"{exc}") from exc
    except ValueError as exc:
        raise TransferError(ErrorCode.NETWORK, f"invalid network request for {url!r}: {exc}") from exc
    try:
        _require_final_response_url(request_url=url, response_url=_response_url(response))
    except TransferError:
        close_response(response)
        raise
    content_encoding = response_header(response, "Content-Encoding")
    if content_encoding is not None and content_encoding.lower() != "identity":
        close_response(response)
        raise TransferError(ErrorCode.NETWORK, f"unsupported Content-Encoding: {content_encoding}")
    return response


def _fetch_manifest_text(manifest_url: str, hooks: TransferHooks) -> str:
    response = open_response(manifest_url, headers={})
    try:
        if response_status(response) != 200:
            raise TransferError(ErrorCode.NETWORK, "manifest server returned a non-200 response")
        chunks: list[bytes] = []
        total = 0
        while True:
            hooks.check_control(WorkStage.FETCH)
            chunk = read_response_chunk(response, min(_MANIFEST_READ_CHUNK, _MANIFEST_MAX_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > _MANIFEST_MAX_BYTES:
                raise TransferError(ErrorCode.INVALID_MANIFEST, "manifest exceeds 64 KiB")
        try:
            return b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError:
            raise TransferError(ErrorCode.INVALID_MANIFEST, "manifest is not UTF-8") from None
    finally:
        close_response(response)


def run_with_retries(
    operation: Callable[[], _ResultT],
    *,
    hooks: TransferHooks,
    stage: WorkStage,
) -> _ResultT:
    for delay in (*_RETRY_DELAYS, None):
        try:
            hooks.check_control(stage)
            return operation()
        except RetryableTransfer as exc:
            if delay is None:
                raise TransferError(ErrorCode.NETWORK, str(exc)) from exc
            interruptible_sleep(delay, hooks, stage)
    raise AssertionError("retry ladder must return or raise")


def interruptible_sleep(seconds: float, hooks: TransferHooks, stage: WorkStage) -> None:
    deadline = hooks.monotonic() + seconds
    while True:
        hooks.check_control(stage)
        remaining = deadline - hooks.monotonic()
        if remaining <= 0:
            return
        hooks.sleep(min(0.1, remaining))


def _parse_artifact(raw: object, *, schema_version: int) -> RemoteArtifact:
    if not isinstance(raw, dict):
        raise TransferError(ErrorCode.NO_PACKAGE, "manifest package entries must be objects")
    payload: dict[str, object] = cast("dict[str, object]", raw)
    expected_keys = _LEGACY_ARTIFACT_KEYS if schema_version == 1 else _VERSIONED_ARTIFACT_KEYS
    if schema_version == 3:
        expected_keys = expected_keys | {"runtime_release_version"}
    unknown = tuple(key for key in payload if key not in expected_keys)
    if unknown:
        raise TransferError(ErrorCode.NO_PACKAGE, f"manifest package carries unknown fields: {unknown!r}")
    if frozenset(payload) != expected_keys:
        raise TransferError(ErrorCode.NO_PACKAGE, "manifest package fields are incomplete")
    artifact_id = expect_str(payload, "artifact_id")
    if not _ARTIFACT_ID_RE.fullmatch(artifact_id):
        raise TransferError(ErrorCode.NO_PACKAGE, f"invalid artifact_id: {artifact_id!r}")
    nexus_web_ui_version = expect_str(payload, "nexus_web_ui_version")
    if len(nexus_web_ui_version) > 64:
        raise TransferError(ErrorCode.NO_PACKAGE, "nexus_web_ui_version must be 1-64 characters")
    url = expect_str(payload, "url")
    _require_url(url, code=ErrorCode.NO_PACKAGE)
    sha256 = expect_str(payload, "sha256")
    if not _SHA256_RE.fullmatch(sha256):
        raise TransferError(ErrorCode.NO_PACKAGE, "artifact sha256 must be 64 hex characters")
    identity = parse_identity_fields(payload, error=_manifest_identity_error)
    return RemoteArtifact(
        artifact_id=artifact_id,
        **identity_payload(identity),
        runtime_revision=(0 if schema_version == 1 else _expect_positive_int(payload, "runtime_revision")),
        nexus_web_ui_version=nexus_web_ui_version,
        url=url,
        size_bytes=_expect_positive_int(payload, "size_bytes"),
        unpacked_size_bytes=_expect_positive_int(payload, "unpacked_size_bytes"),
        sha256=sha256.lower(),
        runtime_release_version=parse_release_version(
            payload.get("runtime_release_version"), error=_manifest_identity_error
        ),
    )


def parse_transfer_int(value: str) -> int:
    parsed = int(value)
    if not _TRANSFER_INTEGER_MIN <= parsed <= _TRANSFER_INTEGER_MAX:
        raise ValueError("integer exceeds signed 64-bit range")
    return parsed


def _assert_unique_artifacts(packages: tuple[RemoteArtifact, ...]) -> None:
    artifact_ids: set[str] = set()
    artifact_urls: set[str] = set()
    artifact_hashes: set[str] = set()
    compat_keys: set[RuntimeCompatibilityIdentity] = set()
    for package in packages:
        compat_key = compatibility_identity(package)
        if (
            package.artifact_id in artifact_ids
            or package.url in artifact_urls
            or package.sha256 in artifact_hashes
            or compat_key in compat_keys
        ):
            raise TransferError(
                ErrorCode.NO_PACKAGE,
                "manifest carries a duplicate artifact_id, artifact URL, SHA-256, or compatibility key",
            )
        artifact_ids.add(package.artifact_id)
        artifact_urls.add(package.url)
        artifact_hashes.add(package.sha256)
        compat_keys.add(compat_key)


def _require_url(url: str, *, code: ErrorCode) -> None:
    from urllib.parse import urlsplit

    if not url.isascii() or _DISALLOWED_URL_CHAR_RE.search(url) is not None:
        raise TransferError(code, f"invalid URL: {url!r}")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        raise TransferError(code, f"invalid URL: {url!r}") from None
    if parsed.username is not None or parsed.password is not None:
        raise TransferError(code, "URL credentials are not supported")
    if parsed.scheme == "https" and parsed.netloc and hostname is not None:
        return
    if parsed.scheme == "http" and parsed.netloc and _is_loopback_host(hostname):
        return
    raise TransferError(code, f"URL must be absolute HTTPS (loopback HTTP only for development): {url!r}")


def _require_final_response_url(*, request_url: str, response_url: str) -> None:
    """Reject redirects that relax the protocol policy of the original URL."""

    from urllib.parse import urlsplit

    try:
        requested = urlsplit(request_url)
        final = urlsplit(response_url)
        requested_hostname = requested.hostname
        final_hostname = final.hostname
        _ = requested.port, final.port
    except ValueError:
        raise TransferError(ErrorCode.NETWORK, f"invalid final response URL: {response_url!r}") from None
    if final.scheme == "https" and final.netloc and final_hostname is not None:
        return
    request_is_loopback_http = (
        requested.scheme == "http" and bool(requested.netloc) and _is_loopback_host(requested_hostname)
    )
    final_is_loopback_http = final.scheme == "http" and bool(final.netloc) and _is_loopback_host(final_hostname)
    if request_is_loopback_http and final_is_loopback_http:
        return
    raise TransferError(ErrorCode.NETWORK, f"final response URL violates HTTPS policy: {response_url!r}")


def _is_loopback_host(hostname: str | None) -> bool:
    if hostname is None:
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def response_validator(response: object) -> tuple[str | None, str | None]:
    return normalize_response_validator(
        response_header(response, "ETag"),
        response_header(response, "Last-Modified"),
    )


def normalize_response_validator(
    etag: str | None,
    last_modified: str | None,
) -> tuple[str | None, str | None]:
    """Return the single validator safe for If-Range, or no validator."""

    if etag is not None and _STRONG_ETAG_RE.fullmatch(etag):
        return etag, None
    if etag is None and last_modified is not None and _parse_http_date(last_modified) is not None:
        return None, last_modified
    return None, None


def _parse_http_date(value: str) -> object | None:
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None


def _response_url(response: object) -> str:
    geturl = getattr(response, "geturl", None)
    if callable(geturl):
        url = geturl()
        if isinstance(url, str):
            return url
    url_attr = getattr(response, "url", None)
    return url_attr if isinstance(url_attr, str) else ""


def response_status(response: object) -> int | None:
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    code = getattr(response, "code", None)
    return code if isinstance(code, int) else None


def response_header(response: object, name: str) -> str | None:
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get(name)
    return value if isinstance(value, str) else None


def read_response_chunk(response: object, size: int) -> bytes:
    read = getattr(response, "read", None)
    if not callable(read):
        raise TransferError(ErrorCode.NETWORK, "response is not readable")
    try:
        chunk = read(size)
    except (HTTPException, URLError, TimeoutError, OSError) as exc:
        raise RetryableTransfer(f"{exc}") from exc
    if not isinstance(chunk, bytes):
        raise TransferError(ErrorCode.NETWORK, "response returned a non-bytes chunk")
    return chunk


def read_interruptible_download_chunk(
    response: object,
    *,
    hooks: TransferHooks,
    handle: BinaryIO,
    checkpoint: Callable[[bool], None],
) -> bytes:
    """Read one artifact block while preserving a safe pause or retry checkpoint."""

    try:
        hooks.check_control(WorkStage.DOWNLOAD)
    except (PauseRequested, StopRequested, ParentGone):
        handle.flush()
        os.fsync(handle.fileno())
        checkpoint(True)
        raise
    try:
        return read_response_chunk(response, _DOWNLOAD_READ_CHUNK)
    except RetryableTransfer:
        handle.flush()
        checkpoint(False)
        raise


def close_response(response: object) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        close()


def expect_str(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise TransferError(ErrorCode.NO_PACKAGE, f"manifest field {key!r} must be a non-empty string")
    return value


def expect_optional_str(payload: Mapping[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None or isinstance(value, str):
        return value
    raise TransferError(ErrorCode.NO_PACKAGE, f"manifest field {key!r} must be a string")


def expect_int(payload: Mapping[str, object], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise TransferError(ErrorCode.NO_PACKAGE, f"manifest field {key!r} must be an integer")
    return value


def _expect_positive_int(payload: Mapping[str, object], key: str) -> int:
    value = expect_int(payload, key)
    if value < 1:
        raise TransferError(ErrorCode.NO_PACKAGE, f"manifest field {key!r} must be a positive integer")
    return value


def _manifest_identity_error(field: str) -> TransferError:
    if field == "identity":
        return TransferError(ErrorCode.NO_PACKAGE, "manifest compatibility identity must use positive integers")
    if field in {"web_protocol", "bridge_abi"}:
        return TransferError(ErrorCode.NO_PACKAGE, f"manifest field {field!r} must be an integer")
    return TransferError(ErrorCode.NO_PACKAGE, f"manifest field {field!r} must be a non-empty string")


def strict_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise TransferError(ErrorCode.NO_PACKAGE, f"duplicate JSON key: {key!r}")
        payload[key] = value
    return payload


# The transport and strict-JSON helpers without a leading underscore are shared
# by sibling modules inside this package.  They are deliberately kept out
# of ``__all__`` so the downloader's public entry surface stays small.
__all__ = [
    "DEFAULT_MANIFEST_URL",
    "RemoteArtifact",
    "RuntimeManifest",
    "TransferError",
    "TransferHooks",
    "fetch_manifest",
    "parse_manifest_text",
    "resolve_manifest_url",
    "select_artifact",
    "source_key_for_manifest_url",
]
