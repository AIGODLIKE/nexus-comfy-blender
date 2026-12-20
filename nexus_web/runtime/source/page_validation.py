"""Public WebWindow source, size, and placement validation."""

from __future__ import annotations

from typing import TypeGuard, cast, get_args

from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.source import WebDevServerApp, WebLocalApp, WebRemotePageApp, WebWindowApp
from ...contracts.window import WebWindowPlacement, WebWindowPlacementName, WebWindowSize
from .remote_url_rules import is_loopback_host, split_remote_url, validate_remote_authority, validate_remote_url_length
from .resource_resolver import validate_web_local_resource_path
from .size_limits import MAX_WEB_WINDOW_AREA
from .value_validation import (
    validate_bool,
    validate_finite_float,
    validate_float_pair,
    validate_integer_pair,
)

# Derived from the single WebWindowPlacementName Literal so this validator and
# the public type alias cannot drift apart.
_PLACEMENT_NAMES: frozenset[str] = frozenset(get_args(WebWindowPlacementName))


def is_web_window_app(value: object) -> TypeGuard[WebWindowApp]:
    """Return whether ``value`` is one of the supported WebWindow app declarations."""

    return isinstance(value, (WebLocalApp, WebDevServerApp, WebRemotePageApp))


def validate_local_app(app: WebLocalApp) -> WebLocalApp:
    """Validate the public shape of a ``web.local_app(...)`` declaration."""

    path = str(app.path).strip()
    if not path:
        raise WebSessionError(WebSessionErrorCode.INVALID_LOCAL_APP, "web.local_app() requires a non-empty path.")
    validate_web_local_resource_path(path)
    if app.root is not None:
        root = str(app.root).strip()
        if not root:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_LOCAL_APP, "web.local_app() root must be non-empty when provided."
            )
        if "\0" in root:
            raise WebSessionError(WebSessionErrorCode.INVALID_LOCAL_APP, "web.local_app() root must not contain NUL.")
    validate_bool(
        cast(object, app.auto_reload),
        label="local_app.auto_reload",
        owner="Web",
        error_code=WebSessionErrorCode.INVALID_LOCAL_APP,
    )
    return app


def validate_dev_server_app(app: WebDevServerApp) -> WebDevServerApp:
    """Validate the public shape of a ``web.dev_server(...)`` declaration."""

    url = str(app.url).strip()
    validate_remote_url_length(
        url,
        error_code=WebSessionErrorCode.INVALID_DEV_SERVER_URL,
        subject="web.dev_server() URL",
    )
    parts = split_remote_url(
        url,
        error_code=WebSessionErrorCode.INVALID_DEV_SERVER_URL,
        subject="web.dev_server() URL",
    )
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_REMOTE_SCHEME,
            f"web.dev_server() requires an http(s) URL, got scheme {scheme or '<empty>'}.",
        )
    hostname = validate_remote_authority(
        parts,
        allow_loopback=True,
        error_code=WebSessionErrorCode.INVALID_DEV_SERVER_URL,
        subject="web.dev_server() URL",
    )
    if not is_loopback_host(hostname):
        raise WebSessionError(
            WebSessionErrorCode.DEV_SERVER_NOT_LOOPBACK,
            f"web.dev_server() only accepts loopback hosts, got {hostname!r}.",
        )
    return app


def validate_remote_page_app(app: WebRemotePageApp) -> WebRemotePageApp:
    """Validate the public shape of a ``web.remote_page(...)`` declaration."""

    url = str(app.url).strip()
    validate_remote_url_length(
        url,
        error_code=WebSessionErrorCode.INVALID_REMOTE_PAGE_URL,
        subject="web.remote_page() URL",
    )
    parts = split_remote_url(
        url,
        error_code=WebSessionErrorCode.INVALID_REMOTE_PAGE_URL,
        subject="web.remote_page() URL",
    )
    scheme = parts.scheme.lower()
    if scheme != "https":
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_REMOTE_SCHEME,
            f"web.remote_page() requires an https URL, got scheme {scheme or '<empty>'}.",
        )
    validate_remote_authority(
        parts,
        allow_loopback=False,
        error_code=WebSessionErrorCode.INVALID_REMOTE_PAGE_URL,
        subject="web.remote_page() URL",
    )
    return app


def validate_window_size(size: WebWindowSize) -> WebWindowSize:
    """Validate the public shape of a ``web.window_size(...)`` declaration."""

    candidate = cast(object, size)
    if not isinstance(candidate, WebWindowSize):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "Web window size must be created with web.window_size((width, height)).",
        )
    _validate_window_size_flags(size)
    initial_width, initial_height = validate_integer_pair(size.initial, label="window_size.initial", owner="Web")
    if initial_width * initial_height > MAX_WEB_WINDOW_AREA:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            f"Web initial area must be at most {MAX_WEB_WINDOW_AREA} pixels, got {initial_width * initial_height}.",
        )
    _validate_window_size_bounds(size, initial_width=initial_width, initial_height=initial_height)
    return size


def _validate_window_size_flags(size: WebWindowSize) -> None:
    validate_bool(
        cast(object, size.resizable),
        label="window_size.resizable",
        owner="Web",
        error_code=WebSessionErrorCode.INVALID_SIZE,
    )
    if size.avoid_side_panels is not None:
        validate_bool(
            cast(object, size.avoid_side_panels),
            label="window_size.avoid_side_panels",
            owner="Web",
            error_code=WebSessionErrorCode.INVALID_SIZE,
        )
    if size.fill_area is not None:
        validate_bool(
            cast(object, size.fill_area),
            label="window_size.fill_area",
            owner="Web",
            error_code=WebSessionErrorCode.INVALID_SIZE,
        )
    validate_bool(
        cast(object, size.auto_fit),
        label="window_size.auto_fit",
        owner="Web",
        error_code=WebSessionErrorCode.INVALID_SIZE,
    )
    if size.fill_area is True and size.resizable:
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, "window_fill() cannot be combined with resizable=True.")
    if size.fill_area is True and size.auto_fit:
        raise WebSessionError(WebSessionErrorCode.INVALID_SIZE, "window_fill() cannot be combined with auto_fit=True.")


def _validate_window_size_bounds(size: WebWindowSize, *, initial_width: int, initial_height: int) -> None:
    if size.minimum is not None:
        minimum_width, minimum_height = validate_integer_pair(size.minimum, label="window_size.minimum", owner="Web")
        if minimum_width > initial_width or minimum_height > initial_height:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SIZE,
                "Web window_size.minimum must not exceed window_size.initial.",
            )
    if size.maximum is not None:
        maximum_width, maximum_height = validate_integer_pair(size.maximum, label="window_size.maximum", owner="Web")
        if maximum_width < initial_width or maximum_height < initial_height:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SIZE,
                "Web window_size.maximum must be at least window_size.initial.",
            )
    if size.maximum is not None and size.minimum is not None:
        if size.minimum[0] > size.maximum[0] or size.minimum[1] > size.maximum[1]:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_SIZE,
                "Web window_size.minimum must not exceed window_size.maximum.",
            )


def validate_auto_fit_placement(size: WebWindowSize, placement: WebWindowPlacement | None) -> None:
    if size.fill_area is True and placement is not None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "window_fill() cannot be combined with placement.",
        )
    if size.auto_fit and placement is not None and placement.overflow == "none":
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            'window_size.auto_fit=True conflicts with placement overflow="none".',
        )


def validate_window_placement(placement: WebWindowPlacement) -> WebWindowPlacement:
    """Validate the public shape of a ``web.window_placement(...)`` declaration."""

    candidate = cast(object, placement)
    if not isinstance(candidate, WebWindowPlacement):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            "Web window placement must be created with web.window_placement(...) or web.window_position(...).",
        )
    if placement.container != "area":
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            "Web window placement currently supports only container='area'.",
        )
    if placement.mode == "placement":
        if placement.placement not in _PLACEMENT_NAMES:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
                "Web window placement name is not supported.",
            )
        if placement.position is not None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
                "Web placement mode must not carry an absolute position.",
            )
    elif placement.mode == "position":
        validate_float_pair(placement.position, label="window_position", owner="Web")
        if placement.placement is not None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
                "Web position mode must not carry a placement name.",
            )
    else:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            "Web window placement mode must be 'placement' or 'position'.",
        )
    validate_float_pair(placement.margin, label="window_placement.margin", owner="Web", minimum=0.0)
    validate_float_pair(placement.offset, label="window_placement.offset", owner="Web")
    validate_finite_float(placement.padding, label="window_placement.padding", owner="Web", minimum=0.0)
    validate_bool(cast(object, placement.stick), label="window_placement.stick", owner="Web")
    if placement.overflow not in {"none", "shift"}:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WINDOW_PLACEMENT,
            "Web window placement overflow must be 'none' or 'shift'.",
        )
    return placement


def validate_page_source(app: WebWindowApp) -> WebWindowApp:
    """Dispatch the page-source validator based on the public dataclass type."""

    candidate = cast(object, app)
    if isinstance(candidate, WebLocalApp):
        return validate_local_app(candidate)
    if isinstance(candidate, WebDevServerApp):
        return validate_dev_server_app(candidate)
    if isinstance(candidate, WebRemotePageApp):
        return validate_remote_page_app(candidate)
    raise WebSessionError(
        WebSessionErrorCode.UNSUPPORTED_APP_TYPE,
        f"Unsupported page source type: {type(app).__name__}.",
    )


__all__ = [
    "validate_dev_server_app",
    "validate_local_app",
    "validate_page_source",
    "validate_remote_page_app",
    "validate_window_placement",
    "validate_window_size",
]
