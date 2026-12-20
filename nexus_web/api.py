# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Nexus Web declaration helpers.

This module owns the side-effect-free declaration layer used by the public
``nexus_web.web`` namespace. Each helper constructs a small immutable
declaration and returns it. The Nexus Web host converts the declaration into a
session request when a Web window is opened.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, cast, get_args

from .api_resource_io import resource_exports, resource_imports, resource_io
from .contracts.errors import WebSessionError, WebSessionErrorCode
from .contracts.source import WebDevServerApp, WebLocalApp, WebRemotePageApp, WebWindowApp
from .contracts.window import (
    WebAreaScope,
    WebAreaTarget,
    WebBrowserStateKind,
    WebBrowserStateSpec,
    WebExistingPolicy,
    WebExternalFileGesture,
    WebExternalFilesSpec,
    WebResourceIOSpec,
    WebWindowOverflowMode,
    WebWindowPlacement,
    WebWindowPlacementName,
    WebWindowSize,
    WebWindowSpec,
)
from .runtime.source.page_validation import is_web_window_app, validate_auto_fit_placement, validate_window_placement
from .runtime.source.permissions import (
    validate_dev_server_app,
    validate_local_app,
    validate_remote_page_app,
    validate_window_size,
)
from .runtime.source.value_validation import (
    normalize_web_mime_tuple,
    validate_bool,
    validate_finite_float,
    validate_float_pair,
    validate_integer_pair,
    validate_web_positive_int,
)

# Derive accepted values from public Literal aliases so runtime validation
# cannot drift from the declared API.
_PLACEMENT_NAMES: frozenset[str] = frozenset(get_args(WebWindowPlacementName))
_BROWSER_STATE_KINDS: frozenset[str] = frozenset(get_args(WebBrowserStateKind))
_AREA_TARGET_SCOPES: frozenset[str] = frozenset(get_args(WebAreaScope))
_AREA_TARGET_EXISTING_POLICIES: frozenset[str] = frozenset(get_args(WebExistingPolicy))
_EXTERNAL_FILE_GESTURES: frozenset[str] = frozenset(("drop", "paste"))
_DEFAULT_EXTERNAL_FILE_ACCEPT: tuple[str, ...] = WebExternalFilesSpec().accept


def window_size(
    initial: tuple[int, int],
    *,
    minimum: tuple[int, int] | None = None,
    maximum: tuple[int, int] | None = None,
    resizable: bool = False,
    auto_fit: bool = False,
    avoid_side_panels: bool | None = None,
) -> WebWindowSize:
    """Declare the host-side size policy for a Nexus Web window.

    ``initial`` is the preferred viewport size. ``auto_fit`` follows available
    editor space without changing text scale; ``resizable`` independently
    enables edge gestures. Bounds constrain both forms of size adjustment.
    """

    size = WebWindowSize(
        initial=validate_integer_pair(initial, label="window_size.initial", owner="WebWindow"),
        minimum=None
        if minimum is None
        else validate_integer_pair(minimum, label="window_size.minimum", owner="WebWindow"),
        maximum=None
        if maximum is None
        else validate_integer_pair(maximum, label="window_size.maximum", owner="WebWindow"),
        resizable=validate_bool(
            cast(object, resizable),
            label="window_size.resizable",
            owner="WebWindow",
            error_code=WebSessionErrorCode.INVALID_SIZE,
        ),
        auto_fit=auto_fit,
        avoid_side_panels=avoid_side_panels,
    )
    return validate_window_size(size)


def window_fill(
    *,
    minimum: tuple[int, int] | None = None,
    maximum: tuple[int, int] | None = None,
    avoid_side_panels: bool = False,
) -> WebWindowSize:
    """Declare a host-managed Area-filling size policy for a Nexus Web window."""

    validated_min = (
        None if minimum is None else validate_integer_pair(minimum, label="window_fill.minimum", owner="WebWindow")
    )
    validated_max = (
        None if maximum is None else validate_integer_pair(maximum, label="window_fill.maximum", owner="WebWindow")
    )
    validated_avoid = validate_bool(
        cast(object, avoid_side_panels),
        label="window_fill.avoid_side_panels",
        owner="WebWindow",
        error_code=WebSessionErrorCode.INVALID_SIZE,
    )
    size = WebWindowSize(
        initial=validated_min or (1, 1),
        minimum=validated_min,
        maximum=validated_max,
        resizable=False,
        auto_fit=False,
        avoid_side_panels=validated_avoid,
        fill_area=True,
    )
    return validate_window_size(size)


def window_placement(
    placement: str,
    *,
    margin: int | float | tuple[int | float, int | float] = 0,
    offset: tuple[int | float, int | float] = (0, 0),
    padding: int | float = 8,
    overflow: WebWindowOverflowMode = "shift",
    stick: bool = False,
) -> WebWindowPlacement:
    """Declare an Area-relative WebWindow placement such as ``"top_right"``."""

    normalized = _normalize_placement_name(placement)
    result = WebWindowPlacement(
        mode="placement",
        placement=normalized,
        position=None,
        margin=_normalize_margin(margin),
        offset=validate_float_pair(offset, label="window_placement.offset", owner="WebWindow"),
        padding=validate_finite_float(
            padding,
            label="window_placement.padding",
            owner="WebWindow",
            minimum=0.0,
        ),
        overflow=_normalize_overflow(overflow),
        stick=validate_bool(cast(object, stick), label="window_placement.stick", owner="WebWindow"),
    )
    return validate_window_placement(result)


def window_position(
    x: int | float,
    y: int | float,
    *,
    padding: int | float = 8,
    overflow: WebWindowOverflowMode = "shift",
    stick: bool = False,
) -> WebWindowPlacement:
    """Declare the precise-coordinate escape hatch for a WebWindow."""

    result = WebWindowPlacement(
        mode="position",
        placement=None,
        position=(
            validate_finite_float(x, label="window_position.x", owner="WebWindow"),
            validate_finite_float(y, label="window_position.y", owner="WebWindow"),
        ),
        margin=(0.0, 0.0),
        offset=(0.0, 0.0),
        padding=validate_finite_float(
            padding,
            label="window_position.padding",
            owner="WebWindow",
            minimum=0.0,
        ),
        overflow=_normalize_overflow(overflow),
        stick=validate_bool(cast(object, stick), label="window_position.stick", owner="WebWindow"),
    )
    return validate_window_placement(result)


def _normalize_placement_name(value: str) -> WebWindowPlacementName:
    candidate = cast(object, value)
    if not isinstance(candidate, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            "WebWindow placement name must be a string.",
        )
    normalized = candidate.strip().lower().replace("-", "_")
    if normalized not in _PLACEMENT_NAMES:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            f"Unsupported WebWindow placement: {value!r}.",
        )
    return cast(WebWindowPlacementName, normalized)


def _normalize_margin(value: int | float | tuple[int | float, int | float]) -> tuple[float, float]:
    if isinstance(value, tuple):
        return validate_float_pair(
            value,
            label="window_placement.margin",
            owner="WebWindow",
            minimum=0.0,
        )
    number = validate_finite_float(
        value,
        label="window_placement.margin",
        owner="WebWindow",
        minimum=0.0,
    )
    return (number, number)


def _normalize_overflow(value: object) -> Literal["none", "shift"]:
    if not isinstance(value, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            "WebWindow placement overflow must be 'none' or 'shift'.",
        )
    normalized = value.strip().lower()
    if normalized not in {"none", "shift"}:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            "WebWindow placement overflow must be 'none' or 'shift'.",
        )
    return cast(Literal["none", "shift"], normalized)


def local_app(
    path: str,
    *,
    root: Path | str | None = None,
    auto_reload: bool = False,
) -> WebLocalApp:
    """Declare a local plugin-owned Web app without starting WebRuntime.

    ``path`` is relative to ``root``. When ``root`` is omitted,
    the Web window host uses the plugin package directory.
    Passing ``root`` lets a plugin author point at a local development
    page directory without hard-coding that path into Nexus Web itself.
    ``auto_reload=True`` watches that resource root during development and
    reloads an open local page after file writes settle.
    """

    app = WebLocalApp(
        path=str(path).strip(),
        root=None if root is None else str(root).strip(),
        auto_reload=validate_bool(
            cast(object, auto_reload),
            label="local_app.auto_reload",
            owner="Web",
            error_code=WebSessionErrorCode.INVALID_LOCAL_APP,
        ),
    )
    return validate_local_app(app)


def dev_server(
    url: str,
) -> WebDevServerApp:
    """Declare a loopback dev-server URL as a page source.

    Only loopback hosts (``localhost`` / ``127.0.0.0/8`` / ``::1``) and
    ``http`` / ``https`` schemes are accepted. The page is rendered as
    a normal browser page; no Python bridge is injected and the
    ``acquireNexusWebUI()`` helper is not exposed to the page.
    """

    app = WebDevServerApp(url=str(url).strip())
    return validate_dev_server_app(app)


def remote_page(
    url: str,
) -> WebRemotePageApp:
    """Declare a remote HTTPS page as a page source.

    Only ``https`` URLs are accepted. Like :func:`dev_server`, the page
    is rendered as a plain browser page; the WebUI Bridge is not injected.
    """

    app = WebRemotePageApp(url=str(url).strip())
    return validate_remote_page_app(app)


def browser_state(
    kind: WebBrowserStateKind = "plugin",
    name: str | None = None,
) -> WebBrowserStateSpec:
    """Declare the browser-state scope for a WebWindow."""

    return _normalize_browser_state_spec(WebBrowserStateSpec(kind=kind, name=name))


def _normalize_browser_state_spec(value: object) -> WebBrowserStateSpec:
    if not isinstance(value, WebBrowserStateSpec):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_BROWSER_STATE,
            "Web browser state must be created with web.browser_state().",
        )
    kind = value.kind
    if kind not in _BROWSER_STATE_KINDS:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_BROWSER_STATE,
            f"Unsupported browser_state kind: {kind}.",
        )
    normalized_name = None if value.name is None else str(value.name).strip()
    if kind == "named" and not normalized_name:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_BROWSER_STATE,
            "web.browser_state(kind='named') requires a non-empty name.",
        )
    if kind != "named" and normalized_name is not None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_BROWSER_STATE,
            "web.browser_state() name is only accepted when kind='named'.",
        )
    if normalized_name == value.name:
        return value
    return WebBrowserStateSpec(kind=kind, name=normalized_name)


def area_target(
    scope: WebAreaScope = "current",
    *,
    area_type: str | None = None,
    space_type: str | None = None,
    tree_type: str | None = None,
    existing: WebExistingPolicy = "error",
) -> WebAreaTarget:
    """Declare where one ``open_window`` call should place Web windows."""

    return WebAreaTarget(
        scope=_normalize_area_scope(scope),
        area_type=_normalize_area_target_filter(area_type, label="area_type"),
        space_type=_normalize_area_target_filter(space_type, label="space_type"),
        tree_type=_normalize_area_target_filter(tree_type, label="tree_type"),
        existing=_normalize_existing_policy(existing),
    )


def external_files(
    *,
    accept: tuple[str, ...] = _DEFAULT_EXTERNAL_FILE_ACCEPT,
    gestures: tuple[WebExternalFileGesture, ...] = ("drop", "paste"),
    max_files: int = 16,
    max_file_bytes: int = 10 * 1024 * 1024,
    max_batch_bytes: int = 64 * 1024 * 1024,
) -> WebExternalFilesSpec:
    """Declare user-initiated external file import for one Web window."""

    normalized_accept = _normalize_external_file_accept(accept)
    normalized_gestures = _normalize_external_file_gestures(gestures)
    normalized_max_files = validate_web_positive_int(max_files, label="external_files.max_files")
    normalized_max_file_bytes = validate_web_positive_int(max_file_bytes, label="external_files.max_file_bytes")
    normalized_max_batch_bytes = validate_web_positive_int(max_batch_bytes, label="external_files.max_batch_bytes")
    if normalized_max_batch_bytes < normalized_max_file_bytes:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.external_files() max_batch_bytes must be greater than or equal to max_file_bytes.",
        )
    return WebExternalFilesSpec(
        accept=normalized_accept,
        gestures=normalized_gestures,
        max_files=normalized_max_files,
        max_file_bytes=normalized_max_file_bytes,
        max_batch_bytes=normalized_max_batch_bytes,
    )


def window(
    app: WebWindowApp,
    *,
    size: WebWindowSize,
    title: str | None = None,
    placement: WebWindowPlacement | None = None,
    browser_state: WebBrowserStateSpec | None = None,
    transparent: bool | None = None,
    external_files: WebExternalFilesSpec | None = None,
    resource_io: WebResourceIOSpec | None = None,
    debug_label: str | None = None,
) -> WebWindowSpec:
    """Declare one independent Nexus Web window."""

    if not is_web_window_app(app):
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_APP_TYPE,
            f"Unsupported page source type: {type(app).__name__}.",
        )
    candidate_size = cast(object, size)
    if candidate_size is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "web.window() requires size=web.window_size((width, height)).",
        )
    validated_size = validate_window_size(cast(WebWindowSize, candidate_size))
    validated_placement = None if placement is None else validate_window_placement(placement)
    validate_auto_fit_placement(validated_size, validated_placement)
    validated_transparent = (
        None
        if transparent is None
        else validate_bool(
            cast(object, transparent),
            label="transparent",
            owner="web.window()",
            error_code=WebSessionErrorCode.INVALID_SESSION_REQUEST,
        )
    )
    validated_browser_state = None if browser_state is None else _normalize_browser_state_spec(browser_state)
    if external_files is not None and resource_io is not None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.window() cannot declare both external_files and resource_io; use resource_io.",
        )
    return WebWindowSpec(
        app=app,
        size=validated_size,
        title=None if title is None else str(title).strip(),
        placement=validated_placement,
        browser_state=validated_browser_state,
        transparent=validated_transparent,
        external_files=external_files,
        resource_io=resource_io,
        debug_label=debug_label,
    )


def _normalize_external_file_accept(value: object) -> tuple[str, ...]:
    return normalize_web_mime_tuple(value, label="external_files")


def _normalize_external_file_gestures(value: object) -> tuple[WebExternalFileGesture, ...]:
    if not isinstance(value, tuple) or not value:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "web.external_files() gestures must be a non-empty tuple.",
        )
    normalized: list[WebExternalFileGesture] = []
    seen: set[str] = set()
    items = cast(tuple[object, ...], value)
    for item in items:
        if not isinstance(item, str):
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "web.external_files() gestures values must be strings.",
            )
        gesture = item.strip().lower()
        if gesture not in _EXTERNAL_FILE_GESTURES:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SESSION_REQUEST,
                "web.external_files() gestures values must be 'drop' or 'paste'.",
            )
        if gesture in seen:
            continue
        seen.add(gesture)
        normalized.append(cast(WebExternalFileGesture, gesture))
    return tuple(normalized)


def _normalize_area_scope(value: object) -> WebAreaScope:
    if not isinstance(value, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "web.area_target() scope must be 'current' or 'same_type'.",
        )
    normalized = value.strip().lower()
    if normalized not in _AREA_TARGET_SCOPES:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "web.area_target() scope must be 'current' or 'same_type'.",
        )
    return cast(WebAreaScope, normalized)


def _normalize_existing_policy(value: object) -> WebExistingPolicy:
    if not isinstance(value, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "web.area_target() existing must be 'error' or 'reuse'.",
        )
    normalized = value.strip().lower()
    if normalized not in _AREA_TARGET_EXISTING_POLICIES:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "web.area_target() existing must be 'error' or 'reuse'.",
        )
    return cast(WebExistingPolicy, normalized)


def _normalize_area_target_filter(value: object | None, *, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            f"web.area_target() {label} must be a string when provided.",
        )
    normalized = value.strip()
    if not normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            f"web.area_target() {label} must be non-empty when provided.",
        )
    if "\0" in normalized:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            f"web.area_target() {label} must not contain NUL.",
        )
    return normalized


__all__ = [
    "area_target",
    "browser_state",
    "dev_server",
    "external_files",
    "local_app",
    "remote_page",
    "resource_exports",
    "resource_imports",
    "resource_io",
    "window",
    "window_fill",
    "window_placement",
    "window_position",
    "window_size",
]
