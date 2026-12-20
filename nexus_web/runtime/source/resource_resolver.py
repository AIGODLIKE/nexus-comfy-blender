"""Local plugin resource resolution for Web sessions."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard, TypeVar, cast
from urllib.parse import quote, unquote, urlsplit

from ...contracts.client_context import client_scope_key
from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.session import WebSessionInfo
from ...contracts.source import WebSourceInfo, WebSourceKind
from ...identity.resolution import shared_namespace

WEB_LOCAL_RESOURCE_SCHEME = "nexus-web"
WEB_LOCAL_PAGE_SCHEME = "http"
WEB_RESERVED_RESOURCE_ROOT_IDS = frozenset({"resource", "upload"})
# Reserved nexus-web hosts that are capability channels, never local origins.
WEB_RESERVED_RESOURCE_HOSTS = frozenset({"resource", "upload"})
LOCAL_ORIGIN_PREFIX = "local-"
LOCAL_ORIGIN_SUFFIX = ".localhost"
_LOCAL_ORIGIN_RE = re.compile(
    rf"^{re.escape(LOCAL_ORIGIN_PREFIX)}[0-9a-f]{{32}}\.[0-9a-f]{{32}}{re.escape(LOCAL_ORIGIN_SUFFIX)}$"
)
_RESOURCE_ROOT_NAMESPACE = shared_namespace("runtime")
_RESOURCE_ROOT_NAME = "resource_roots"
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class WebResourceRoot:
    """Registered local resource root owned by one plugin."""

    client_key: str
    plugin_id: str
    root_id: str
    root_path: Path


def register_web_resource_root(
    *,
    client_key: str,
    plugin_id: str,
    root_id: str,
    root_path: Path | str,
) -> WebResourceRoot:
    """Register or replace a local resource root for one plugin."""

    normalized_client_key = _normalize_client_key(client_key)
    normalized_plugin_id = _normalize_identifier(plugin_id, label="plugin_id")
    normalized_root_id = _normalize_identifier(root_id, label="root_id")
    normalized_root_path = _normalize_root_path(root_path)
    scope_key = _resource_root_scope_key(plugin_id=normalized_plugin_id, client_key=normalized_client_key)
    root = WebResourceRoot(
        client_key=normalized_client_key,
        plugin_id=normalized_plugin_id,
        root_id=normalized_root_id,
        root_path=normalized_root_path,
    )
    _resource_root_store()[_resource_root_key(scope_key, normalized_root_id)] = root
    return root


def clear_web_resource_roots(
    *,
    plugin_id: str | None = None,
    client_key: str | None = None,
    root_id: str | None = None,
) -> None:
    """Clear registered local resource roots."""

    store = _resource_root_store()
    if plugin_id is None and client_key is None:
        if root_id is not None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_RESOURCE_ROOT,
                "Web root_id cleanup requires a plugin_id and client_key.",
            )
        store.clear()
        return
    if plugin_id is None or client_key is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_RESOURCE_ROOT,
            "Web resource root cleanup requires both plugin_id and client_key.",
        )
    normalized_plugin_id = _normalize_identifier(plugin_id, label="plugin_id")
    normalized_client_key = _normalize_client_key(client_key)
    scope_key = _resource_root_scope_key(plugin_id=normalized_plugin_id, client_key=normalized_client_key)
    if root_id is not None:
        normalized_root_id = _normalize_identifier(root_id, label="root_id")
        store.pop(_resource_root_key(scope_key, normalized_root_id), None)
        return
    prefix = f"{scope_key}\0"
    for key, value in tuple(store.items()):
        if _is_resource_root(value) and key.startswith(prefix):
            store.pop(key, None)


def list_web_resource_roots() -> tuple[WebResourceRoot, ...]:
    """Return valid registered resource roots."""

    roots = [value for value in tuple(_resource_root_store().values()) if _is_resource_root(value)]
    return tuple(roots)


def local_origin(*, plugin_id: str, client_key: str, root_id: str) -> str:
    """Return the stable virtual localhost origin for one resource root.

    The origin is a SHA-256 digest over the unambiguous combination of the
    plugin client scope and the root id, rendered as lowercase ASCII host
    segments. The same scope/root always yields the same origin across window
    reopen, Blender restart, and framework upgrades; different plugins, clients,
    or roots always yield different origins. The raw client key, plugin id, and
    root id never appear in the origin.
    """

    normalized_plugin_id = _normalize_identifier(plugin_id, label="plugin_id")
    normalized_client_key = _normalize_client_key(client_key)
    normalized_root_id = _normalize_identifier(root_id, label="root_id")
    digest = hashlib.sha256(
        f"{normalized_plugin_id}\0{normalized_client_key}\0{normalized_root_id}".encode("utf-8")
    ).hexdigest()
    return f"{LOCAL_ORIGIN_PREFIX}{digest[:32]}.{digest[32:]}{LOCAL_ORIGIN_SUFFIX}"


def resource_root_path_for_session(session: WebSessionInfo) -> str:
    """Return the normalized registered resource root path for one local session.

    Remote and dev-server sessions carry no local resource root. The path is
    intended for the internal helper control channel only.
    """

    source = session.source
    if source.kind != WebSourceKind.LOCAL_PLUGIN or source.resource_root_id is None:
        return ""
    root = _require_resource_root(
        client_key=session.client_key,
        plugin_id=session.plugin_id,
        root_id=source.resource_root_id,
    )
    return str(root.root_path)


def is_local_origin_host(value: str | None) -> bool:
    """Return whether ``value`` matches the strict local origin host contract."""

    if not isinstance(value, str):
        return False
    return _LOCAL_ORIGIN_RE.fullmatch(value) is not None


def resolve_web_source(
    *,
    client_key: str,
    plugin_id: str,
    source: WebSourceInfo,
) -> WebSourceInfo:
    """Return a helper-loadable source with local plugin resources canonicalized."""

    normalized_client_key = _normalize_client_key(client_key)
    if source.kind == WebSourceKind.REMOTE_URL:
        return source
    if source.kind != WebSourceKind.LOCAL_PLUGIN:
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_SOURCE_KIND,
            f"Unsupported Web source kind: {source.kind}.",
        )
    root_id, relative_path = _parse_local_source(source)
    root = _require_resource_root(client_key=normalized_client_key, plugin_id=plugin_id, root_id=root_id)
    # Verify the entry still exists, is a regular file, and stays inside the
    # registered root before issuing a helper-loadable virtual localhost URL.
    _resolve_local_file(root=root, relative_path=relative_path)
    origin = local_origin(plugin_id=plugin_id, client_key=normalized_client_key, root_id=root.root_id)
    encoded_path = quote(relative_path, safe="/")
    return WebSourceInfo(
        kind=WebSourceKind.LOCAL_PLUGIN,
        value=f"{WEB_LOCAL_PAGE_SCHEME}://{origin}/{encoded_path}",
        resource_root_id=root.root_id,
    )


def validate_web_local_resource_path(relative_path: str) -> str:
    """Validate and normalize a plugin-relative local resource path."""

    value = str(relative_path).strip()
    if not value:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_LOCAL_RESOURCE,
            "Web local resource path must be non-empty.",
        )
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_LOCAL_RESOURCE,
            "Web local resource paths must be plain relative paths.",
        )
    if "\\" in value:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_LOCAL_RESOURCE,
            "Web local resource paths must use forward slashes.",
        )
    _reject_invalid_relative_path_segments(value)
    candidate = Path(value)
    if candidate.is_absolute():
        raise WebSessionError(
            WebSessionErrorCode.INVALID_LOCAL_RESOURCE,
            "Web local resource paths must be relative.",
        )
    return value


def resolve_web_local_file(*, root_path: Path | str, relative_path: str) -> Path:
    """Resolve one validated plugin-relative resource under ``root_path``."""

    root = WebResourceRoot(
        client_key="local-validation",
        plugin_id="local-validation",
        root_id="local-validation",
        root_path=_normalize_root_path(root_path),
    )
    return _resolve_local_file(root=root, relative_path=relative_path)


def _get_or_create_resource_root_state(
    *,
    namespace: str,
    name: str,
    factory: Callable[[], _T],
) -> _T:
    # Import lazily so ``import nexus_web`` (which reaches this module via the
    # public API surface) stays import-light: the sharing package transitively
    # loads native/backend modules that must not load at import time.
    from ...sharing import get_or_create_owned_state

    return get_or_create_owned_state(
        namespace=namespace,
        name=name,
        state_kind="runtime.source.resource_roots",
        state_abi=1,
        factory=factory,
    )


def _resource_root_store() -> dict[str, object]:
    raw: object = _get_or_create_resource_root_state(
        namespace=_RESOURCE_ROOT_NAMESPACE,
        name=_RESOURCE_ROOT_NAME,
        factory=_new_resource_root_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError(f"Owned state slot {_RESOURCE_ROOT_NAMESPACE}.{_RESOURCE_ROOT_NAME!s} is not a dict.")


def _new_resource_root_store() -> object:
    return {}


def _resource_root_key(scope_key: str, root_id: str) -> str:
    return f"{scope_key}\0{root_id}"


def _resource_root_scope_key(*, plugin_id: str, client_key: str) -> str:
    return client_scope_key(plugin_id, client_key)


def _normalize_client_key(value: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_RESOURCE_ROOT,
            "Web client_key must be non-empty.",
        )
    if "\0" in normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_RESOURCE_ROOT,
            "Web client_key must not contain NUL.",
        )
    return normalized


def _normalize_identifier(value: str, *, label: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_RESOURCE_ROOT,
            f"Web {label} must be non-empty.",
        )
    if "\0" in normalized or "/" in normalized or "\\" in normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_RESOURCE_ROOT,
            f"Web {label} contains invalid characters.",
        )
    if label == "root_id" and normalized.lower() in WEB_RESERVED_RESOURCE_ROOT_IDS:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_RESOURCE_ROOT,
            f"Web root_id is reserved by the {WEB_LOCAL_RESOURCE_SCHEME} resource channel.",
        )
    return normalized


def _normalize_root_path(root_path: Path | str) -> Path:
    path = Path(root_path).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise WebSessionError(
            WebSessionErrorCode.RESOURCE_ROOT_MISSING,
            f"Web resource root is not readable: {path}.",
        ) from exc
    if not resolved.is_dir():
        raise WebSessionError(
            WebSessionErrorCode.RESOURCE_ROOT_NOT_DIRECTORY,
            f"Web resource root is not a directory: {resolved}.",
        )
    return resolved


def _is_resource_root(value: object) -> TypeGuard[WebResourceRoot]:
    return (
        isinstance(getattr(value, "client_key", None), str)
        and isinstance(getattr(value, "plugin_id", None), str)
        and isinstance(getattr(value, "root_id", None), str)
        and isinstance(getattr(value, "root_path", None), Path)
    )


def _parse_local_source(source: WebSourceInfo) -> tuple[str, str]:
    value = source.value.strip()
    if not value:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_LOCAL_RESOURCE,
            "Web local resource path must be non-empty.",
        )
    parts = urlsplit(value)
    if parts.scheme:
        if parts.scheme.lower() != WEB_LOCAL_RESOURCE_SCHEME:
            raise WebSessionError(
                WebSessionErrorCode.UNSUPPORTED_LOCAL_RESOURCE_SCHEME,
                f"Unsupported Web local resource scheme: {parts.scheme}.",
            )
        if parts.query or parts.fragment:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_LOCAL_RESOURCE,
                f"Web {WEB_LOCAL_RESOURCE_SCHEME}:// sources must not include query or fragment parts.",
            )
        root_id = parts.netloc or source.resource_root_id
        if root_id is None:
            raise WebSessionError(
                WebSessionErrorCode.MISSING_RESOURCE_ROOT,
                f"Web {WEB_LOCAL_RESOURCE_SCHEME}:// source requires a resource root id.",
            )
        path_value = unquote(parts.path.lstrip("/"))
        return (_normalize_identifier(root_id, label="root_id"), path_value)
    if source.resource_root_id is None:
        raise WebSessionError(
            WebSessionErrorCode.MISSING_RESOURCE_ROOT,
            "Web local plugin source requires a resource root id.",
        )
    return (_normalize_identifier(source.resource_root_id, label="root_id"), value)


def _require_resource_root(*, client_key: str, plugin_id: str, root_id: str) -> WebResourceRoot:
    normalized_client_key = _normalize_client_key(client_key)
    normalized_plugin_id = _normalize_identifier(plugin_id, label="plugin_id")
    normalized_root_id = _normalize_identifier(root_id, label="root_id")
    scope_key = _resource_root_scope_key(plugin_id=normalized_plugin_id, client_key=normalized_client_key)
    key = _resource_root_key(scope_key, normalized_root_id)
    value = _resource_root_store().get(key)
    if _is_resource_root(value):
        if value.plugin_id != normalized_plugin_id:
            raise WebSessionError(
                WebSessionErrorCode.RESOURCE_ROOT_PLUGIN_MISMATCH,
                f"Web resource root is not owned by plugin: {normalized_plugin_id}/{normalized_root_id}.",
            )
        return value
    raise WebSessionError(
        WebSessionErrorCode.RESOURCE_ROOT_NOT_REGISTERED,
        f"Web resource root is not registered: {normalized_plugin_id}/{normalized_root_id}.",
    )


def _resolve_local_file(*, root: WebResourceRoot, relative_path: str) -> Path:
    normalized_path = validate_web_local_resource_path(relative_path)
    candidate = Path(normalized_path)
    try:
        resolved = (root.root_path / candidate).resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
            f"Web local resource does not exist: {normalized_path}.",
        ) from exc
    # resolve() follows symlinks, so a symlink inside the root could point
    # outside it -- relative_to() catches that escape after the fact.
    try:
        resolved.relative_to(root.root_path)
    except ValueError as exc:
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_OUTSIDE_ROOT,
            "Web local resource escapes its registered root.",
        ) from exc
    if not resolved.is_file():
        raise WebSessionError(
            WebSessionErrorCode.LOCAL_RESOURCE_NOT_FILE,
            f"Web local resource is not a file: {normalized_path}.",
        )
    return resolved


def _reject_invalid_relative_path_segments(relative_path: str) -> None:
    if any(part in {"", ".", ".."} for part in relative_path.split("/")):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_LOCAL_RESOURCE,
            "Web local resource paths must not contain empty or parent segments.",
        )


__all__ = [
    "LOCAL_ORIGIN_PREFIX",
    "LOCAL_ORIGIN_SUFFIX",
    "WEB_LOCAL_PAGE_SCHEME",
    "WEB_LOCAL_RESOURCE_SCHEME",
    "WEB_RESERVED_RESOURCE_HOSTS",
    "WEB_RESERVED_RESOURCE_ROOT_IDS",
    "WebResourceRoot",
    "clear_web_resource_roots",
    "is_local_origin_host",
    "list_web_resource_roots",
    "local_origin",
    "register_web_resource_root",
    "resolve_web_local_file",
    "resolve_web_source",
    "resource_root_path_for_session",
    "validate_web_local_resource_path",
]
